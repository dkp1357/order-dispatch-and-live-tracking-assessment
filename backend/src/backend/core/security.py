from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash

from backend.core.config import get_settings
from backend.core.errors import ForbiddenError, UnauthorizedError

password_hasher = PasswordHash.recommended()
bearer_scheme = HTTPBearer(auto_error=False)


class UserRole(StrEnum):
    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


@dataclass(slots=True)
class AuthenticatedUser:
    user_id: UUID
    role: UserRole
    actor_id: UUID


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return password_hasher.verify(plain_password, hashed_password)


def create_access_token(
    user_id: UUID,
    role: UserRole,
    actor_id: UUID | None = None,
    expires_minutes: int | None = None,
) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=expires_minutes or settings.jwt_expire_minutes)
    payload = {
        "sub": str(user_id),
        "role": role.value,
        "actor_id": str(actor_id or user_id),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> AuthenticatedUser:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
        user_id = UUID(payload["sub"])
        role = UserRole(payload["role"])
        actor_id = UUID(payload.get("actor_id", payload["sub"]))
        return AuthenticatedUser(user_id=user_id, role=role, actor_id=actor_id)
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise UnauthorizedError("INVALID_TOKEN", "Invalid or expired bearer token") from exc


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("MISSING_TOKEN", "Bearer token required")
    return decode_access_token(credentials.credentials)


def require_roles(*allowed_roles: UserRole) -> Callable[..., AuthenticatedUser]:
    async def dependency(
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> AuthenticatedUser:
        if user.role not in allowed_roles:
            raise ForbiddenError(
                "ROLE_FORBIDDEN",
                f"Role '{user.role.value}' is not allowed for this action",
                details={"allowed_roles": [r.value for r in allowed_roles]},
            )
        return user

    return dependency
