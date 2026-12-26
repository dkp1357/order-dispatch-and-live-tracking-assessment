import math

EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return EARTH_RADIUS_KM * c


def estimate_eta_seconds(
    distance_km: float,
    average_speed_kmh: float = 25.0,
    buffer_seconds: int = 120,
    surge_multiplier: float = 1.0,
) -> int:
    effective_speed = max(5.0, average_speed_kmh / max(1.0, min(surge_multiplier, 1.8)))
    travel_seconds = (max(0.0, distance_km) / effective_speed) * 3600.0
    return int(round(travel_seconds + buffer_seconds))


def estimate_order_eta_seconds(
    rider_lat: float | None,
    rider_lng: float | None,
    pickup_lat: float,
    pickup_lng: float,
    dropoff_lat: float,
    dropoff_lng: float,
    status: str,
    average_speed_kmh: float = 25.0,
    surge_multiplier: float = 1.0,
) -> int:
    if status == "DELIVERED":
        return 0
    if status == "CANCELLED":
        return 0

    if status == "PICKED_UP" and rider_lat is not None and rider_lng is not None:
        dist = haversine_km(rider_lat, rider_lng, dropoff_lat, dropoff_lng)
        return estimate_eta_seconds(
            dist, average_speed_kmh, buffer_seconds=60, surge_multiplier=surge_multiplier
        )

    pickup_to_dropoff = haversine_km(pickup_lat, pickup_lng, dropoff_lat, dropoff_lng)
    if rider_lat is not None and rider_lng is not None:
        rider_to_pickup = haversine_km(rider_lat, rider_lng, pickup_lat, pickup_lng)
        return estimate_eta_seconds(
            rider_to_pickup + pickup_to_dropoff,
            average_speed_kmh,
            buffer_seconds=120,
            surge_multiplier=surge_multiplier,
        )

    # No rider assigned yet: include estimated dispatch/prep buffer
    prep_buffer = 600 if status in {"PLACED", "ACCEPTED"} else 300
    return estimate_eta_seconds(
        pickup_to_dropoff,
        average_speed_kmh,
        buffer_seconds=prep_buffer,
        surge_multiplier=surge_multiplier,
    )
