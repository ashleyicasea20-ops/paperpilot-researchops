"""Lazy server-owned chunk settings with absolute resource ceilings."""
from functools import lru_cache
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.core.config import BACKEND_DIR
from app.chunking.errors import ChunkError


class ChunkSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAPERPILOT_CHUNK_", env_file=BACKEND_DIR / ".env", extra="ignore", hide_input_in_errors=True, frozen=True)
    chunk_size: int = Field(default=1000, ge=1, le=20000, strict=True)
    chunk_overlap: int = Field(default=150, ge=0, strict=True)
    max_pages: int = Field(default=2000, ge=1, le=10000, strict=True)
    max_page_chars: int = Field(default=100000, ge=1, le=1000000, strict=True)
    max_total_chars: int = Field(default=1000000, ge=1, le=5000000, strict=True)
    max_chunks: int = Field(default=10000, ge=1, le=50000, strict=True)
    max_chunk_chars: int = Field(default=2000000, ge=1, le=10000000, strict=True)
    max_response_bytes: int = Field(default=524288, ge=1024, le=1048576, strict=True)

    @field_validator("*", mode="before")
    @classmethod
    def environment_integers(cls, value):
        # BaseSettings environment values are strings; retain strict rejection
        # of bools/floats in programmatic configuration.
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                pass
        return value

    @model_validator(mode="after")
    def consistent(self):
        if self.chunk_overlap >= self.chunk_size or self.max_page_chars > self.max_total_chars:
            raise ValueError("Invalid chunk settings")
        return self


@lru_cache
def get_chunk_settings():
    try:
        return ChunkSettings()
    except Exception:
        raise ChunkError("chunk_configuration_unavailable", 503) from None
