"""Public document fields deliberately exclude the internal object key."""
from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict

class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workspace_id: UUID
    uploader_id: UUID | None
    original_filename: str
    file_size: int
    sha256: str
    status: Literal["pending"]
    created_at: datetime
    updated_at: datetime
