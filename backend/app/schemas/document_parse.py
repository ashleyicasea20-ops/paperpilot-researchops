"""Separate response contracts from the pending-only upload response."""
from typing import Literal
from uuid import UUID
from pydantic import BaseModel


class DocumentParseResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    status: Literal["pending", "processing", "ready", "failed"]
    page_count: int | None
    has_text: bool | None
    parser_version: str | None
    error_code: str | None
    text_outcome: Literal["unavailable", "extracted", "no_text"]
    ocr_recommended: bool


class DocumentPageResponse(BaseModel):
    page_number: int
    text: str


class DocumentPagesResponse(DocumentParseResponse):
    pages: list[DocumentPageResponse]
    after_page: int
    limit: int
    next_page: int | None
