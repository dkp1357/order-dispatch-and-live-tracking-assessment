from uuid import UUID

from pydantic import BaseModel, Field


class SupportAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    order_id: UUID | None = None


class ToolCallRecord(BaseModel):
    name: str
    arguments: dict


class SupportAskResponse(BaseModel):
    answer: str
    order_id: UUID | None = None
    verified_status: str | None = None
    delay_reason: str | None = None
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    model: str
