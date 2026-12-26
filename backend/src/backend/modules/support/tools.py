from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.security import AuthenticatedUser, UserRole
from backend.db.models import Order, OrderEvent, OrderStatus, PaymentStatus

TOOL_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "get_order_status",
            "description": (
                "Fetch the real current status, payment status, ETA, and assigned rider."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "UUID of the order to inspect.",
                    }
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_order_timeline",
            "description": "Fetch the chronological state transition events for an order.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "UUID of the order to inspect.",
                    }
                },
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "classify_delay_reason",
            "description": (
                "Deterministically classify the delay reason for ops from real timestamps."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {
                        "type": "string",
                        "description": "UUID of the order to classify.",
                    }
                },
                "required": ["order_id"],
            },
        },
    },
]


def _can_access_order(order: Order, user: AuthenticatedUser) -> bool:
    if user.role == UserRole.ADMIN:
        return True
    if user.role == UserRole.CUSTOMER and order.customer_id == user.user_id:
        return True
    if user.role == UserRole.RESTAURANT and order.restaurant_id == user.actor_id:
        return True
    if user.role == UserRole.RIDER and order.rider_id == user.actor_id:
        return True
    return False


def classify_delay_from_order(order: Order, now: datetime | None = None) -> dict:
    ts = now or datetime.now(UTC)

    def _age_seconds(dt: datetime | None) -> float:
        if dt is None:
            return 0.0
        aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        return max(0.0, (ts - aware).total_seconds())

    status = OrderStatus(order.status)
    if status == OrderStatus.CANCELLED:
        return {"delay_reason": "CANCELLED", "detail": "Order was cancelled."}
    if status == OrderStatus.DELIVERED:
        return {"delay_reason": "NONE", "detail": "Order has already been delivered."}
    if order.payment_status != PaymentStatus.PAID.value:
        return {
            "delay_reason": "PAYMENT_PENDING",
            "detail": f"Payment status is {order.payment_status}; restaurant cannot accept yet.",
        }
    if status == OrderStatus.PLACED:
        wait = int(_age_seconds(order.created_at))
        if wait > 180:
            return {
                "delay_reason": "RESTAURANT_ACCEPT_DELAY",
                "detail": f"Waiting {wait}s for restaurant acceptance.",
            }
        return {"delay_reason": "ON_TIME", "detail": "Order was just placed."}
    if status == OrderStatus.ACCEPTED:
        wait = int(_age_seconds(order.accepted_at or order.created_at))
        if wait > 900:
            return {
                "delay_reason": "RESTAURANT_PREP_DELAY",
                "detail": f"Food has been in preparation for {wait}s.",
            }
        return {"delay_reason": "ON_TIME", "detail": "Restaurant is preparing the order."}
    if status == OrderStatus.READY and order.rider_id is None:
        wait = int(_age_seconds(order.ready_at or order.updated_at))
        if wait > 60:
            return {
                "delay_reason": "DISPATCH_WAIT",
                "detail": f"Order has been ready for {wait}s awaiting a free rider.",
            }
        return {"delay_reason": "ON_TIME", "detail": "Order is ready and being dispatched."}
    if status == OrderStatus.READY and order.rider_id is not None:
        wait = int(_age_seconds(order.ready_at or order.updated_at))
        if wait > 300:
            return {
                "delay_reason": "RIDER_PICKUP_DELAY",
                "detail": f"Rider is assigned; waiting {wait}s for pickup.",
            }
        return {"delay_reason": "ON_TIME", "detail": "Rider is heading to the restaurant."}
    if status == OrderStatus.PICKED_UP:
        wait = int(_age_seconds(order.picked_up_at or order.updated_at))
        if order.eta_seconds is not None and wait > max(1200, order.eta_seconds + 300):
            return {
                "delay_reason": "IN_TRANSIT_DELAY",
                "detail": f"Order has been in transit for {wait}s past estimated ETA.",
            }
        return {"delay_reason": "ON_TIME", "detail": "Rider is on the way to dropoff."}

    return {"delay_reason": "ON_TIME", "detail": "No delay detected."}


async def execute_tool(
    name: str,
    arguments: dict,
    db: AsyncSession,
    user: AuthenticatedUser,
) -> dict:
    raw_id = arguments.get("order_id")
    if not raw_id:
        return {"error": "order_id is required"}

    try:
        order_id = UUID(str(raw_id))
    except ValueError:
        return {"error": "invalid order_id UUID"}

    order_res = await db.execute(select(Order).where(Order.id == order_id))
    order = order_res.scalar_one_or_none()
    if order is None:
        return {"error": "order_not_found"}
    if not _can_access_order(order, user):
        return {"error": "forbidden"}

    if name == "get_order_status":
        return {
            "order_id": str(order.id),
            "status": order.status,
            "payment_status": order.payment_status,
            "rider_id": str(order.rider_id) if order.rider_id else None,
            "eta_seconds": order.eta_seconds,
            "surge_multiplier": float(order.surge_multiplier),
            "total": float(order.total),
            "currency": order.currency,
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
            "ready_at": order.ready_at.isoformat() if order.ready_at else None,
            "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
            "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        }

    if name == "get_order_timeline":
        ev_res = await db.execute(
            select(OrderEvent)
            .where(OrderEvent.order_id == order_id)
            .order_by(OrderEvent.created_at.asc())
        )
        events = [
            {
                "from_status": ev.from_status,
                "to_status": ev.to_status,
                "actor_role": ev.actor_role,
                "created_at": ev.created_at.isoformat() if ev.created_at else None,
            }
            for ev in ev_res.scalars()
        ]
        return {"order_id": str(order.id), "events": events}

    if name == "classify_delay_reason":
        result = classify_delay_from_order(order)
        return {"order_id": str(order.id), **result}

    return {"error": f"unknown_tool: {name}"}
