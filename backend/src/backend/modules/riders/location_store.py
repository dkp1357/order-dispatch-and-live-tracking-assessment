import time
from uuid import UUID

from redis.asyncio import Redis

GEO_KEY = "riders:geo"
LAST_SEEN_KEY = "riders:last_seen"


def rider_meta_key(rider_id: UUID | str) -> str:
    return f"rider:meta:{rider_id}"


async def update_rider_location(
    redis: Redis,
    rider_id: UUID,
    lat: float,
    lng: float,
    timestamp: float | None = None,
) -> None:
    ts = timestamp if timestamp is not None else time.time()
    rid = str(rider_id)
    pipe = redis.pipeline(transaction=False)
    pipe.geoadd(GEO_KEY, (lng, lat, rid))
    pipe.zadd(LAST_SEEN_KEY, {rid: ts})
    pipe.hset(
        rider_meta_key(rid), mapping={"lat": str(lat), "lng": str(lng), "updated_at": str(ts)}
    )
    await pipe.execute()


async def find_nearest_online_riders(
    redis: Redis,
    lat: float,
    lng: float,
    radius_km: float,
    offline_seconds: int = 60,
    exclude_ids: set[UUID] | None = None,
    count: int = 25,
) -> list[tuple[UUID, float]]:
    exclude = {str(x) for x in (exclude_ids or set())}
    cutoff = time.time() - offline_seconds

    results = await redis.geosearch(
        name=GEO_KEY,
        longitude=lng,
        latitude=lat,
        radius=radius_km,
        unit="km",
        sort="ASC",
        count=count,
        withdist=True,
    )
    if not results:
        return []

    candidate_ids = [item[0] for item in results]
    pipe = redis.pipeline(transaction=False)
    for rid in candidate_ids:
        pipe.zscore(LAST_SEEN_KEY, rid)
    scores = await pipe.execute()

    online: list[tuple[UUID, float]] = []
    for (rid, dist), last_seen in zip(results, scores, strict=False):
        if rid in exclude:
            continue
        if last_seen is None or float(last_seen) < cutoff:
            continue
        online.append((UUID(rid), float(dist)))
    return online


async def count_online_riders(redis: Redis, offline_seconds: int = 60) -> int:
    cutoff = time.time() - offline_seconds
    return int(await redis.zcount(LAST_SEEN_KEY, cutoff, "+inf"))


async def pop_stale_riders(redis: Redis, offline_seconds: int = 60) -> list[UUID]:
    cutoff = time.time() - offline_seconds
    stale_ids = await redis.zrangebyscore(LAST_SEEN_KEY, "-inf", cutoff)
    if not stale_ids:
        return []

    pipe = redis.pipeline(transaction=False)
    pipe.zrem(LAST_SEEN_KEY, *stale_ids)
    pipe.zrem(GEO_KEY, *stale_ids)
    for rid in stale_ids:
        pipe.delete(rider_meta_key(rid))
    await pipe.execute()
    return [UUID(rid) for rid in stale_ids]
