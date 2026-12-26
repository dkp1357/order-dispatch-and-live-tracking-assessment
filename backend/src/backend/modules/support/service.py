import json
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import get_settings
from backend.core.errors import AppError
from backend.core.security import AuthenticatedUser
from backend.modules.support.schemas import SupportAskResponse, ToolCallRecord
from backend.modules.support.tools import TOOL_DEFINITIONS, execute_tool

SYSTEM_PROMPT = (
    "You are Tomato's concise order support assistant. "
    "ALWAYS call the provided tools to read real order status, timeline, and delay classification. "
    "NEVER invent, guess, or assume an order status, ETA, or delay reason not returned by a tool. "
    "If a tool returns an error (such as order_not_found or forbidden), state that clearly. "
    "Keep answers brief and factual."
)


async def _call_groq(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
) -> dict:
    resp = await client.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": messages,
            "tools": TOOL_DEFINITIONS,
            "tool_choice": "auto",
            "temperature": 0.0,
            "max_tokens": 350,
        },
    )
    if resp.status_code == 429:
        raise AppError(
            code="LLM_RATE_LIMITED",
            message="Groq API rate limit reached; please retry shortly",
            status_code=429,
        )
    if resp.status_code >= 400:
        raise AppError(
            code="LLM_UPSTREAM_ERROR",
            message=f"Groq API returned HTTP {resp.status_code}",
            status_code=502,
        )
    return resp.json()


async def ask_support(
    question: str,
    order_id: UUID | None,
    db: AsyncSession,
    user: AuthenticatedUser,
    http_client: httpx.AsyncClient | None = None,
) -> SupportAskResponse:
    settings = get_settings()
    if not settings.groq_api_key:
        raise AppError(
            code="SUPPORT_NOT_CONFIGURED",
            message="GROQ_API_KEY is not configured",
            status_code=503,
        )

    user_content = question
    if order_id is not None:
        user_content = f"Order ID: {order_id}\nQuestion: {question}"

    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]

    recorded_calls: list[ToolCallRecord] = []
    verified_status: str | None = None
    delay_reason: str | None = None

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        # Cap tool-calling rounds to stay well within Groq's RPM/TPM limits
        for _ in range(3):
            data = await _call_groq(
                client=client,
                base_url=settings.groq_base_url,
                api_key=settings.groq_api_key,
                model=settings.groq_model,
                messages=messages,
            )
            choice_msg = data["choices"][0]["message"]
            tool_calls = choice_msg.get("tool_calls") or []

            if not tool_calls:
                answer = (choice_msg.get("content") or "").strip()
                return SupportAskResponse(
                    answer=answer,
                    order_id=order_id,
                    verified_status=verified_status,
                    delay_reason=delay_reason,
                    tool_calls=recorded_calls,
                    model=settings.groq_model,
                )

            messages.append(choice_msg)
            for tc in tool_calls:
                fn_name = tc["function"]["name"]
                raw_args = tc["function"].get("arguments") or "{}"
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except ValueError:
                    parsed_args = {}

                result = await execute_tool(fn_name, parsed_args, db, user)
                recorded_calls.append(ToolCallRecord(name=fn_name, arguments=parsed_args))

                if fn_name == "get_order_status" and "status" in result:
                    verified_status = str(result["status"])
                if fn_name == "classify_delay_reason" and "delay_reason" in result:
                    delay_reason = str(result["delay_reason"])

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": fn_name,
                        "content": json.dumps(result),
                    }
                )

        # Fallback if model kept requesting tools after max rounds
        return SupportAskResponse(
            answer="Unable to complete support lookup within tool-call limit.",
            order_id=order_id,
            verified_status=verified_status,
            delay_reason=delay_reason,
            tool_calls=recorded_calls,
            model=settings.groq_model,
        )
    finally:
        if owns_client:
            await client.aclose()
