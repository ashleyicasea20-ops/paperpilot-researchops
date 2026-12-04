"""Safe summaries only: no vectors, source text, credentials, or internal run IDs."""
from datetime import datetime
from uuid import UUID
from pydantic import BaseModel,ConfigDict

class EmbeddingRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")

class EmbeddingSummary(BaseModel):
    document_id: UUID
    status: str
    chunk_result_version: UUID | None=None
    embedding_result_version: UUID | None=None
    provider: str | None=None
    model: str | None=None
    dimensions: int | None=None
    chunk_count: int | None=None
    embedding_count: int | None=None
    generated_at: datetime | None=None
    reused: bool | None=None
    generation_enabled: bool=False
    usable_for_configured_space: bool=False
