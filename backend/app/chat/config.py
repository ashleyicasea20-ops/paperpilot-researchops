"""Independent opt-in chat settings. Only process environment; no dotenv."""
from functools import lru_cache
from typing import Literal
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.embeddings.errors import EmbeddingError


class ChatError(EmbeddingError):
    """Fixed provider error contract shared with the bounded job runtime."""


class ChatSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix='PAPERPILOT_CHAT_', env_file=None,
        extra='ignore', hide_input_in_errors=True, frozen=True)
    enabled: bool = False
    model: Literal['deepseek-flash', 'deepseek-v4-pro'] = 'deepseek-flash'
    api_key: SecretStr = Field(default=SecretStr(''), validation_alias='DEEPSEEK_API_KEY', repr=False)
    request_timeout_seconds: float = Field(default=30, gt=0, le=60, allow_inf_nan=False)
    total_deadline_seconds: float = Field(default=60, gt=0, le=120, allow_inf_nan=False)
    max_context_bytes: int = Field(default=32768, ge=128, le=32768)
    max_output_tokens: int = Field(default=2048, ge=1, le=2048)
    max_response_bytes: int = Field(default=65536, ge=1024, le=131072)
    max_request_bytes: int = Field(default=49152, ge=1024, le=65536)

    def require_enabled(self):
        key = self.api_key.get_secret_value()
        if not self.enabled or not key or len(key)>4096 or any(ord(c)<33 or ord(c)>126 for c in key):
            raise ChatError('qa_configuration_unavailable', 503)


@lru_cache
def get_chat_settings():
    try:
        return ChatSettings()
    except Exception:
        raise ChatError('qa_configuration_unavailable', 503) from None
