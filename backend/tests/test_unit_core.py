import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal

import pytest

from backend.core.errors import (
    ConflictError,
    ForbiddenError,
    PaymentRequiredError,
    UnauthorizedError,
)
from backend.core.geo import estimate_order_eta_seconds, haversine_km
from backend.core.security import UserRole, create_access_token, decode_access_token
from backend.db.models import Order, OrderStatus, PaymentStatus
from backend.modules.dispatch.batching import evaluate_batch_candidate
from backend.modules.orders.state_machine import validate_transition
from backend.modules.payments.router import verify_webhook_signature


def test_haversine_and_eta() -> None:
    # Bangalore MG Road -> Indiranagar (~4km)
    dist = haversine_km(12.9716, 77.5946, 12.9784, 77.6408)
    assert 4.0 < dist < 6.0

    eta_unassigned = estimate_order_eta_seconds(
        None, None, 12.9716, 77.5946, 12.9784, 77.6408, "PLACED"
    )
    eta_picked_up = estimate_order_eta_seconds(
        12.975, 77.62, 12.9716, 77.5946, 12.9784, 77.6408, "PICKED_UP"
    )
    eta_delivered = estimate_order_eta_seconds(
        12.9784, 77.6408, 12.9716, 77.5946, 12.9784, 77.6408, "DELIVERED"
    )
    assert eta_unassigned > eta_picked_up > 0
    assert eta_delivered == 0


def test_jwt_roundtrip() -> None:
    uid = uuid.uuid4()
    actor = uuid.uuid4()
    token = create_access_token(uid, UserRole.RIDER, actor_id=actor)
    parsed = decode_access_token(token)
    assert parsed.user_id == uid
    assert parsed.actor_id == actor
    assert parsed.role == UserRole.RIDER


def test_state_machine_legal_and_illegal() -> None:
    # Paid order can be accepted by restaurant
    validate_transition(
        OrderStatus.PLACED, OrderStatus.ACCEPTED, UserRole.RESTAURANT, PaymentStatus.PAID
    )

    # Unpaid order cannot be accepted
    with pytest.raises(PaymentRequiredError):
        validate_transition(
            OrderStatus.PLACED, OrderStatus.ACCEPTED, UserRole.RESTAURANT, PaymentStatus.PENDING
        )

    # Cannot jump PLACED -> READY
    with pytest.raises(ConflictError):
        validate_transition(
            OrderStatus.PLACED, OrderStatus.READY, UserRole.RESTAURANT, PaymentStatus.PAID
        )

    # Customer cannot mark READY
    with pytest.raises(ForbiddenError):
        validate_transition(
            OrderStatus.ACCEPTED, OrderStatus.READY, UserRole.CUSTOMER, PaymentStatus.PAID
        )

    # Customer can cancel PLACED & ACCEPTED, not READY
    validate_transition(
        OrderStatus.PLACED, OrderStatus.CANCELLED, UserRole.CUSTOMER, PaymentStatus.PENDING
    )
    validate_transition(
        OrderStatus.ACCEPTED, OrderStatus.CANCELLED, UserRole.CUSTOMER, PaymentStatus.PAID
    )
    with pytest.raises(ForbiddenError):
        validate_transition(
            OrderStatus.READY, OrderStatus.CANCELLED, UserRole.CUSTOMER, PaymentStatus.PAID
        )

    # Restaurant can cancel READY
    validate_transition(
        OrderStatus.READY, OrderStatus.CANCELLED, UserRole.RESTAURANT, PaymentStatus.PAID
    )

    # Nobody can cancel after PICKED_UP
    with pytest.raises(ConflictError):
        validate_transition(
            OrderStatus.PICKED_UP, OrderStatus.CANCELLED, UserRole.ADMIN, PaymentStatus.PAID
        )


def test_webhook_signature_verification() -> None:
    secret = "whsec_aiopen_r2_test"
    body = json.dumps(
        {"id": "evt_1", "type": "payment.succeeded", "data": {"order_id": "x", "amount": 100}}
    ).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()

    # Valid
    verify_webhook_signature(body, f"t={ts},v1={sig}", secret, tolerance_seconds=300)

    # Forged signature
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(body, f"t={ts},v1={'0' * 64}", secret, tolerance_seconds=300)

    # Replayed / stale timestamp
    old_ts = ts - 600
    old_sig = hmac.new(secret.encode(), f"{old_ts}.".encode() + body, hashlib.sha256).hexdigest()
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(body, f"t={old_ts},v1={old_sig}", secret, tolerance_seconds=300)


def test_batching_candidate_evaluation() -> None:
    o1 = Order(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        restaurant_id=uuid.uuid4(),
        status=OrderStatus.READY.value,
        payment_status=PaymentStatus.PAID.value,
        items=[],
        total=Decimal("100.00"),
        pickup_lat=12.9716,
        pickup_lng=77.5946,
        dropoff_lat=12.9800,
        dropoff_lng=77.6050,
        idempotency_key="k1",
    )
    o_near = Order(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        restaurant_id=uuid.uuid4(),
        status=OrderStatus.READY.value,
        payment_status=PaymentStatus.PAID.value,
        items=[],
        total=Decimal("120.00"),
        pickup_lat=12.9720,
        pickup_lng=77.5950,
        dropoff_lat=12.9810,
        dropoff_lng=77.6060,
        idempotency_key="k2",
    )
    o_far = Order(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        restaurant_id=uuid.uuid4(),
        status=OrderStatus.READY.value,
        payment_status=PaymentStatus.PAID.value,
        items=[],
        total=Decimal("120.00"),
        pickup_lat=13.0500,
        pickup_lng=77.7000,
        dropoff_lat=13.0600,
        dropoff_lng=77.7100,
        idempotency_key="k3",
    )

    ok_near, detour = evaluate_batch_candidate([o1], o_near)
    assert ok_near is True
    assert detour < 2.0

    ok_far, _ = evaluate_batch_candidate([o1], o_far)
    assert ok_far is False
