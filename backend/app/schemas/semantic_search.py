"""Strict, bounded public search contract."""
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    query: StrictStr
    top_k: StrictInt = Field(default=5, ge=1, le=20)
    document_ids: list[UUID] | None = Field(default=None, max_length=32)

    @field_validator("query")
    @classmethod
    def valid_query(cls, value):
        try:
            valid = bool(value.strip()) and len(value.encode("utf-8")) <= 2048 and "\x00" not in value
        except UnicodeError:
            valid = False
        if not valid:
            raise ValueError("Invalid query")
        return value

    @field_validator("document_ids", mode="before")
    @classmethod
    def bounded_list(cls, value):
        if value is not None and (not isinstance(value, list) or len(value) > 32):
            raise ValueError("Invalid document selection")
        return value

    @field_validator("document_ids")
    @classmethod
    def canonical_ids(cls, value):
        return sorted(set(value)) if value is not None else None


class SearchHit(BaseModel):
    document_id: UUID
    chunk_id: UUID
    ordinal: int
    page_number: int
    text: str
    start_offset: int
    end_offset: int
    truncated: bool
    chunk_result_version: UUID
    embedding_result_version: UUID
    cosine_distance: float = Field(allow_inf_nan=False)


class SearchResponse(BaseModel):
    workspace_id: UUID
    top_k: int
    hits: list[SearchHit]
