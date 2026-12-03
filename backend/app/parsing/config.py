"""Lazy resource limits; no application startup dependencies."""
from functools import lru_cache
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.core.config import BACKEND_DIR
from app.uploads.errors import StorageUnavailable


class ParseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAPERPILOT_PARSE_", env_file=BACKEND_DIR / ".env", extra="ignore", hide_input_in_errors=True)
    timeout_seconds: int = Field(default=15, ge=1, le=60)
    memory_bytes: int = Field(default=256 * 1024 * 1024, ge=64 * 1024 * 1024, le=512 * 1024 * 1024)
    max_pages: int = Field(default=2000, ge=1, le=10000)
    max_page_chars: int = Field(default=100000, ge=1, le=1000000)
    max_total_chars: int = Field(default=1000000, ge=1, le=5000000)
    max_output_bytes: int = Field(default=8 * 1024 * 1024, ge=1024, le=32 * 1024 * 1024)

    @model_validator(mode="after")
    def consistent(self):
        if self.max_page_chars > self.max_total_chars:
            raise ValueError("Invalid parsing limits")
        return self


@lru_cache
def get_parse_settings():
    try:
        return ParseSettings()
    except Exception:
        raise StorageUnavailable() from None
