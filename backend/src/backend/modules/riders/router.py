from uuid import UUID

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.security import AuthenticatedUser, UserRole, require_roles
from backend.db.session import get_db, get_redis
from backend.modules.riders.schemas import (
    AcceptOfferResponse,
    RiderLocationRequest,
    RiderLocationResponse,
    RiderOffersResponse,
)
from backend.modules.riders.service import (
    accept_offer,
    ingest_location,
    list_pending_offers,
    reject_offer,
)

router = APIRouter(prefix="/api/riders", tags=["riders"])


@router.post("/{rider_id}/location", response_model=RiderLocationResponse)
async def update_location_endpoint(
    rider_id: UUID,
    payload: RiderLocationRequest,
    current_user: AuthenticatedUser = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> RiderLocationResponse:
    return await ingest_location(
        db=db,
        redis=redis,
        rider_id=rider_id,
        lat=payload.lat,
        lng=payload.lng,
        current_user=current_user,
    )


@router.get("/{rider_id}/offers", response_model=RiderOffersResponse)
async def get_rider_offers_endpoint(
    rider_id: UUID,
    current_user: AuthenticatedUser = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> RiderOffersResponse:
    return await list_pending_offers(db=db, rider_id=rider_id, current_user=current_user)


@router.post("/{rider_id}/offers/{offer_id}/accept", response_model=AcceptOfferResponse)
async def accept_offer_endpoint(
    rider_id: UUID,
    offer_id: UUID,
    current_user: AuthenticatedUser = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> AcceptOfferResponse:
    return await accept_offer(
        db=db,
        redis=redis,
        rider_id=rider_id,
        offer_id=offer_id,
        current_user=current_user,
    )


@router.post("/{rider_id}/offers/{offer_id}/reject")
async def reject_offer_endpoint(
    rider_id: UUID,
    offer_id: UUID,
    current_user: AuthenticatedUser = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict:
    return await reject_offer(
        db=db,
        redis=redis,
        rider_id=rider_id,
        offer_id=offer_id,
        current_user=current_user,
    )
