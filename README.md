# Tomato Backend

Food delivery dispatch and live-tracking backend built with **FastAPI**, **PostgreSQL**, **Redis**, and **Docker**.

## Quick Start

```bash
cp .env.example .env
docker compose up --build -d
```

- OpenAPI docs: `http://localhost:8000/docs`
- Health check: `http://localhost:8000/health`

## Architecture

- **API (`api`)**: FastAPI handling auth (JWT), order lifecycle, idempotency, HMAC-signed payment webhooks, Redis GEO rider location pings, and SSE live tracking (`GET /api/orders/:id/track`).
- **Async Dispatch Worker (`worker`)**: Separate process consuming `dispatch:queue` via Redis Streams (`XREADGROUP`), offering `READY` orders to the nearest online rider within expanding radii (`3km → 6km → 12km`). Also runs:
  - 30s offer timeout sweeper (`FOR UPDATE SKIP LOCKED`)
  - 60s stale rider offline sweeper
  - PEL crash-recovery loop (`XAUTOCLAIM`)
- **PostgreSQL**: Source of truth for orders, state transitions, payment event deduplication, and concurrency invariants (`UNIQUE` partial indexes on `dispatch_offers(order_id)` for `ACCEPTED` and `PENDING`).
- **Redis**: Hot-path storage for 5s rider location pings (`GEOADD` + `ZADD`), dispatch queue (Streams), live tracking fan-out (Pub/Sub), and atomic token-bucket rate limiting (Lua script).

## Bonus Features Included

- **Token-bucket rate limiting** (atomic Redis Lua script, per-route policies, `429` with `Retry-After`)
- **2-order route batching** (same/nearby restaurant & low detour check, respecting rider `capacity`)
- **Surge-aware dispatch** (live demand/supply multiplier on orders and ETA)

*Note: `M7` AI Support (`/api/support/ask`) is deferred for later Groq LLM tool-calling integration (`backend/src/backend/modules/support/`).*

## Development & Tests

```bash
cd backend
uv sync
uv run ruff check src tests
uv run pytest -v
```

## Load Simulator

```bash
cd backend
uv run python ../scripts/simulator.py --base-url http://localhost:8000 --riders 100 --orders 200 --duration 120
```
