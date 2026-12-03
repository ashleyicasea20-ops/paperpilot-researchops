"""Eager public DTOs; never serialize a live ORM relationship."""
from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel


class DocumentSummary(BaseModel):
    id: UUID
    workspace_id: UUID
    uploader_id: UUID | None
    original_filename: str
    file_size: int
    sha256: str
    status: Literal["pending", "processing", "ready", "failed"]
    created_at: datetime
    updated_at: datetime


class DocumentDetail(DocumentSummary):
    page_count: int | None
    has_text: bool | None
    parser_version: str | None
    error_code: str | None
    text_outcome: Literal["unavailable", "extracted", "no_text"]
    ocr_recommended: bool


class DocumentList(BaseModel):
    items: list[DocumentSummary]
    total: int
    limit: int
    offset: int
    has_more: bool
