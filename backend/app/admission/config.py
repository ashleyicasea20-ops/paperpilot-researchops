"""Finite admission policy; production cannot disable server-side controls."""
import os
from functools import lru_cache
from typing import Literal
from pydantic import Field,model_validator
from pydantic_settings import BaseSettings,SettingsConfigDict

class Policy(BaseSettings):
    model_config=SettingsConfigDict(env_prefix='PAPERPILOT_ADMISSION_',extra='ignore')
    enabled: bool=True
    registration: Literal['closed','invite_only','open']='closed'
    real_models: bool=False
    user_embedding: int=Field(default=20,ge=1,le=10000)
    user_chat: int=Field(default=5,ge=1,le=1000)
    global_embedding: int=Field(default=200,ge=1,le=100000)
    global_chat: int=Field(default=30,ge=1,le=10000)
    lifetime_calls: int=Field(default=1000,ge=1,le=1000000)
    daily_input_bytes: int=Field(default=2000000,ge=1,le=100000000)
    request_input_bytes: int=Field(default=65536,ge=1,le=1000000)
    max_output_tokens: int=Field(default=512,ge=1,le=4096)
    concurrent_calls: int=Field(default=2,ge=1,le=8)
    rate_window_seconds: int=Field(default=60,ge=1,le=3600)
    rate_register: int=Field(default=3,ge=1,le=100)
    rate_login: int=Field(default=10,ge=1,le=100)
    rate_upload: int=Field(default=5,ge=1,le=100)
    rate_parse: int=Field(default=5,ge=1,le=100)
    rate_embedding: int=Field(default=5,ge=1,le=100)
    rate_search: int=Field(default=15,ge=1,le=100)
    rate_qa: int=Field(default=5,ge=1,le=100)
    rate_max_rows: int=Field(default=10000,ge=10,le=100000)
    trusted_proxies: str=''
    @model_validator(mode='after')
    def production(self):
        import ipaddress
        networks=[ipaddress.ip_network(x.strip()) for x in self.trusted_proxies.split(',') if x.strip()]
        if any(n.prefixlen==0 for n in networks):raise ValueError('Unbounded proxy trust')
        if os.getenv('PAPERPILOT_RUNTIME')=='production' and (not self.enabled or self.registration=='open' or not networks):raise ValueError('Unsafe production admission')
        return self
@lru_cache
def policy():return Policy()

class AdmissionError(Exception):
    def __init__(self,code,status=429,retry=60):self.code,self.status,self.retry=code,status,retry
