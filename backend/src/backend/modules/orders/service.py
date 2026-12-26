import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import get_settings
from backend.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from backend.core.geo import estimate_order_eta_seconds
from backend.core.security import AuthenticatedUser, UserRole
from backend.db.models import (
    DispatchOffer,
    OfferStatus,
    Order,
    OrderEvent,
    OrderStatus,
    PaymentStatus,
    Restaurant,
    Rider,
)
from backend.modules.dispatch.surge import compute_surge_multiplier
from backend.modules.orders.schemas import CreateOrderRequest, LocationPoint, OrderResponse
from backend.modules.orders.state_machine import validate_transition


def serialize_order(order: Order) -> OrderResponse:
    return OrderResponse(
        id=order.id,
        customer_id=order.customer_id,
        restaurant_id=order.restaurant_id,
        rider_id=order.rider_id,
        status=OrderStatus(order.status),
        payment_status=PaymentStatus(order.payment_status),
        items=order.items,
        total=float(order.total),
        currency=order.currency,
        pickup=LocationPoint(lat=order.pickup_lat, lng=order.pickup_lng),
        dropoff=LocationPoint(lat=order.dropoff_lat, lng=order.dropoff_lng),
        surge_multiplier=float(order.surge_multiplier),
        eta_seconds=order.eta_seconds,
        accepted_at=order.accepted_at,
        ready_at=order.ready_at,
        picked_up_at=order.picked_up_at,
        delivered_at=order.delivered_at,
        cancelled_at=order.cancelled_at,
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


def track_channel(order_id: UUID) -> str:
    return f"order:{order_id}:track"


async def publish_track_event(redis: Redis, order_id: UUID, event_type: str, data: dict) -> None:
    payload = json.dumps({"event": event_type, "data": data, "ts": datetime.now(UTC).isoformat()})
    await redis.publish(track_channel(order_id), payload)


async def enqueue_dispatch(redis: Redis, order_id: UUID, reason: str = "order_ready") -> None:
    settings = get_settings()
    await redis.xadd(
        settings.dispatch_stream_name,
        {
            "order_id": str(order_id),
            "reason": reason,
            "enqueued_at": datetime.now(UTC).isoformat(),
        },
    )


async def create_order(
    db: AsyncSession,
    redis: Redis,
    current_user: AuthenticatedUser,
    payload: CreateOrderRequest,
    idempotency_key: str,
) -> tuple[OrderResponse, bool]:
    # Check idempotency key first
    existing = await db.execute(
        select(Order).where(
            Order.customer_id == current_user.user_id,
            Order.idempotency_key == idempotency_key,
        )
    )
    found = existing.scalar_one_or_none()
    if found is not None:
        return serialize_order(found), False

    rest_result = await db.execute(select(Restaurant).where(Restaurant.id == payload.restaurant_id))
    restaurant = rest_result.scalar_one_or_none()
    if restaurant is None:
        raise NotFoundError("RESTAURANT_NOT_FOUND", "Restaurant not found")

    # Resolve dropoff coordinates
    if payload.dropoff is not None:
        dropoff_lat, dropoff_lng = payload.dropoff.lat, payload.dropoff.lng
    elif payload.dropoff_lat is not None and payload.dropoff_lng is not None:
        dropoff_lat, dropoff_lng = payload.dropoff_lat, payload.dropoff_lng
    else:
        # Default slightly offset from restaurant if caller omits dropoff
        dropoff_lat = restaurant.lat + 0.015
        dropoff_lng = restaurant.lng + 0.015

    # Compute total server-side from items when present; fallback to provided total
    if payload.items:
        computed_total = sum(
            (item.unit_price * item.quantity for item in payload.items), Decimal("0.00")
        )
        items_json = [
            {
                "name": item.name,
                "quantity": item.quantity,
                "unit_price": float(item.unit_price),
            }
            for item in payload.items
        ]
    elif payload.total is not None:
        computed_total = payload.total
        items_json = []
    else:
        raise BadRequestError(
            "ORDER_ITEMS_REQUIRED",
            "Provide either non-empty 'items' or a fallback 'total'",
        )

    settings = get_settings()
    surge_mult = await compute_surge_multiplier(
        db, redis, restaurant.lat, restaurant.lng, enabled=settings.surge_enabled
    )
    eta = estimate_order_eta_seconds(
        rider_lat=None,
        rider_lng=None,
        pickup_lat=restaurant.lat,
        pickup_lng=restaurant.lng,
        dropoff_lat=dropoff_lat,
        dropoff_lng=dropoff_lng,
        status=OrderStatus.PLACED.value,
        average_speed_kmh=settings.average_rider_speed_kmh,
        surge_multiplier=surge_mult,
    )

    order = Order(
        customer_id=current_user.user_id,
        restaurant_id=restaurant.id,
        status=OrderStatus.PLACED.value,
        payment_status=PaymentStatus.PENDING.value,
        items=items_json,
        total=computed_total.quantize(Decimal("0.01")),
        currency=payload.currency,
        pickup_lat=restaurant.lat,
        pickup_lng=restaurant.lng,
        dropoff_lat=dropoff_lat,
        dropoff_lng=dropoff_lng,
        idempotency_key=idempotency_key,
        surge_multiplier=Decimal(str(round(surge_mult, 2))),
        eta_seconds=eta,
    )
    db.add(order)
    await db.flush()

    db.add(
        OrderEvent(
            order_id=order.id,
            from_status=None,
            to_status=OrderStatus.PLACED.value,
            actor_id=current_user.actor_id,
            actor_role=current_user.role.value,
            metadata_json={"surge_multiplier": surge_mult},
        )
    )

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.execute(
            select(Order).where(
                Order.customer_id == current_user.user_id,
                Order.idempotency_key == idempotency_key,
            )
        )
        found = existing.scalar_one_or_none()
        if found is not None:
            return serialize_order(found), False
        raise ConflictError("ORDER_CONFLICT", "Could not create order due to conflict") from None

    await db.refresh(order)
    return serialize_order(order), True


async def get_order_authorized(
    db: AsyncSession, order_id: UUID, current_user: AuthenticatedUser
) -> Order:
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if order is None:
        raise NotFoundError("ORDER_NOT_FOUND", "Order not found")

    if current_user.role == UserRole.ADMIN:
        return order
    if current_user.role == UserRole.CUSTOMER and order.customer_id == current_user.user_id:
        return order
    if current_user.role == UserRole.RESTAURANT and order.restaurant_id == current_user.actor_id:
        return order
    if current_user.role == UserRole.RIDER and order.rider_id == current_user.actor_id:
        return order

    raise ForbiddenError("ORDER_FORBIDDEN", "You do not have access to this order")


async def transition_order_status(
    db: AsyncSession,
    redis: Redis,
    order_id: UUID,
    target_status: OrderStatus,
    current_user: AuthenticatedUser,
) -> OrderResponse:
    result = await db.execute(select(Order).where(Order.id == order_id).with_for_update())
    order = result.scalar_one_or_none()
    if order is None:
        raise NotFoundError("ORDER_NOT_FOUND", "Order not found")

    # Resource ownership checks
    if current_user.role == UserRole.CUSTOMER and order.customer_id != current_user.user_id:
        raise ForbiddenError("ORDER_FORBIDDEN", "Not your order")
    if current_user.role == UserRole.RESTAURANT and order.restaurant_id != current_user.actor_id:
        raise ForbiddenError("ORDER_FORBIDDEN", "Not your restaurant's order")
    if current_user.role == UserRole.RIDER and order.rider_id != current_user.actor_id:
        raise ForbiddenError("ORDER_FORBIDDEN", "You are not assigned to this order")

    from_status = OrderStatus(order.status)
    validate_transition(
        current_status=from_status,
        target_status=target_status,
        actor_role=current_user.role,
        payment_status=PaymentStatus(order.payment_status),
    )

    now = datetime.now(UTC)
    order.status = target_status.value
    if target_status == OrderStatus.ACCEPTED:
        order.accepted_at = now
    elif target_status == OrderStatus.READY:
        order.ready_at = now
    elif target_status == OrderStatus.PICKED_UP:
        order.picked_up_at = now
    elif target_status == OrderStatus.DELIVERED:
        order.delivered_at = now
        order.eta_seconds = 0
    elif target_status == OrderStatus.CANCELLED:
        order.cancelled_at = now
        order.eta_seconds = 0

    # Release rider capacity on terminal state
    if target_status in {OrderStatus.DELIVERED, OrderStatus.CANCELLED} and order.rider_id:
        rider_res = await db.execute(
            select(Rider).where(Rider.id == order.rider_id).with_for_update()
        )
        rider = rider_res.scalar_one_or_none()
        if rider is not None and rider.active_order_count > 0:
            rider.active_order_count -= 1

    # Cancel any pending dispatch offers if order is cancelled
    if target_status == OrderStatus.CANCELLED:
        pending_res = await db.execute(
            select(DispatchOffer).where(
                DispatchOffer.order_id == order.id,
                DispatchOffer.status == OfferStatus.PENDING.value,
            )
        )
        for offer in pending_res.scalars():
            offer.status = OfferStatus.CANCELLED.value
            offer.responded_at = now

    # Recompute ETA if rider assigned and non-terminal
    settings = get_settings()
    if order.rider_id and target_status not in {OrderStatus.DELIVERED, OrderStatus.CANCELLED}:
        meta = await redis.hgetall(f"rider:meta:{order.rider_id}")
        r_lat = float(meta["lat"]) if "lat" in meta else None
        r_lng = float(meta["lng"]) if "lng" in meta else None
        order.eta_seconds = estimate_order_eta_seconds(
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

    db.add(
        OrderEvent(
            order_id=order.id,
            from_status=from_status.value,
            to_status=target_status.value,
            actor_id=current_user.actor_id,
            actor_role=current_user.role.value,
            metadata_json={},
        )
    )
    await db.commit()
    await db.refresh(order)

    # Side effects AFTER commit (never hold DB lock during broker publish)
    if target_status == OrderStatus.READY and order.rider_id is None:
        await enqueue_dispatch(redis, order.id, reason="order_ready")

    await publish_track_event(
        redis,
        order.id,
        "status_updated",
        {
            "order_id": str(order.id),
            "status": order.status,
            "rider_id": str(order.rider_id) if order.rider_id else None,
            "eta_seconds": order.eta_seconds,
        },
    )
    return serialize_order(order)
