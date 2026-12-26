import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import get_settings
from backend.db.models import DispatchOffer, OfferStatus, Order, OrderStatus, Rider
from backend.modules.dispatch.batching import evaluate_batch_candidate
from backend.modules.orders.service import enqueue_dispatch, publish_track_event
from backend.modules.riders.location_store import find_nearest_online_riders, pop_stale_riders

logger = logging.getLogger(__name__)


async def dispatch_order(db: AsyncSession, redis: Redis, order_id: UUID) -> bool:
    """Attempt to create a single PENDING offer for the best available rider.

    Returns True if an offer was created, False if skipped/unmatched.
    """
    settings = get_settings()
    now = datetime.now(UTC)

    order_res = await db.execute(select(Order).where(Order.id == order_id))
    order = order_res.scalar_one_or_none()
    if order is None:
        return False

    if order.status != OrderStatus.READY.value or order.rider_id is not None:
        return False

    # Already has an active unexpired pending offer? Skip.
    existing_pending = await db.execute(
        select(DispatchOffer).where(
            DispatchOffer.order_id == order_id,
            DispatchOffer.status == OfferStatus.PENDING.value,
            DispatchOffer.expires_at > now,
        )
    )
    if existing_pending.scalar_one_or_none() is not None:
        return False

    # Exclude riders already offered this order (expired or rejected)
    prev_res = await db.execute(
        select(DispatchOffer.rider_id).where(DispatchOffer.order_id == order_id)
    )
    excluded_riders = {row[0] for row in prev_res.all()}

    best_candidate: tuple[UUID, float, float, bool] | None = (
        None  # (rider_id, dist, score, batched)
    )

    for radius_km in settings.dispatch_radii_list:
        nearby = await find_nearest_online_riders(
            redis=redis,
            lat=order.pickup_lat,
            lng=order.pickup_lng,
            radius_km=radius_km,
            offline_seconds=settings.rider_offline_seconds,
            exclude_ids=excluded_riders,
            count=30,
        )
        if not nearby:
            continue

        rider_ids = [rid for rid, _ in nearby]
        riders_res = await db.execute(select(Rider).where(Rider.id.in_(rider_ids)))
        rider_map = {r.id: r for r in riders_res.scalars()}

        # Preload active orders for any partially busy riders if batching is enabled
        active_map: dict[UUID, list[Order]] = {}
        if settings.batching_enabled:
            busy_ids = [r.id for r in rider_map.values() if 0 < r.active_order_count < r.capacity]
            if busy_ids:
                active_res = await db.execute(
                    select(Order).where(
                        Order.rider_id.in_(busy_ids),
                        Order.status.in_({OrderStatus.READY.value, OrderStatus.PICKED_UP.value}),
                    )
                )
                for act in active_res.scalars():
                    if act.rider_id is not None:
                        active_map.setdefault(act.rider_id, []).append(act)

        for rid, dist_km in nearby:
            rider = rider_map.get(rid)
            if rider is None or rider.active_order_count >= rider.capacity:
                continue

            if rider.active_order_count == 0:
                score = dist_km
                is_batched = False
            elif settings.batching_enabled:
                ok, detour_km = evaluate_batch_candidate(
                    existing_orders=active_map.get(rid, []),
                    new_order=order,
                    max_pickup_proximity_km=settings.batching_pickup_proximity_km,
                    max_detour_km=settings.batching_max_detour_km,
                )
                if not ok:
                    continue
                # Slight preference for completely free riders when equidistant
                score = dist_km + detour_km + 0.75
                is_batched = True
            else:
                continue

            if best_candidate is None or score < best_candidate[2]:
                best_candidate = (rid, dist_km, score, is_batched)

        if best_candidate is not None:
            break

    if best_candidate is None:
        return False

    chosen_rider_id, dist_km, score, is_batched = best_candidate
    expires_at = now + timedelta(seconds=settings.dispatch_offer_ttl_seconds)

    offer = DispatchOffer(
        order_id=order.id,
        rider_id=chosen_rider_id,
        status=OfferStatus.PENDING.value,
        distance_km=round(dist_km, 3),
        score=round(score, 3),
        is_batched=is_batched,
        expires_at=expires_at,
    )
    db.add(offer)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        # Another worker won the partial unique index uq_dispatch_offer_pending_order
        return False

    await publish_track_event(
        redis,
        order.id,
        "offer_created",
        {
            "order_id": str(order.id),
            "offer_id": str(offer.id),
            "rider_id": str(chosen_rider_id),
            "distance_km": offer.distance_km,
            "is_batched": is_batched,
            "expires_at": expires_at.isoformat(),
        },
    )
    logger.info(
        "Created dispatch offer %s for order %s -> rider %s (dist=%.2fkm, batched=%s)",
        offer.id,
        order.id,
        chosen_rider_id,
        dist_km,
        is_batched,
    )
    return True


async def expire_timed_out_offers(db: AsyncSession, redis: Redis) -> int:
    now = datetime.now(UTC)
    res = await db.execute(
        select(DispatchOffer)
        .where(
            DispatchOffer.status == OfferStatus.PENDING.value,
            DispatchOffer.expires_at <= now,
        )
        .with_for_update(skip_locked=True)
    )
    expired = list(res.scalars())
    if not expired:
        return 0

    requeue_order_ids: list[UUID] = []
    for offer in expired:
        offer.status = OfferStatus.EXPIRED.value
        offer.responded_at = now
        requeue_order_ids.append(offer.order_id)

    await db.commit()

    for oid in requeue_order_ids:
        await enqueue_dispatch(redis, oid, reason="offer_timeout")
    return len(expired)


async def sweep_stale_riders(db: AsyncSession, redis: Redis) -> int:
    settings = get_settings()
    stale_ids = await pop_stale_riders(redis, offline_seconds=settings.rider_offline_seconds)
    if not stale_ids:
        return 0

    await db.execute(update(Rider).where(Rider.id.in_(stale_ids)).values(is_online=False))
    await db.commit()
    logger.info("Marked %d stale rider(s) offline", len(stale_ids))
    return len(stale_ids)
