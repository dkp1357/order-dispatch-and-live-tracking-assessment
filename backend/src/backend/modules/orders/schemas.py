from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field

from backend.db.models import OrderStatus, PaymentStatus


class LocationPoint(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class OrderItem(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    quantity: int = Field(..., ge=1, le=100)
    unit_price: Decimal = Field(..., ge=0)


class CreateOrderRequest(BaseModel):
    restaurant_id: UUID
    items: list[OrderItem] = Field(default_factory=list)
    total: Decimal | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", max_length=8)
    dropoff: LocationPoint | None = None
    dropoff_lat: float | None = Field(default=None, ge=-90, le=90)
    dropoff_lng: float | None = Field(default=None, ge=-180, le=180)


class UpdateOrderStatusRequest(BaseModel):
    status: OrderStatus


class OrderResponse(BaseModel):
    id: UUID
    customer_id: UUID
    restaurant_id: UUID
    rider_id: UUID | None
    status: OrderStatus
    payment_status: PaymentStatus
    items: list[dict]
    total: float
    currency: str
    pickup: LocationPoint
    dropoff: LocationPoint
    surge_multiplier: float
    eta_seconds: int | None
    accepted_at: datetime | None = None
    ready_at: datetime | None = None
    picked_up_at: datetime | None = None
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
