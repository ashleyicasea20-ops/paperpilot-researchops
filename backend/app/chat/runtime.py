"""Reuse embedding's owned worker/loop/executor cleanup with chat admission."""
import asyncio
from time import monotonic
from threading import BoundedSemaphore
from app.embeddings.runtime import GenerationLease, _ProviderJob, run_job
from app.embeddings.errors import EmbeddingError
from app.chat.config import ChatError

CHAT_SLOTS = BoundedSemaphore(2)


class ChatJob(_ProviderJob):
    async def _invoke(self):
        remaining = self.deadline - monotonic()
        if remaining<=0 or self.abandoned.is_set():
            raise ChatError('qa_provider_timeout',504)
        handle = asyncio.get_running_loop().call_later(remaining,self._cancel)
        try:
            return await self.provider.complete(self.texts)
        finally:
            handle.cancel()


def run_chat(messages, cfg, provider, lease):
    try:
        return run_job(ChatJob(messages,cfg,provider,lease),lease)
    except EmbeddingError as error:
        # Generic runtime failures carry embedding prefixes; never publish those
        # for chat. Provider-specific fixed qa codes are preserved.
        code = error.code.replace('embedding_', 'qa_', 1)
        raise ChatError(code,error.status) from None
