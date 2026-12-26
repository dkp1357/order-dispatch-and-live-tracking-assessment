# Tomato Backend & Dispatch Console

Food delivery dispatch, live-tracking, and AI support backend built with **FastAPI**, **PostgreSQL**, **Redis**, **Docker**, and a lightweight **React + TypeScript** ops console.

## Quick Start

### Backend (Docker Compose)

```bash
cp .env.example .env
docker compose up --build -d
```

- OpenAPI docs: `http://localhost:8000/docs`
- Health checks: `http://localhost:8000/health` and `http://localhost:8000/api/health` (checks Redis & PostgreSQL)

### Frontend Console

```bash
cd frontend
cp .env.example .env
npm install
npm run dev
```

Runs at `http://localhost:5173` and proxies `/api` and `/health` to `VITE_API_URL`.

## Architecture

- **API (`api`)**: FastAPI handling JWT auth, order lifecycle & idempotency, HMAC-signed payment webhooks, Redis GEO rider location pings, SSE live tracking (`GET /api/orders/:id/track`), and AI support (`POST /api/support/ask`).
- **Async Dispatch Worker (`worker`)**: Separate process consuming `dispatch:queue` via Redis Streams (`XREADGROUP`), offering `READY` orders to the nearest online rider within expanding radii (`3km → 6km → 12km`). Also runs:
  - 30s offer timeout sweeper (`FOR UPDATE SKIP LOCKED`)
  - 60s stale rider offline sweeper
  - PEL crash-recovery loop (`XAUTOCLAIM`)
- **PostgreSQL**: Source of truth for orders, state transitions, payment event deduplication, and concurrency invariants (`UNIQUE` partial indexes on `dispatch_offers(order_id)` for `ACCEPTED` and `PENDING`).
- **Redis**: Hot-path storage for 5s rider location pings (`GEOADD` + `ZADD`), dispatch queue (Streams), live tracking fan-out (Pub/Sub), and atomic token-bucket rate limiting (Lua script).

## Key Features

- **Core**: Role-based JWT auth, strict order state machine with payment gate, Redis GEO + 60s offline detection, race-safe async dispatch, SSE live tracking with ETA, and HMAC-SHA256 payment webhooks with replay protection & idempotency.
- **AI Support**: `POST /api/support/ask` powered by **Groq** (`openai/gpt-oss-120b`) with tool calls (`get_order_status`, `get_order_timeline`, `classify_delay_reason`) grounded strictly in real order data.
- **Bonus Features**:
  - **Token-bucket rate limiting** (atomic Redis Lua script, per-route policies, `429` with `Retry-After`)
  - **2-order route batching** (pickup proximity & detour checks, respecting rider `capacity`)
  - **Surge-aware dispatch** (live demand/supply multiplier on orders and ETA)

## Production Deployment (Render & Netlify)

- **Backend**:
  - `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`
  - `CORS_ALLOWED_ORIGINS=`
  - `PAYMENT_WEBHOOK_SECRET=`
  - `EVAL_MODE=true` (only when automated eval hooks are needed)
  - `GROQ_API_KEY=<your-groq-key>` (for `POST /api/support/ask`)
- **Frontend**:
  - `VITE_API_URL=`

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
uv run python scripts/simulator.py --base-url http://localhost:8000 --riders 100 --orders 200 --duration 120
```
