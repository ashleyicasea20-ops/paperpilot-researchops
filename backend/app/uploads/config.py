"""Lazy upload-only settings: health, authentication and deletion need none."""
from functools import lru_cache
from pathlib import Path
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.core.config import BACKEND_DIR
from app.uploads.errors import StorageUnavailable

class UploadSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAPERPILOT_UPLOAD_", env_file=BACKEND_DIR / ".env", extra="ignore", hide_input_in_errors=True)
    storage_root: Path
    max_file_bytes: int = Field(default=20 * 1024 * 1024, ge=1, le=100 * 1024 * 1024)
    max_total_bytes: int = Field(default=1024 * 1024 * 1024, ge=1)
    max_objects: int = Field(default=4096, ge=1, le=100000)
    max_active_uploads: int = Field(default=4, ge=1, le=32)
    upload_timeout_seconds: int = Field(default=60, ge=1, le=300)
    pdf_timeout_seconds: int = Field(default=5, ge=1, le=30)
    pdf_max_pages: int = Field(default=2000, ge=1, le=10000)
    pdf_memory_bytes: int = Field(default=256 * 1024 * 1024, ge=64 * 1024 * 1024, le=512 * 1024 * 1024)

    @model_validator(mode="after")
    def valid_root_and_quota(self):
        if not self.storage_root.is_absolute() or self.max_total_bytes < self.max_file_bytes:
            raise ValueError("Invalid upload configuration")
        # Keep storage out of the checkout and public/static asset directories.
        root = self.storage_root.absolute()
        checkout = BACKEND_DIR.parent if BACKEND_DIR.name == "backend" else BACKEND_DIR
        if root == checkout or root.is_relative_to(checkout) or any(part.lower() in {"public", "static", "wwwroot"} for part in root.parts):
            raise ValueError("Invalid upload storage location")
        return self

    @property
    def max_request_bytes(self):
        return self.max_file_bytes + 64 * 1024

@lru_cache
def get_upload_settings():
    try:
        return UploadSettings()
    except Exception:
        pass
    raise StorageUnavailable() from None
