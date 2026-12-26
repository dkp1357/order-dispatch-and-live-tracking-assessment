# Tomato Architecture

## System Diagram

```mermaid
flowchart LR
    C[Customer / Eval Suite] -->|HTTP + SSE| API[FastAPI API]
    R[Restaurant] -->|HTTP| API
    D[Rider / Simulator] -->|5s Location Pings| API
    P[Payment Provider] -->|HMAC Webhook| API

    subgraph Deployable["Backend Services"]
        API --> RL[Token Bucket Lua Limiter]
        RL --> MOD[Auth / Orders / Riders / Payments / Support / Eval]
        WORKER[Async Dispatch Worker + Sweepers]
    end

    MOD <--> PG[(PostgreSQL 16)]
    MOD <--> RD[(Redis 7: GEO, Streams, Pub/Sub, Lua)]
    WORKER <--> RD
    WORKER <--> PG
    MOD -->|Tool Calls| GROQ[Groq LLM: openai/gpt-oss-120b]
    RD -->|Pub/Sub| SSE[SSE Tracking Gateway]
    SSE --> C
```

## Data Model (PostgreSQL)

- **`users`**: `id` (UUID PK), `email` (unique, nullable for eval), `password_hash`, `role` (`customer|restaurant|rider|admin`), `name`, `created_at`.
- **`restaurants`**: `id` (UUID PK), `user_id` (FK), `name`, `lat`, `lng`, `created_at`.
- **`riders`**: `id` (UUID PK), `user_id` (FK), `capacity`, `is_online`, `active_order_count`, `last_lat`, `last_lng`, `last_seen_at`.
- **`orders`**: `id` (UUID PK), `customer_id`, `restaurant_id`, `rider_id` (nullable), `status`, `payment_status`, `items` (JSONB), `total`, `currency`, `pickup_lat/lng`, `dropoff_lat/lng`, `idempotency_key` (unique per `(customer_id, idempotency_key)`), `surge_multiplier`, `eta_seconds`, lifecycle timestamps (`accepted_at`, `ready_at`, `picked_up_at`, `delivered_at`, `cancelled_at`).
- **`order_events`**: immutable audit log of every status transition (`order_id`, `from_status`, `to_status`, `actor_id`, `actor_role`, `metadata_json`, `created_at`).
- **`dispatch_offers`**: `id` (UUID PK), `order_id`, `rider_id`, `status` (`PENDING|ACCEPTED|EXPIRED|REJECTED|CANCELLED`), `distance_km`, `score`, `is_batched`, `expires_at`, `responded_at`.
  - **Partial unique index** `uq_dispatch_offer_accepted_order` on `(order_id) WHERE status = 'ACCEPTED'`.
  - **Partial unique index** `uq_dispatch_offer_pending_order` on `(order_id) WHERE status = 'PENDING'`.
- **`payment_events`**: `event_id` (PK for webhook idempotency), `order_id`, `event_type`, `amount`, `payload` (JSONB), `processed_at`.

## Redis Data Structures

- `riders:geo` — Redis GEO set for `GEOADD` / `GEOSEARCH` nearest-rider queries.
- `riders:last_seen` — Sorted set (`ZADD` timestamp) for 60s offline detection (`ZRANGEBYSCORE`).
- `rider:meta:{id}` — Hash storing latest `lat`, `lng`, `updated_at`.
- `dispatch:queue` — Redis Stream consumed via `XREADGROUP` with `XAUTOCLAIM` PEL recovery.
- `order:{id}:track` — Redis Pub/Sub channel fanning out status, assignment, and location+ETA updates to SSE clients.
- `ratelimit:{bucket}:{subject}` — Atomic token-bucket state managed by a Redis Lua script.

## Key Engineering Decisions & Trade-offs

1. **Preventing Double Assignment**: Enforced in PostgreSQL (not solely Redis locks). Offer acceptance locks `dispatch_offers`, `orders`, and `riders` rows (`SELECT ... FOR UPDATE`), verifies `rider_id IS NULL` and `active_order_count < capacity`, and is backed by partial unique indexes on `dispatch_offers(order_id)`.
2. **Accept After 30s Timeout**: Checked both synchronously inside `accept_offer` (`expires_at <= now()` returns `409 OFFER_EXPIRED` and re-enqueues the order) and asynchronously by the 1s timeout sweeper (`FOR UPDATE SKIP LOCKED`).
3. **Scaling 5s Location Writes**: Pings write exclusively to Redis via a single non-transactional pipeline (`GEOADD`, `ZADD`, `HSET`) with zero PostgreSQL writes on the hot path.
4. **Redis Streams vs. Celery/RabbitMQ**: Streams keep infrastructure minimal (already running Redis for GEO/PubSub/rate limiting) while still giving consumer groups, acks, and crash recovery (`XAUTOCLAIM`).
5. **SSE vs. WebSockets**: Customer tracking is strictly server→client push. SSE works cleanly over standard HTTP, auto-reconnects, and avoids stateful WebSocket framing overhead.
6. **AI Support Grounding (M7)**: Uses Groq `openai/gpt-oss-120b` with `temperature=0.0`, max 3 tool-call rounds, and role-scoped read-only tools (`get_order_status`, `get_order_timeline`, `classify_delay_reason`). The system prompt forbids inventing statuses or ETAs.
