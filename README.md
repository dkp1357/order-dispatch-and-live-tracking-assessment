# Tomato Backend & Dispatch Console

Food delivery dispatch, live-tracking, and AI support backend built with **FastAPI**, **PostgreSQL**, **Redis**, **Docker**, and a lightweight **React + TypeScript** ops console.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the system diagram, data model, and engineering trade-offs.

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

## Environment Variables

Templates are provided in [`.env.example`](.env.example) (backend) and [`frontend/.env.example`](frontend/.env.example) (frontend).

| Variable | Service | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Backend | Async PostgreSQL connection string |
| `REDIS_URL` | Backend | Redis URL (GEO, Streams, Pub/Sub, Lua rate limiter) |
| `JWT_SECRET` | Backend | Signing key for JWT bearer tokens |
| `CORS_ALLOWED_ORIGINS` | Backend | Comma-separated allowed origins (e.g. Netlify URL) |
| `PAYMENT_WEBHOOK_SECRET` | Backend | HMAC-SHA256 secret (`whsec_aiopen_r2_test` for eval) |
| `EVAL_MODE` | Backend | Enables `POST /api/eval/actors` when `true` |
| `GROQ_API_KEY` | Backend | Groq API key for `POST /api/support/ask` |
| `VITE_API_URL` | Frontend | Backend base URL (e.g. Render URL) |

## Test Logins & Actor Setup

No hardcoded production credentials are committed. Create test actors on demand:

1. **Automated Eval / Quick Start** (requires `EVAL_MODE=true`):

   ```bash
   curl -X POST http://localhost:8000/api/eval/actors \
     -H "Content-Type: application/json" \
     -d '{"riders": 3, "restaurants": 1, "customers": 1, "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2}'
   ```

   Returns ready-to-use JWT tokens for every created `rider`, `restaurant`, and `customer`.
2. **Standard Auth**: Register via `POST /api/auth/register` (`customer`, `restaurant`, `rider`, `admin`) and log in via `POST /api/auth/login`.

## Feature Status

| Requirement | Status | Notes |
| --- | --- | --- |
| **M1** Auth & roles | Done | JWT (`customer`, `restaurant`, `rider`, `admin`), consistent error JSON |
| **M2** Order state machine & idempotency | Done | `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED` + role-scoped `CANCELLED`, `Idempotency-Key` |
| **M3** Rider locations & offline detection | Done | Redis GEO + `riders:last_seen` ZSET; silent > 60s marked offline |
| **M4** Async race-safe dispatch | Done | Redis Streams worker, 30s timeout sweeper, PG partial unique indexes + `FOR UPDATE` |
| **M5** Live tracking & ETA | Done | SSE `GET /api/orders/:id/track` via Redis Pub/Sub with dynamic Haversine ETA |
| **M6** Payment webhooks | Done | Raw-body HMAC-SHA256 verification, replay tolerance, `event_id` idempotency |
| **M7** AI support | Done | `POST /api/support/ask` via Groq (`openai/gpt-oss-120b`) + read-only tool calls + delay classifier |
| **G1** Dispatch race tests | Done | `backend/tests/test_dispatch_races.py` verified against live Postgres & Redis |
| **G2** Load simulator | Done | `backend/scripts/simulator.py` (100 moving riders, 200–300 orders) |
| **Bonus** Token-bucket rate limiting | Done | Atomic Redis Lua script with `429` + `Retry-After` |
| **Bonus** 2-order batching | Done | Pickup proximity & detour check respecting rider `capacity` |
| **Bonus** Surge-aware dispatch | Done | Live demand/supply multiplier affecting ETA & dispatch |

## AI Usage Log

- Used an AI coding assistant (Antigravity / Gemini) to:
  - Draft the implementation plan and modular FastAPI architecture (`core/`, `db/`, `modules/`).
  - Generate boilerplate for SQLAlchemy models, Alembic migrations, Redis Lua token-bucket middleware, SSE streaming, unit/race tests, and the React/TS ops console.
  - Refactor hardcoded URLs/CORS to env-driven configuration for Render & Netlify.
- Verified locally with `ruff check`, `alembic upgrade head`, `pytest -v` (live PostgreSQL + Redis), `npm run build`, and `oxlint`.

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
