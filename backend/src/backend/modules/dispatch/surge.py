from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import get_settings
from backend.db.models import Order, OrderStatus
from backend.modules.riders.location_store import count_online_riders


async def compute_surge_multiplier(
    db: AsyncSession,
    redis: Redis,
    lat: float,  # reserved for geo-cell sharding
    lng: float,
    enabled: bool = True,
) -> float:
    if not enabled:
        return 1.0

    settings = get_settings()
    pending_res = await db.execute(
        select(func.count(Order.id)).where(
            Order.status == OrderStatus.READY.value,
            Order.rider_id.is_(None),
        )
    )
    demand = int(pending_res.scalar_one() or 0)
    supply = max(1, await count_online_riders(redis, settings.rider_offline_seconds))

    ratio = demand / supply
    if ratio <= 0.6:
        return 1.0
    # Smoothly scale surge from 1.0 up to 2.5x during high demand/supply imbalance
    multiplier = 1.0 + min(1.5, (ratio - 0.6) * 0.75)
    return round(multiplier, 2)
