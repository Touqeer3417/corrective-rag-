"""Chat and RAG-related Pydantic schemas."""
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator


class Citation(BaseModel):
    """Citation with source metadata."""
    citation_id: str
    document_id: str
    document_name: str
    page_number: Optional[int] = None
    #: Every page the cited passage touches when it spans a page break (e.g. [2, 3]).
    pages: Optional[List[int]] = None
    chunk_id: str
    text: str
    score: float


class ChatRequest(BaseModel):
    """Chat request from user."""
    question: str = Field(..., min_length=1, max_length=2000)
    session_id: Optional[str] = None

    @field_validator("question")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("question must not be blank")
        return v


class ChatResponse(BaseModel):
    """Synchronous chat response."""
    answer: str
    citations: List[Citation]
    confidence: float
    retry_count: int
    transformed_query: Optional[str] = None
    generation_metadata: Dict[str, Any] = Field(default_factory=dict)


class StreamingChunk(BaseModel):
    """A single chunk in a streaming response."""
    type: str  # "status", "token", "citation", "metadata", "error", "done"
    content: Optional[str] = None
    data: Optional[Dict[str, Any]] = None
    code: Optional[str] = None  # machine readable error code (type == "error")
    request_id: Optional[str] = None


class ChatMessage(BaseModel):
    """A single chat message for history."""
    role: str  # "user", "assistant"
    content: str
    citations: Optional[List[Citation]] = None
    timestamp: str
