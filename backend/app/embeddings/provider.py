"""Provider protocol and one cancellable deadline across all batches/retries."""
import asyncio
from contextlib import nullcontext
from typing import Protocol
from app.embeddings.errors import EmbeddingError
from app.embeddings.validation import inputs, vector

class EmbeddingProvider(Protocol):
    identity: dict
    async def embed_batch(self,texts:list[str])->list[list[float]]: ...

async def generate_vectors(texts,settings,provider,*,cancel_on_deadline=True):
    inputs(texts,settings) # Validate the whole document before its first request.
    if provider.identity!=settings.identity:
        raise EmbeddingError("embedding_configuration_unavailable",503)
    deadline=asyncio.get_running_loop().time()+settings.total_deadline_seconds
    try:
        # Managed synchronous jobs own one cancellation source through cleanup.
        # Standalone coroutine callers retain the original timeout behavior.
        async with (asyncio.timeout_at(deadline) if cancel_on_deadline else nullcontext()):
            result=[]
            for offset in range(0,len(texts),settings.batch_size):
                batch=texts[offset:offset+settings.batch_size]
                vectors=await provider.embed_batch(batch)
                if not isinstance(vectors,list) or len(vectors)!=len(batch):
                    raise EmbeddingError("embedding_provider_invalid_response",502)
                result.extend(vector(v) for v in vectors)
                if asyncio.get_running_loop().time()>=deadline: raise TimeoutError()
            return result
    except TimeoutError:
        raise EmbeddingError("embedding_provider_timeout",504) from None
