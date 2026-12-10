"""Opt-in HTTPS transport. No redirects, environment proxies, or implicit routes."""
import asyncio
import json
import httpx
from app.embeddings.errors import EmbeddingError
from app.embeddings.validation import inputs, response

class DashScopeProvider:
    def __init__(self,settings,*,transport=None):
        settings.require_enabled()
        self.settings=settings
        self.identity=settings.identity
        self._transport=transport # Explicit test injection only; no production fallback.

    async def embed_batch(self,texts):
        cfg=self.settings
        cfg.require_enabled()
        inputs(texts,cfg)
        if not 1<=len(texts)<=cfg.batch_size:
            raise EmbeddingError("embedding_input_limit_exceeded",413)
        async with httpx.AsyncClient(verify=True,trust_env=False,follow_redirects=False,
            timeout=cfg.request_timeout_seconds,transport=self._transport,
            limits=httpx.Limits(max_connections=1,max_keepalive_connections=0)) as client:
            for attempt in range(cfg.max_retries+1):
                from app.admission.providers import require_attempt
                require_attempt("embedding")
                failure=None
                try:
                    async with client.stream("POST",cfg.endpoint,
                        headers={"Authorization":"Bearer "+cfg.api_key.get_secret_value(),"Accept-Encoding":"identity"},
                        json={"model":cfg.model,"input":texts,"dimensions":1024,"encoding_format":"float"}) as res:
                        if res.status_code!=200:
                            code=res.status_code
                            if code==429: failure=EmbeddingError("embedding_provider_rate_limited",429)
                            elif code in (408,500,502,503,504): failure=EmbeddingError("embedding_provider_unavailable",503)
                            elif code in (400,413,422): raise EmbeddingError("embedding_provider_input_rejected",422)
                            else: raise EmbeddingError("embedding_provider_unavailable",503)
                        else:
                            if res.headers.get("content-encoding","identity").lower()!="identity":
                                raise EmbeddingError("embedding_provider_invalid_response",502)
                            body=bytearray()
                            async for part in res.aiter_bytes(chunk_size=65536):
                                if len(body)+len(part)>cfg.max_response_bytes:
                                    raise EmbeddingError("embedding_provider_invalid_response",502)
                                body.extend(part)
                            try: payload=json.loads(body)
                            except (ValueError,UnicodeError,RecursionError):
                                raise EmbeddingError("embedding_provider_invalid_response",502) from None
                            from app.admission.providers import record_usage
                            record_usage(payload.get("usage"))
                            return response(payload,len(texts),cfg.model)
                except httpx.TimeoutException:
                    failure=EmbeddingError("embedding_provider_timeout",504)
                except httpx.TransportError:
                    failure=EmbeddingError("embedding_provider_unavailable",503)
                if attempt==cfg.max_retries: raise failure from None
                await asyncio.sleep(0.1) # One bounded wait; Retry-After is deliberately ignored.
