import random
import time
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.security import UserRole, create_access_token
from backend.db.models import Restaurant, Rider, User
from backend.db.session import get_db, get_redis
from backend.modules.riders.location_store import update_rider_location

router = APIRouter(prefix="/api/eval", tags=["eval"])


class NearLocation(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class EvalActorsRequest(BaseModel):
    riders: int = Field(default=0, ge=0, le=500)
    restaurants: int = Field(default=0, ge=0, le=200)
    customers: int = Field(default=0, ge=0, le=500)
    near: NearLocation
    rider_capacity: int = Field(default=2, ge=1, le=20)


class EvalRiderOut(BaseModel):
    id: UUID
    token: str
    capacity: int


class EvalActorOut(BaseModel):
    id: UUID
    token: str


class EvalActorsResponse(BaseModel):
    riders: list[EvalRiderOut]
    restaurants: list[EvalActorOut]
    customers: list[EvalActorOut]


@router.post("/actors", response_model=EvalActorsResponse)
async def create_eval_actors(
    payload: EvalActorsRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> EvalActorsResponse:
    rng = random.Random(time.time_ns())
    riders_out: list[EvalRiderOut] = []
    restaurants_out: list[EvalActorOut] = []
    customers_out: list[EvalActorOut] = []

    rider_coords: list[tuple[UUID, float, float]] = []

    for i in range(payload.riders):
        user = User(role=UserRole.RIDER.value, name=f"eval-rider-{i + 1}")
        db.add(user)
        await db.flush()

        # Small jitter (~200m) around `near` so riders are discoverable immediately
        lat = payload.near.lat + rng.uniform(-0.002, 0.002)
        lng = payload.near.lng + rng.uniform(-0.002, 0.002)
        rider = Rider(
            user_id=user.id,
            capacity=payload.rider_capacity,
            is_online=True,
            active_order_count=0,
            last_lat=lat,
            last_lng=lng,
        )
        db.add(rider)
        await db.flush()
        rider_coords.append((rider.id, lat, lng))

        token = create_access_token(user_id=user.id, role=UserRole.RIDER, actor_id=rider.id)
        riders_out.append(EvalRiderOut(id=rider.id, token=token, capacity=rider.capacity))

    for i in range(payload.restaurants):
        user = User(role=UserRole.RESTAURANT.value, name=f"eval-restaurant-{i + 1}")
        db.add(user)
        await db.flush()

        lat = payload.near.lat + rng.uniform(-0.003, 0.003)
        lng = payload.near.lng + rng.uniform(-0.003, 0.003)
        restaurant = Restaurant(user_id=user.id, name=f"Eval Kitchen {i + 1}", lat=lat, lng=lng)
        db.add(restaurant)
        await db.flush()

        token = create_access_token(
            user_id=user.id, role=UserRole.RESTAURANT, actor_id=restaurant.id
        )
        restaurants_out.append(EvalActorOut(id=restaurant.id, token=token))

    for i in range(payload.customers):
        user = User(role=UserRole.CUSTOMER.value, name=f"eval-customer-{i + 1}")
        db.add(user)
        await db.flush()

        token = create_access_token(user_id=user.id, role=UserRole.CUSTOMER, actor_id=user.id)
        customers_out.append(EvalActorOut(id=user.id, token=token))

    await db.commit()

    # Seed eval riders into Redis GEO/last_seen so dispatch works even before first ping
    for rider_id, lat, lng in rider_coords:
        await update_rider_location(redis, rider_id, lat, lng)

    return EvalActorsResponse(
        riders=riders_out,
        restaurants=restaurants_out,
        customers=customers_out,
    )
