import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backend.db.models import Order, OrderStatus, PaymentStatus
from backend.modules.support.tools import classify_delay_from_order


def _make_order(
    status: str,
    payment_status: str = PaymentStatus.PAID.value,
    rider_id: uuid.UUID | None = None,
    age_seconds: int = 0,
) -> Order:
    ts = datetime.now(UTC) - timedelta(seconds=age_seconds)
    return Order(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        restaurant_id=uuid.uuid4(),
        rider_id=rider_id,
        status=status,
        payment_status=payment_status,
        items=[],
        total=Decimal("250.00"),
        pickup_lat=12.9716,
        pickup_lng=77.5946,
        dropoff_lat=12.9800,
        dropoff_lng=77.6050,
        idempotency_key="k-sup",
        created_at=ts,
        accepted_at=ts,
        ready_at=ts,
        picked_up_at=ts,
        updated_at=ts,
    )


def test_classify_delay_payment_pending() -> None:
    order = _make_order(OrderStatus.PLACED.value, payment_status=PaymentStatus.PENDING.value)
    assert classify_delay_from_order(order)["delay_reason"] == "PAYMENT_PENDING"


def test_classify_delay_dispatch_wait() -> None:
    order = _make_order(OrderStatus.READY.value, rider_id=None, age_seconds=120)
    assert classify_delay_from_order(order)["delay_reason"] == "DISPATCH_WAIT"


def test_classify_delay_prep_delay() -> None:
    order = _make_order(OrderStatus.ACCEPTED.value, age_seconds=1000)
    assert classify_delay_from_order(order)["delay_reason"] == "RESTAURANT_PREP_DELAY"


def test_classify_delay_delivered_and_cancelled() -> None:
    assert (
        classify_delay_from_order(_make_order(OrderStatus.DELIVERED.value))["delay_reason"]
        == "NONE"
    )
    assert (
        classify_delay_from_order(_make_order(OrderStatus.CANCELLED.value))["delay_reason"]
        == "CANCELLED"
    )
