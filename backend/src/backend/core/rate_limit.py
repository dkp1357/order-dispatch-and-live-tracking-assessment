import time

from fastapi import Request
from redis.asyncio import Redis
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from backend.core.config import get_settings
from backend.core.errors import error_response

TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now_ms = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])

if tokens == nil or last_ts == nil then
  tokens = capacity
  last_ts = now_ms
else
  local elapsed = math.max(0, now_ms - last_ts) / 1000.0
  tokens = math.min(capacity, tokens + elapsed * refill_rate)
  last_ts = now_ms
end

local allowed = 0
local retry_after = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry_after = math.ceil((cost - tokens) / refill_rate)
end

local ttl = math.max(60, math.ceil(capacity / refill_rate) + 60)
redis.call('HMSET', key, 'tokens', tokens, 'ts', last_ts)
redis.call('EXPIRE', key, ttl)

return {allowed, math.floor(tokens), retry_after}
"""


async def check_token_bucket(
    redis: Redis,
    key: str,
    capacity: int,
    refill_per_sec: float,
    cost: int = 1,
) -> tuple[bool, int, int]:
    now_ms = int(time.time() * 1000)
    result = await redis.eval(
        TOKEN_BUCKET_LUA,
        1,
        f"ratelimit:{key}",
        str(capacity),
        str(refill_per_sec),
        str(now_ms),
        str(cost),
    )
    allowed = bool(int(result[0]))
    remaining = int(result[1])
    retry_after = int(result[2])
    return allowed, remaining, retry_after


def _pick_bucket_policy(path: str) -> tuple[str, int, float] | None:
    settings = get_settings()
    if path in {"/health", "/docs", "/openapi.json", "/redoc"}:
        return None
    if path.startswith("/api/payments/webhook") or path.startswith("/api/eval/"):
        return None
    if path.endswith("/track"):
        return None
    if path.endswith("/location"):
        return (
            "location",
            settings.rate_limit_location_capacity,
            settings.rate_limit_location_refill_per_sec,
        )
    if path == "/api/orders":
        return (
            "orders",
            settings.rate_limit_order_capacity,
            settings.rate_limit_order_refill_per_sec,
        )
    return (
        "default",
        settings.rate_limit_default_capacity,
        settings.rate_limit_default_refill_per_sec,
    )


class TokenBucketRateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return await call_next(request)

        policy = _pick_bucket_policy(request.url.path)
        if policy is None:
            return await call_next(request)

        redis: Redis | None = getattr(request.app.state, "redis", None)
        if redis is None:
            return await call_next(request)

        bucket_name, capacity, refill_rate = policy
        # Key by bearer token prefix (if present) or client IP so individual actors get own buckets
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            subject = f"tok:{auth_header[-16:]}"
        else:
            subject = f"ip:{request.client.host if request.client else 'unknown'}"

        allowed, remaining, retry_after = await check_token_bucket(
            redis=redis,
            key=f"{bucket_name}:{subject}",
            capacity=capacity,
            refill_per_sec=refill_rate,
        )
        if not allowed:
            return error_response(
                request,
                status_code=429,
                code="RATE_LIMITED",
                message="Rate limit exceeded",
                details={"bucket": bucket_name, "retry_after_seconds": max(1, retry_after)},
                headers={
                    "Retry-After": str(max(1, retry_after)),
                    "X-RateLimit-Remaining": str(max(0, remaining)),
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Remaining"] = str(max(0, remaining))
        return response
