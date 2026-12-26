from backend.core.errors import ConflictError, ForbiddenError, PaymentRequiredError
from backend.core.security import UserRole
from backend.db.models import OrderStatus, PaymentStatus

ALLOWED_TRANSITIONS: dict[OrderStatus, dict[OrderStatus, set[UserRole]]] = {
    OrderStatus.PLACED: {
        OrderStatus.ACCEPTED: {UserRole.RESTAURANT, UserRole.ADMIN},
        OrderStatus.CANCELLED: {UserRole.CUSTOMER, UserRole.RESTAURANT, UserRole.ADMIN},
    },
    OrderStatus.ACCEPTED: {
        OrderStatus.READY: {UserRole.RESTAURANT, UserRole.ADMIN},
        OrderStatus.CANCELLED: {UserRole.CUSTOMER, UserRole.RESTAURANT, UserRole.ADMIN},
    },
    OrderStatus.READY: {
        OrderStatus.PICKED_UP: {UserRole.RIDER, UserRole.ADMIN},
        OrderStatus.CANCELLED: {UserRole.RESTAURANT, UserRole.ADMIN},
    },
    OrderStatus.PICKED_UP: {
        OrderStatus.DELIVERED: {UserRole.RIDER, UserRole.ADMIN},
    },
    OrderStatus.DELIVERED: {},
    OrderStatus.CANCELLED: {},
}


def validate_transition(
    current_status: OrderStatus,
    target_status: OrderStatus,
    actor_role: UserRole,
    payment_status: PaymentStatus,
) -> None:
    allowed_targets = ALLOWED_TRANSITIONS.get(current_status, {})
    if target_status not in allowed_targets:
        raise ConflictError(
            "INVALID_STATE_TRANSITION",
            f"Cannot transition order from {current_status.value} to {target_status.value}",
            details={"from": current_status.value, "to": target_status.value},
        )

    allowed_roles = allowed_targets[target_status]
    if actor_role not in allowed_roles:
        raise ForbiddenError(
            "ROLE_FORBIDDEN",
            f"Role '{actor_role.value}' cannot transition order to {target_status.value}",
            details={"allowed_roles": sorted(r.value for r in allowed_roles)},
        )

    if target_status == OrderStatus.ACCEPTED and payment_status != PaymentStatus.PAID:
        raise PaymentRequiredError(
            "PAYMENT_REQUIRED",
            "Order cannot be accepted before payment succeeds",
            details={"payment_status": payment_status.value},
        )
