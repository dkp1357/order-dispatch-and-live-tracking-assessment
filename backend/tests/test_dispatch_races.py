import asyncio
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

os.environ.setdefault("EVAL_MODE", "true")
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")

from backend.core.config import get_settings
from backend.db.models import DispatchOffer, Order, OrderStatus
from backend.db.session import AsyncSessionLocal, create_redis_client
from backend.main import create_app
from backend.modules.dispatch.service import dispatch_order, expire_timed_out_offers
from backend.modules.riders.location_store import find_nearest_online_riders, update_rider_location


def _sign(body: bytes, secret: str = "whsec_aiopen_r2_test", ts: int | None = None) -> str:
    t = ts if ts is not None else int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={sig}"


async def _services_available() -> bool:
    try:
        redis = create_redis_client()
        await redis.ping()
        await redis.aclose()
        async with AsyncSessionLocal() as db:
            await db.execute(update(Order).where(Order.id == uuid.uuid4()).values(status="PLACED"))
        return True
    except Exception:
        return False


@pytest.fixture
async def client() -> AsyncClient:
    if not await _services_available():
        pytest.skip("PostgreSQL or Redis not reachable for integration tests")
    get_settings.cache_clear()
    app = create_app()
    async with app.router.lifespan_context(app):
        await app.state.redis.delete("riders:geo", "riders:last_seen")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac


async def _create_and_ready_order(
    client: AsyncClient, customer_token: str, restaurant_id: str, restaurant_token: str, key: str
) -> str:
    create_res = await client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {customer_token}", "Idempotency-Key": key},
        json={
            "restaurant_id": restaurant_id,
            "items": [{"name": "Biryani", "quantity": 2, "unit_price": 150.0}],
            "dropoff": {"lat": 12.9800, "lng": 77.6050},
        },
    )
    assert create_res.status_code == 201, create_res.text
    order_id = create_res.json()["id"]
    assert create_res.json()["total"] == 300.0

    # Idempotency check
    dup_res = await client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {customer_token}", "Idempotency-Key": key},
        json={
            "restaurant_id": restaurant_id,
            "items": [{"name": "Biryani", "quantity": 2, "unit_price": 150.0}],
        },
    )
    assert dup_res.json()["id"] == order_id

    # Accepting before payment must fail (402)
    unpaid_res = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {restaurant_token}"},
        json={"status": "ACCEPTED"},
    )
    assert unpaid_res.status_code == 402

    # Signed payment webhook
    payload = json.dumps(
        {
            "id": f"evt_{uuid.uuid4().hex}",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 300.0},
        }
    ).encode()
    wh_res = await client.post(
        "/api/payments/webhook",
        content=payload,
        headers={"Content-Type": "application/json", "X-Signature": _sign(payload)},
    )
    assert wh_res.status_code == 200
    assert wh_res.json()["status"] == "processed"

    # Duplicate webhook is idempotent
    wh_dup = await client.post(
        "/api/payments/webhook",
        content=payload,
        headers={"Content-Type": "application/json", "X-Signature": _sign(payload)},
    )
    assert wh_dup.status_code == 200
    assert wh_dup.json()["status"] == "duplicate"

    # Restaurant accepts & marks ready
    acc_res = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {restaurant_token}"},
        json={"status": "ACCEPTED"},
    )
    assert acc_res.status_code == 200

    ready_res = await client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {restaurant_token}"},
        json={"status": "READY"},
    )
    assert ready_res.status_code == 200
    assert ready_res.json()["status"] == OrderStatus.READY.value
    return order_id


