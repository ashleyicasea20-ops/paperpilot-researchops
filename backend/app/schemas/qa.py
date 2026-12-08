"""Strict stateless question answering contract."""
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StrictStr, StrictInt, field_validator
from app.schemas.semantic_search import SearchRequest, SearchHit


class QARequest(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)
    question: StrictStr
    top_k: StrictInt = Field(default=5, ge=1, le=20)
    document_ids: list[UUID] | None = Field(default=None, max_length=32)

    @field_validator('question')
    @classmethod
    def valid_question(cls, value):
        return SearchRequest.valid_query(value)

    @field_validator('document_ids', mode='before')
    @classmethod
    def bounded_list(cls, value):
        return SearchRequest.bounded_list(value)

    @field_validator('document_ids')
    @classmethod
    def canonical_ids(cls, value):
        return SearchRequest.canonical_ids(value)


class Citation(SearchHit):
    citation_id: str


class QAResponse(BaseModel):
    status: Literal['answered', 'insufficient_evidence']
    answer: str
    citations: list[Citation]


class GeneratedAnswer(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, hide_input_in_errors=True)
    status: Literal['answered', 'insufficient_evidence']
    answer: str = Field(min_length=1, max_length=8192)
    citation_ids: list[str] = Field(max_length=20)
