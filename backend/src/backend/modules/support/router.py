from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.security import AuthenticatedUser, get_current_user
from backend.db.session import get_db
from backend.modules.support.schemas import SupportAskRequest, SupportAskResponse
from backend.modules.support.service import ask_support

router = APIRouter(prefix="/api/support", tags=["support"])


@router.post("/ask", response_model=SupportAskResponse)
async def support_ask_endpoint(
    payload: SupportAskRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SupportAskResponse:
    return await ask_support(
        question=payload.question,
        order_id=payload.order_id,
        db=db,
        user=current_user,
    )
