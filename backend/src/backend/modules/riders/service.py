from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import get_settings
from backend.core.errors import ConflictError, ForbiddenError, NotFoundError
from backend.core.geo import estimate_order_eta_seconds
from backend.core.security import AuthenticatedUser, UserRole
from backend.db.models import (
    DispatchOffer,
    OfferStatus,
    Order,
    OrderEvent,
    OrderStatus,
    Rider,
)
from backend.modules.orders.service import enqueue_dispatch, publish_track_event
from backend.modules.riders.location_store import rider_meta_key, update_rider_location
from backend.modules.riders.schemas import (
    AcceptOfferResponse,
    RiderLocationResponse,
    RiderOfferItem,
    RiderOffersResponse,
)

ACTIVE_ORDER_STATUSES = {OrderStatus.READY.value, OrderStatus.PICKED_UP.value}


def _ensure_rider_access(current_user: AuthenticatedUser, rider_id: UUID) -> None:
    if current_user.role == UserRole.ADMIN:
        return
    if current_user.role != UserRole.RIDER or current_user.actor_id != rider_id:
        raise ForbiddenError("RIDER_FORBIDDEN", "Cannot act on behalf of another rider")


async def ingest_location(
    db: AsyncSession,
    redis: Redis,
    rider_id: UUID,
    lat: float,
    lng: float,
    current_user: AuthenticatedUser,
) -> RiderLocationResponse:
    _ensure_rider_access(current_user, rider_id)

    # Hot path: write location exclusively to Redis (no Postgres write per 5s ping)
    await update_rider_location(redis, rider_id, lat, lng)

    # Fan out location + recomputed ETA to any active orders assigned to this rider
    settings = get_settings()
    active_res = await db.execute(
        select(Order).where(
            Order.rider_id == rider_id,
            Order.status.in_(ACTIVE_ORDER_STATUSES),
        )
    )
    active_orders = list(active_res.scalars())
    for order in active_orders:
        eta = estimate_order_eta_seconds(
            rider_lat=lat,
            rider_lng=lng,
            pickup_lat=order.pickup_lat,
            pickup_lng=order.pickup_lng,
            dropoff_lat=order.dropoff_lat,
            dropoff_lng=order.dropoff_lng,
            status=order.status,
            average_speed_kmh=settings.average_rider_speed_kmh,
            surge_multiplier=float(order.surge_multiplier),
        )
        await publish_track_event(
            redis,
            order.id,
            "location_updated",
            {
                "order_id": str(order.id),
                "rider_id": str(rider_id),
                "status": order.status,
                "rider_location": {"lat": lat, "lng": lng},
                "eta_seconds": eta,
            },
        )

    return RiderLocationResponse(
        rider_id=rider_id,
        lat=lat,
        lng=lng,
        is_online=True,
        notified_orders=len(active_orders),
    )


async def list_pending_offers(
    db: AsyncSession,
    rider_id: UUID,
    current_user: AuthenticatedUser,
) -> RiderOffersResponse:
    _ensure_rider_access(current_user, rider_id)
    now = datetime.now(UTC)
    res = await db.execute(
        select(DispatchOffer)
        .where(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == OfferStatus.PENDING.value,
            DispatchOffer.expires_at > now,
        )
        .order_by(DispatchOffer.created_at.asc())
    )
    offers = [RiderOfferItem(offer_id=offer.id, order_id=offer.order_id) for offer in res.scalars()]
    return RiderOffersResponse(offers=offers)


