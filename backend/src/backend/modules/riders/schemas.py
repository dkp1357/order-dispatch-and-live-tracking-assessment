from uuid import UUID

from pydantic import BaseModel, Field


class RiderLocationRequest(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class RiderLocationResponse(BaseModel):
    rider_id: UUID
    lat: float
    lng: float
    is_online: bool = True
    notified_orders: int = 0


class RiderOfferItem(BaseModel):
    offer_id: UUID
    order_id: UUID


class RiderOffersResponse(BaseModel):
    offers: list[RiderOfferItem]


class AcceptOfferResponse(BaseModel):
    offer_id: UUID
    order_id: UUID
    rider_id: UUID
    status: str
    is_batched: bool
    eta_seconds: int | None
