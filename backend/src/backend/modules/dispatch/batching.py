from backend.core.geo import haversine_km
from backend.db.models import Order


def evaluate_batch_candidate(
    existing_orders: list[Order],
    new_order: Order,
    max_pickup_proximity_km: float = 1.5,
    max_detour_km: float = 2.0,
) -> tuple[bool, float]:
    """Check if `new_order` can be batched cleanly onto a rider's current active order(s).

    Returns (is_batchable, estimated_detour_km).
    """
    if not existing_orders:
        return True, 0.0

    if len(existing_orders) >= 2:
        return False, 999.0

    first = existing_orders[0]
    pickup_gap = haversine_km(
        first.pickup_lat, first.pickup_lng, new_order.pickup_lat, new_order.pickup_lng
    )
    if pickup_gap > max_pickup_proximity_km:
        return False, pickup_gap

    # Compare direct route vs chained route (first pickup -> new pickup -> dropoffs)
    base_dist = haversine_km(
        first.pickup_lat, first.pickup_lng, first.dropoff_lat, first.dropoff_lng
    )
    combined_a = (
        pickup_gap
        + haversine_km(
            new_order.pickup_lat, new_order.pickup_lng, first.dropoff_lat, first.dropoff_lng
        )
        + haversine_km(
            first.dropoff_lat, first.dropoff_lng, new_order.dropoff_lat, new_order.dropoff_lng
        )
    )
    combined_b = (
        pickup_gap
        + haversine_km(
            new_order.pickup_lat, new_order.pickup_lng, new_order.dropoff_lat, new_order.dropoff_lng
        )
        + haversine_km(
            new_order.dropoff_lat, new_order.dropoff_lng, first.dropoff_lat, first.dropoff_lng
        )
    )
    detour = min(combined_a, combined_b) - base_dist
    detour = max(0.0, detour)
    return detour <= max_detour_km, round(detour, 3)
