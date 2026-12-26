#!/usr/bin/env python3
"""Load simulator for Tomato: spawns moving riders and creates burst orders.

Usage:
    python scripts/simulator.py --base-url http://localhost:8000 --riders 100 --orders 200 --duration 120
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import random
import time
import uuid

import httpx


def sign_webhook(body: bytes, secret: str) -> str:
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


async def rider_loop(
    client: httpx.AsyncClient,
    rider: dict,
    base_lat: float,
    base_lng: float,
    stop_event: asyncio.Event,
    stats: dict,
    order_assignments: dict[str, set[str]],
    rider_active: dict[str, int],
) -> None:
    lat = base_lat + random.uniform(-0.015, 0.015)
    lng = base_lng + random.uniform(-0.015, 0.015)
    headers = {"Authorization": f"Bearer {rider['token']}"}

    while not stop_event.is_set():
        lat += random.uniform(-0.0005, 0.0005)
        lng += random.uniform(-0.0005, 0.0005)
        try:
            await client.post(
                f"/api/riders/{rider['id']}/location",
                json={"lat": lat, "lng": lng},
                headers=headers,
            )
            offers_res = await client.get(f"/api/riders/{rider['id']}/offers", headers=headers)
            if offers_res.status_code == 200:
                for offer in offers_res.json().get("offers", []):
                    acc = await client.post(
                        f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
                        headers=headers,
                    )
                    if acc.status_code == 200:
                        oid = offer["order_id"]
                        order_assignments.setdefault(oid, set()).add(rider["id"])
                        if len(order_assignments[oid]) > 1:
                            stats["double_assignments"] += 1
                        rider_active[rider["id"]] = rider_active.get(rider["id"], 0) + 1
                        if rider_active[rider["id"]] > rider["capacity"]:
                            stats["capacity_violations"] += 1
                        if acc.json().get("is_batched"):
                            stats["batched_orders"] += 1
                        stats["accepted_offers"] += 1
                        # Complete delivery asynchronously
                        asyncio.create_task(
                            complete_delivery(client, oid, headers, stats, rider_active, rider["id"])
                        )
        except httpx.HTTPError:
            stats["errors"] += 1
        await asyncio.sleep(5.0)


async def complete_delivery(
    client: httpx.AsyncClient,
    order_id: str,
    headers: dict,
    stats: dict,
    rider_active: dict[str, int],
    rider_id: str,
) -> None:
    try:
        await asyncio.sleep(random.uniform(1.0, 3.0))
        r1 = await client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "PICKED_UP"},
            headers=headers,
        )
        if r1.status_code != 200:
            return
        await asyncio.sleep(random.uniform(2.0, 5.0))
        r2 = await client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "DELIVERED"},
            headers=headers,
        )
        if r2.status_code == 200:
            stats["delivered"] += 1
            rider_active[rider_id] = max(0, rider_active.get(rider_id, 1) - 1)
    except httpx.HTTPError:
        stats["errors"] += 1


async def run_order(
    client: httpx.AsyncClient,
    customer: dict,
    restaurant: dict,
    secret: str,
    delay: float,
    stats: dict,
    order_assignments: dict[str, set[str]],
) -> None:
    await asyncio.sleep(delay)
    try:
        create_res = await client.post(
            "/api/orders",
            headers={
                "Authorization": f"Bearer {customer['token']}",
                "Idempotency-Key": f"sim-{uuid.uuid4().hex}",
            },
            json={
                "restaurant_id": restaurant["id"],
                "items": [{"name": "Combo Meal", "quantity": 1, "unit_price": 250.0}],
                "dropoff": {
                    "lat": 12.9716 + random.uniform(-0.02, 0.02),
                    "lng": 77.5946 + random.uniform(-0.02, 0.02),
                },
            },
        )
        if create_res.status_code != 201:
            stats["errors"] += 1
            return
        order = create_res.json()
        oid = order["id"]
        stats["orders_created"] += 1

        wh_body = json.dumps(
            {
                "id": f"sim_evt_{uuid.uuid4().hex}",
                "type": "payment.succeeded",
                "data": {"order_id": oid, "amount": order["total"]},
            }
        ).encode()
        await client.post(
            "/api/payments/webhook",
            content=wh_body,
            headers={
                "Content-Type": "application/json",
                "X-Signature": sign_webhook(wh_body, secret),
            },
        )

        rest_headers = {"Authorization": f"Bearer {restaurant['token']}"}
        await client.post(f"/api/orders/{oid}/status", json={"status": "ACCEPTED"}, headers=rest_headers)
        t_ready = time.monotonic()
        await client.post(f"/api/orders/{oid}/status", json={"status": "READY"}, headers=rest_headers)

        # Measure time until assigned (up to 30s)
        while time.monotonic() - t_ready < 30.0:
            if oid in order_assignments:
                stats["dispatch_latencies"].append(time.monotonic() - t_ready)
                return
            await asyncio.sleep(0.5)
    except httpx.HTTPError:
        stats["errors"] += 1


async def main() -> None:
    parser = argparse.ArgumentParser(description="Tomato load simulator")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--restaurants", type=int, default=10)
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--duration", type=float, default=120.0)
    parser.add_argument("--webhook-secret", default="whsec_aiopen_r2_test")
    args = parser.parse_args()

    stats: dict = {
        "orders_created": 0,
        "accepted_offers": 0,
        "delivered": 0,
        "batched_orders": 0,
        "double_assignments": 0,
        "capacity_violations": 0,
        "errors": 0,
        "dispatch_latencies": [],
    }
    order_assignments: dict[str, set[str]] = {}
    rider_active: dict[str, int] = {}
    stop_event = asyncio.Event()

    async with httpx.AsyncClient(base_url=args.base_url, timeout=15.0) as client:
        actors_res = await client.post(
            "/api/eval/actors",
            json={
                "riders": args.riders,
                "restaurants": args.restaurants,
                "customers": min(args.orders, 200),
                "near": {"lat": 12.9716, "lng": 77.5946},
                "rider_capacity": 2,
            },
        )
        actors_res.raise_for_status()
        actors = actors_res.json()

        rider_tasks = [
            asyncio.create_task(
                rider_loop(
                    client,
                    r,
                    12.9716,
                    77.5946,
                    stop_event,
                    stats,
                    order_assignments,
                    rider_active,
                )
            )
            for r in actors["riders"]
        ]

        order_tasks = [
            asyncio.create_task(
                run_order(
                    client,
                    random.choice(actors["customers"]),
                    random.choice(actors["restaurants"]),
                    args.webhook_secret,
                    random.uniform(0.0, args.duration),
                    stats,
                    order_assignments,
                )
            )
            for _ in range(args.orders)
        ]

        await asyncio.gather(*order_tasks)
        await asyncio.sleep(10.0)
        stop_event.set()
        await asyncio.gather(*rider_tasks, return_exceptions=True)

    latencies = sorted(stats["dispatch_latencies"])
    p50 = latencies[len(latencies) // 2] if latencies else 0.0
    p95 = latencies[int(len(latencies) * 0.95)] if latencies else 0.0

    print("=== Tomato Simulator Summary ===")
    print(f"orders_created={stats['orders_created']}")
    print(f"accepted_offers={stats['accepted_offers']}")
    print(f"delivered={stats['delivered']}")
    print(f"batched_orders={stats['batched_orders']}")
    print(f"double_assignments={stats['double_assignments']}")
    print(f"capacity_violations={stats['capacity_violations']}")
    print(f"errors={stats['errors']}")
    print(f"dispatch_latency_p50={p50:.2f}s p95={p95:.2f}s")


if __name__ == "__main__":
    asyncio.run(main())
