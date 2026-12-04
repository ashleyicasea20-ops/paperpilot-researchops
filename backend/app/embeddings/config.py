"""Lazy process-environment settings; no dotenv file or arbitrary endpoint."""
from functools import lru_cache
from typing import Literal
import hashlib
import json
import re
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.embeddings.errors import EmbeddingError

REGIONS = ("cn-beijing", "cn-hongkong", "ap-southeast-1")

class EmbeddingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAPERPILOT_EMBEDDING_", env_file=None,
        extra="ignore", hide_input_in_errors=True, frozen=True)
    enabled: bool = False
    provider: Literal["dashscope"] = "dashscope"
    model: Literal["text-embedding-v4"] = "text-embedding-v4"
    dimensions: Literal[1024] = 1024
    model_revision: str = "app-v1"
    region: Literal["cn-beijing", "cn-hongkong", "ap-southeast-1"] = "cn-beijing"
    provider_workspace_id: str = ""
    api_key: SecretStr = Field(default=SecretStr(""), validation_alias="DASHSCOPE_API_KEY", repr=False)
    batch_size: int = Field(default=10, ge=1, le=10, strict=True)
    max_chunks: int = Field(default=256, ge=1, le=512, strict=True)
    max_input_bytes: int = Field(default=8192, ge=1, le=8192, strict=True)
    max_total_input_bytes: int = Field(default=1048576, ge=1, le=2097152, strict=True)
    max_response_bytes: int = Field(default=1048576, ge=1024, le=2097152, strict=True)
    request_timeout_seconds: float = Field(default=15, gt=0, le=30, strict=True, allow_inf_nan=False)
    total_deadline_seconds: float = Field(default=120, gt=0, le=180, strict=True, allow_inf_nan=False)
    max_retries: int = Field(default=0, ge=0, le=1, strict=True)

    @field_validator("batch_size", "max_chunks", "max_input_bytes", "max_total_input_bytes", "max_response_bytes", "max_retries", "dimensions", mode="before")
    @classmethod
    def integers(cls, value):
        if isinstance(value,str) and re.fullmatch(r"[0-9]+",value): return int(value)
        if isinstance(value,bool): raise ValueError("Invalid integer")
        return value

    @field_validator("request_timeout_seconds", "total_deadline_seconds", mode="before")
    @classmethod
    def seconds(cls,value):
        return float(value) if isinstance(value,str) else value

    @model_validator(mode="after")
    def consistent(self):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",self.model_revision):
            raise ValueError("Invalid managed model revision")
        # Conservative single DNS label; prevents host/path/header injection.
        if self.provider_workspace_id and not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",self.provider_workspace_id):
            raise ValueError("Invalid provider workspace")
        if self.max_input_bytes > self.max_total_input_bytes:
            raise ValueError("Inconsistent input limits")
        return self

    def require_enabled(self):
        key=self.api_key.get_secret_value()
        if not self.enabled or not self.provider_workspace_id or not key or len(key)>4096 or any(ord(c)<33 or ord(c)>126 for c in key):
            raise EmbeddingError("embedding_configuration_unavailable",503)

    @property
    def endpoint(self):
        self.require_enabled()
        return f"https://{self.provider_workspace_id}.{self.region}.maas.aliyuncs.com/compatible-mode/v1/embeddings"

    @property
    def identity(self):
        return dict(provider=self.provider,model=self.model,model_revision=self.model_revision,
            dimensions=self.dimensions,region=self.region,deployment=self.provider_workspace_id,
            request_mode="openai-compatible-float-dense",preprocessing="exact-chunk-utf8-v1")

    @property
    def fingerprint(self):
        return hashlib.sha256(json.dumps(self.identity,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()

@lru_cache
def get_embedding_settings():
    try: return EmbeddingSettings()
    except Exception: raise EmbeddingError("embedding_configuration_unavailable",503) from None
