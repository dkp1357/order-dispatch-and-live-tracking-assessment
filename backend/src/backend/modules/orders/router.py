import asyncio
import json
from collections.abc import AsyncGenerator
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, status
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError
from backend.core.security import AuthenticatedUser, UserRole, get_current_user, require_roles
from backend.db.session import get_db, get_redis
from backend.modules.orders.schemas import (
    CreateOrderRequest,
    OrderResponse,
    UpdateOrderStatusRequest,
)
from backend.modules.orders.service import (
    create_order,
    get_order_authorized,
    serialize_order,
    track_channel,
    transition_order_status,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order_endpoint(
    payload: CreateOrderRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: AuthenticatedUser = Depends(require_roles(UserRole.CUSTOMER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> OrderResponse:
    if not idempotency_key or not idempotency_key.strip():
        raise BadRequestError(
            "MISSING_IDEMPOTENCY_KEY",
            "Header 'Idempotency-Key' is required",
        )
    order_resp, _created = await create_order(
        db=db,
        redis=redis,
        current_user=current_user,
        payload=payload,
        idempotency_key=idempotency_key.strip(),
    )
    return order_resp


@router.get("/{order_id}", response_model=OrderResponse)
async def get_order_endpoint(
    order_id: UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrderResponse:
    order = await get_order_authorized(db, order_id, current_user)
    return serialize_order(order)


@router.post("/{order_id}/status", response_model=OrderResponse)
async def update_order_status_endpoint(
    order_id: UUID,
    payload: UpdateOrderStatusRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> OrderResponse:
    return await transition_order_status(
        db=db,
        redis=redis,
        order_id=order_id,
        target_status=payload.status,
        current_user=current_user,
    )


@router.get("/{order_id}/track")
async def track_order_sse(
    order_id: UUID,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> StreamingResponse:
    order = await get_order_authorized(db, order_id, current_user)

    rider_loc = None
    if order.rider_id:
        meta = await redis.hgetall(f"rider:meta:{order.rider_id}")
        if "lat" in meta and "lng" in meta:
            rider_loc = {"lat": float(meta["lat"]), "lng": float(meta["lng"])}

    initial_snapshot = {
        "order_id": str(order.id),
        "status": order.status,
        "payment_status": order.payment_status,
        "rider_id": str(order.rider_id) if order.rider_id else None,
        "rider_location": rider_loc,
        "eta_seconds": order.eta_seconds,
    }

    async def event_stream() -> AsyncGenerator[str, None]:
        yield f"event: snapshot\ndata: {json.dumps(initial_snapshot)}\n\n"

        pubsub = redis.pubsub()
        channel = track_channel(order_id)
        await pubsub.subscribe(channel)
        try:
            while True:
                if await request.is_disconnected():
                    break
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message and message.get("type") == "message":
                    raw = message.get("data")
                    try:
                        parsed = json.loads(raw)
                        ev_name = parsed.get("event", "update")
                        yield f"event: {ev_name}\ndata: {json.dumps(parsed.get('data', {}))}\n\n"
                    except (TypeError, ValueError):
                        yield f"event: update\ndata: {raw}\n\n"
                else:
                    yield ": keepalive\n\n"
                    await asyncio.sleep(0.5)
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
