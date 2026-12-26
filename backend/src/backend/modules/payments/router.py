import hashlib
import hmac
import json
import time
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import get_settings
from backend.core.errors import BadRequestError, NotFoundError, UnauthorizedError
from backend.db.models import Order, PaymentEvent, PaymentStatus
from backend.db.session import get_db, get_redis
from backend.modules.orders.service import publish_track_event

router = APIRouter(prefix="/api/payments", tags=["payments"])


def parse_signature_header(header_value: str | None) -> tuple[int, str]:
    if not header_value:
        raise UnauthorizedError("MISSING_SIGNATURE", "Missing X-Signature header")
    parts: dict[str, str] = {}
    for chunk in header_value.split(","):
        if "=" not in chunk:
            continue
        key, val = chunk.split("=", 1)
        parts[key.strip()] = val.strip()

    ts_raw = parts.get("t")
    sig = parts.get("v1")
    if not ts_raw or not sig:
        raise UnauthorizedError(
            "INVALID_SIGNATURE_FORMAT",
            "X-Signature must be in format t=<unix>,v1=<hex>",
        )
    try:
        timestamp = int(ts_raw)
    except ValueError as exc:
        raise UnauthorizedError(
            "INVALID_SIGNATURE_TIMESTAMP", "Invalid signature timestamp"
        ) from exc
    return timestamp, sig


def verify_webhook_signature(
    raw_body: bytes,
    header_value: str | None,
    secret: str,
    tolerance_seconds: int,
) -> None:
    timestamp, provided_sig = parse_signature_header(header_value)
    now = int(time.time())
    if abs(now - timestamp) > tolerance_seconds:
        raise UnauthorizedError(
            "SIGNATURE_EXPIRED",
            "Webhook signature timestamp is outside the allowed tolerance window",
        )

    signed_payload = f"{timestamp}.".encode() + raw_body
    expected_sig = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, provided_sig):
        raise UnauthorizedError("INVALID_SIGNATURE", "Webhook signature verification failed")


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict:
    settings = get_settings()
    raw_body = await request.body()

    verify_webhook_signature(
        raw_body=raw_body,
        header_value=x_signature,
        secret=settings.payment_webhook_secret,
        tolerance_seconds=settings.payment_webhook_tolerance_seconds,
    )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
        event_id = str(payload["id"])
        event_type = str(payload["type"])
        data = payload["data"]
        order_id = UUID(str(data["order_id"]))
        amount = Decimal(str(data["amount"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise BadRequestError(
            "INVALID_WEBHOOK_PAYLOAD", "Malformed payment webhook payload"
        ) from exc

    order_res = await db.execute(select(Order).where(Order.id == order_id).with_for_update())
    order = order_res.scalar_one_or_none()
    if order is None:
        raise NotFoundError("ORDER_NOT_FOUND", "Order referenced by payment webhook not found")

    # Idempotent insert on primary key event_id
    stmt = (
        pg_insert(PaymentEvent)
        .values(
            event_id=event_id,
            order_id=order_id,
            event_type=event_type,
            amount=amount,
            payload=payload,
        )
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(PaymentEvent.event_id)
    )
    inserted = (await db.execute(stmt)).scalar_one_or_none()
    if inserted is None:
        await db.rollback()
        return {"status": "duplicate", "event_id": event_id, "order_id": str(order_id)}

    if event_type == "payment.succeeded":
        order.payment_status = PaymentStatus.PAID.value
    elif event_type == "payment.failed":
        order.payment_status = PaymentStatus.FAILED.value

    await db.commit()

    await publish_track_event(
        redis,
        order_id,
        "payment_updated",
        {"order_id": str(order_id), "payment_status": order.payment_status},
    )
    return {
        "status": "processed",
        "event_id": event_id,
        "order_id": str(order_id),
        "payment_status": order.payment_status,
    }
