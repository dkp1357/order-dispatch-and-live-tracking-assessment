from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, UnauthorizedError
from backend.core.security import (
    AuthenticatedUser,
    UserRole,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from backend.db.models import Restaurant, Rider, User
from backend.db.session import get_db
from backend.modules.auth.schemas import AuthResponse, LoginRequest, MeResponse, RegisterRequest

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, db: AsyncSession = Depends(get_db)) -> AuthResponse:
    existing = await db.execute(select(User).where(User.email == payload.email.lower()))
    if existing.scalar_one_or_none() is not None:
        raise ConflictError("EMAIL_EXISTS", "A user with this email already exists")

    user = User(
        email=payload.email.lower(),
        password_hash=hash_password(payload.password),
        role=payload.role.value,
        name=payload.name,
    )
    db.add(user)
    await db.flush()

    actor_id = user.id
    if payload.role == UserRole.RESTAURANT:
        restaurant = Restaurant(
            user_id=user.id,
            name=payload.name,
            lat=payload.lat if payload.lat is not None else 12.9716,
            lng=payload.lng if payload.lng is not None else 77.5946,
        )
        db.add(restaurant)
        await db.flush()
        actor_id = restaurant.id
    elif payload.role == UserRole.RIDER:
        rider = Rider(
            user_id=user.id,
            capacity=payload.capacity,
            is_online=False,
            active_order_count=0,
        )
        db.add(rider)
        await db.flush()
        actor_id = rider.id

    await db.commit()
    token = create_access_token(user_id=user.id, role=payload.role, actor_id=actor_id)
    return AuthResponse(
        user_id=user.id,
        actor_id=actor_id,
        role=payload.role,
        name=user.name,
        access_token=token,
    )


@router.post("/login", response_model=AuthResponse)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)) -> AuthResponse:
    result = await db.execute(select(User).where(User.email == payload.email.lower()))
    user = result.scalar_one_or_none()
    if user is None or not user.password_hash:
        raise UnauthorizedError("INVALID_CREDENTIALS", "Invalid email or password")
    if not verify_password(payload.password, user.password_hash):
        raise UnauthorizedError("INVALID_CREDENTIALS", "Invalid email or password")

    role = UserRole(user.role)
    actor_id = user.id
    if role == UserRole.RESTAURANT:
        rest = await db.execute(select(Restaurant.id).where(Restaurant.user_id == user.id))
        actor_id = rest.scalar_one_or_none() or user.id
    elif role == UserRole.RIDER:
        rider = await db.execute(select(Rider.id).where(Rider.user_id == user.id))
        actor_id = rider.scalar_one_or_none() or user.id

    token = create_access_token(user_id=user.id, role=role, actor_id=actor_id)
    return AuthResponse(
        user_id=user.id,
        actor_id=actor_id,
        role=role,
        name=user.name,
        access_token=token,
    )


@router.get("/me", response_model=MeResponse)
async def me(current_user: AuthenticatedUser = Depends(get_current_user)) -> MeResponse:
    return MeResponse(
        user_id=current_user.user_id,
        actor_id=current_user.actor_id,
        role=current_user.role,
    )
