"""Only public generation identifiers and bounded chunk text leave the API."""
from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, ConfigDict

class ChunkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

class ChunkSummary(BaseModel):
    document_id: UUID
    result_version: UUID
    chunk_count: int
    generated_at: datetime
    reused: bool

class ChunkResponse(BaseModel):
    id: UUID
    ordinal: int
    page_number: int
    start_offset: int
    end_offset: int
    text: str

class ChunkPage(BaseModel):
    document_id: UUID
    result_version: UUID
    chunk_count: int
    offset: int
    limit: int
    next_offset: int | None
    chunks: list[ChunkResponse]
