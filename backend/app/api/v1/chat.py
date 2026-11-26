"""Chat and streaming endpoints (authenticated, rate limited, budgeted)."""
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.core.auth import Principal, require_role
from app.core.rate_limit import rate_limited
from app.dependencies import get_chat_svc
from app.schemas.chat import ChatRequest, ChatResponse
from app.services.chat_service import ChatService

router = APIRouter()


@router.post(
    "",
    response_model=ChatResponse,
    dependencies=[Depends(rate_limited("chat", "rate_limit_chat"))],
)
async def chat(
    body: ChatRequest,
    principal: Principal = Depends(require_role("viewer")),
    chat_service: ChatService = Depends(get_chat_svc),
):
    """Run the CRAG pipeline. Failures return sanitised errors (details are logged server-side)."""
    return await chat_service.chat(body.question, user_id=principal.user_id)


@router.post("/stream", dependencies=[Depends(rate_limited("chat", "rate_limit_chat"))])
async def chat_stream(
    body: ChatRequest,
    principal: Principal = Depends(require_role("viewer")),
    chat_service: ChatService = Depends(get_chat_svc),
):
    """Streaming chat via SSE.  Errors are delivered in-band as ``{"type": "error"}`` events."""
    return StreamingResponse(
        chat_service.chat_stream(body.question, user_id=principal.user_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