async def test_parallel_accept_race_zero_double_assignment(client: AsyncClient) -> None:
    actors_res = await client.post(
        "/api/eval/actors",
        json={
            "riders": 3,
            "restaurants": 1,
            "customers": 1,
            "near": {"lat": 12.9716, "lng": 77.5946},
            "rider_capacity": 2,
        },
    )
    assert actors_res.status_code == 200
    actors = actors_res.json()
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    riders = actors["riders"]

    order_id = await _create_and_ready_order(
        client, cust["token"], rest["id"], rest["token"], f"race-{uuid.uuid4()}"
    )

    redis = create_redis_client()
    async with AsyncSessionLocal() as db:
        offered = await dispatch_order(db, redis, uuid.UUID(order_id))
        assert offered is True

    # Find which rider got the offer
    offer_id = None
    offer_rider = None
    for r in riders:
        o_res = await client.get(
            f"/api/riders/{r['id']}/offers",
            headers={"Authorization": f"Bearer {r['token']}"},
        )
        assert o_res.status_code == 200
        if o_res.json()["offers"]:
            offer_id = o_res.json()["offers"][0]["offer_id"]
            offer_rider = r
            break

    assert offer_id is not None and offer_rider is not None

    # Fire 5 concurrent accept requests for the same offer
    async def try_accept():
        return await client.post(
            f"/api/riders/{offer_rider['id']}/offers/{offer_id}/accept",
            headers={"Authorization": f"Bearer {offer_rider['token']}"},
        )

    responses = await asyncio.gather(*[try_accept() for _ in range(5)])
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 1
    assert statuses.count(409) == 4
    await redis.aclose()


async def test_accept_after_timeout_rejected_and_redispatched(client: AsyncClient) -> None:
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 12.9716, "lng": 77.5946},
                "rider_capacity": 1,
            },
        )
    ).json()
    cust = actors["customers"][0]
    rest = actors["restaurants"][0]
    riders = actors["riders"]

    order_id = await _create_and_ready_order(
        client, cust["token"], rest["id"], rest["token"], f"exp-{uuid.uuid4()}"
    )

    redis = create_redis_client()
    async with AsyncSessionLocal() as db:
        await dispatch_order(db, redis, uuid.UUID(order_id))

    # Locate first offer and backdate expires_at to simulate 30s timeout
    first_rider = None
    first_offer_id = None
    for r in riders:
        res = await client.get(
            f"/api/riders/{r['id']}/offers",
            headers={"Authorization": f"Bearer {r['token']}"},
        )
        if res.json()["offers"]:
            first_rider = r
            first_offer_id = res.json()["offers"][0]["offer_id"]
            break
    assert first_rider is not None and first_offer_id is not None

    async with AsyncSessionLocal() as db:
        await db.execute(
            update(DispatchOffer)
            .where(DispatchOffer.id == uuid.UUID(first_offer_id))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=5))
        )
        await db.commit()

    # Late accept MUST fail with 409 OFFER_EXPIRED
    late_res = await client.post(
        f"/api/riders/{first_rider['id']}/offers/{first_offer_id}/accept",
        headers={"Authorization": f"Bearer {first_rider['token']}"},
    )
    assert late_res.status_code == 409
    assert late_res.json()["error"]["code"] == "OFFER_EXPIRED"

    # Re-dispatch should pick a different rider (never the expired first_rider)
    async with AsyncSessionLocal() as db:
        await expire_timed_out_offers(db, redis)
        offered_second = await dispatch_order(db, redis, uuid.UUID(order_id))
        assert offered_second is True

    async with AsyncSessionLocal() as db:
        from sqlalchemy import select

        res = await db.execute(
            select(DispatchOffer).where(
                DispatchOffer.order_id == uuid.UUID(order_id),
                DispatchOffer.status == "PENDING",
            )
        )
        new_offer = res.scalar_one_or_none()
        assert new_offer is not None
        assert str(new_offer.rider_id) != first_rider["id"]
    await redis.aclose()


async def test_stale_rider_excluded_from_geo_queries(client: AsyncClient) -> None:
    redis = create_redis_client()
    fresh_id = uuid.uuid4()
    stale_id = uuid.uuid4()

    await update_rider_location(redis, fresh_id, 12.9716, 77.5946, timestamp=time.time())
    await update_rider_location(redis, stale_id, 12.9716, 77.5946, timestamp=time.time() - 120)

    found = await find_nearest_online_riders(
        redis, 12.9716, 77.5946, radius_km=2.0, offline_seconds=60
    )
    found_ids = {rid for rid, _ in found}
    assert fresh_id in found_ids
    assert stale_id not in found_ids
    await redis.aclose()