async def accept_offer(
    db: AsyncSession,
    redis: Redis,
    rider_id: UUID,
    offer_id: UUID,
    current_user: AuthenticatedUser,
) -> AcceptOfferResponse:
    _ensure_rider_access(current_user, rider_id)
    now = datetime.now(UTC)

    # Acquire row lock on offer
    offer_res = await db.execute(
        select(DispatchOffer).where(DispatchOffer.id == offer_id).with_for_update()
    )
    offer = offer_res.scalar_one_or_none()
    if offer is None:
        raise NotFoundError("OFFER_NOT_FOUND", "Dispatch offer not found")
    if offer.rider_id != rider_id:
        raise ForbiddenError("OFFER_FORBIDDEN", "Offer does not belong to this rider")

    if offer.status != OfferStatus.PENDING.value:
        raise ConflictError(
            "OFFER_NOT_PENDING",
            f"Offer is already {offer.status}",
            details={"status": offer.status},
        )

    # Lock order and rider rows in consistent order (order -> rider) to avoid deadlocks
    order_res = await db.execute(select(Order).where(Order.id == offer.order_id).with_for_update())
    order = order_res.scalar_one_or_none()
    if order is None:
        raise NotFoundError("ORDER_NOT_FOUND", "Order not found")

    if offer.expires_at <= now:
        offer.status = OfferStatus.EXPIRED.value
        offer.responded_at = now
        await db.commit()
        await enqueue_dispatch(redis, order.id, reason="offer_expired_on_accept")
        raise ConflictError("OFFER_EXPIRED", "Offer has expired")

    if order.status != OrderStatus.READY.value:
        raise ConflictError(
            "ORDER_NOT_READY",
            f"Order cannot be accepted in status {order.status}",
            details={"status": order.status},
        )
    if order.rider_id is not None:
        raise ConflictError(
            "ORDER_ALREADY_ASSIGNED",
            "Order has already been assigned to another rider",
        )

    rider_res = await db.execute(select(Rider).where(Rider.id == rider_id).with_for_update())
    rider = rider_res.scalar_one_or_none()
    if rider is None:
        raise NotFoundError("RIDER_NOT_FOUND", "Rider not found")

    if rider.active_order_count >= rider.capacity:
        raise ConflictError(
            "RIDER_AT_CAPACITY",
            "Rider has reached maximum concurrent order capacity",
            details={
                "active_order_count": rider.active_order_count,
                "capacity": rider.capacity,
            },
        )

    # Compute initial ETA with rider's latest Redis location
    settings = get_settings()
    meta = await redis.hgetall(rider_meta_key(rider_id))
    r_lat = float(meta["lat"]) if "lat" in meta else rider.last_lat
    r_lng = float(meta["lng"]) if "lng" in meta else rider.last_lng
    eta = estimate_order_eta_seconds(
        rider_lat=r_lat,
        rider_lng=r_lng,
        pickup_lat=order.pickup_lat,
        pickup_lng=order.pickup_lng,
        dropoff_lat=order.dropoff_lat,
        dropoff_lng=order.dropoff_lng,
        status=order.status,
        average_speed_kmh=settings.average_rider_speed_kmh,
        surge_multiplier=float(order.surge_multiplier),
    )

    # Atomic state update
    offer.status = OfferStatus.ACCEPTED.value
    offer.responded_at = now
    order.rider_id = rider.id
    order.eta_seconds = eta
    rider.active_order_count += 1
    rider.is_online = True
    rider.last_lat = r_lat
    rider.last_lng = r_lng
    rider.last_seen_at = now

    # Cancel any other pending offers for the same order
    sibling_res = await db.execute(
        select(DispatchOffer).where(
            DispatchOffer.order_id == order.id,
            DispatchOffer.id != offer.id,
            DispatchOffer.status == OfferStatus.PENDING.value,
        )
    )
    for sibling in sibling_res.scalars():
        sibling.status = OfferStatus.CANCELLED.value
        sibling.responded_at = now

    db.add(
        OrderEvent(
            order_id=order.id,
            from_status=order.status,
            to_status=order.status,
            actor_id=rider.id,
            actor_role=current_user.role.value,
            metadata_json={
                "event": "rider_assigned",
                "offer_id": str(offer.id),
                "is_batched": offer.is_batched,
            },
        )
    )

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ConflictError(
            "ORDER_ALREADY_ASSIGNED",
            "Order has already been assigned to another rider",
        ) from None

    await publish_track_event(
        redis,
        order.id,
        "rider_assigned",
        {
            "order_id": str(order.id),
            "rider_id": str(rider.id),
            "status": order.status,
            "is_batched": offer.is_batched,
            "rider_location": {"lat": r_lat, "lng": r_lng} if r_lat is not None else None,
            "eta_seconds": eta,
        },
    )

    return AcceptOfferResponse(
        offer_id=offer.id,
        order_id=order.id,
        rider_id=rider.id,
        status=order.status,
        is_batched=offer.is_batched,
        eta_seconds=eta,
    )


async def reject_offer(
    db: AsyncSession,
    redis: Redis,
    rider_id: UUID,
    offer_id: UUID,
    current_user: AuthenticatedUser,
) -> dict:
    _ensure_rider_access(current_user, rider_id)
    now = datetime.now(UTC)

    offer_res = await db.execute(
        select(DispatchOffer).where(DispatchOffer.id == offer_id).with_for_update()
    )
    offer = offer_res.scalar_one_or_none()
    if offer is None:
        raise NotFoundError("OFFER_NOT_FOUND", "Dispatch offer not found")
    if offer.rider_id != rider_id:
        raise ForbiddenError("OFFER_FORBIDDEN", "Offer does not belong to this rider")
    if offer.status != OfferStatus.PENDING.value:
        raise ConflictError("OFFER_NOT_PENDING", f"Offer is already {offer.status}")

    offer.status = OfferStatus.REJECTED.value
    offer.responded_at = now
    await db.commit()

    await enqueue_dispatch(redis, offer.order_id, reason="offer_rejected")
    return {"offer_id": str(offer.id), "order_id": str(offer.order_id), "status": "REJECTED"}
