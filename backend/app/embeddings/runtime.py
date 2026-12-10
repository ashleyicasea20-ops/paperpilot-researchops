"""Bounded synchronous wait with slot ownership through real provider cleanup.

A timed-out caller never joins a loop's blocking executor shutdown. Its owned
worker drains that loop/executor while retaining the generation admission slot.
No application lifespan, routing model, database session or shared loop changes.
"""
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from app.embeddings.errors import EmbeddingError
from app.admission.config import AdmissionError
from app.embeddings.provider import generate_vectors

logger = logging.getLogger(__name__)

def _redacted_loop_error(loop, context):
    # Never render a background task/request exception or its context.
    logger.warning("Embedding provider background task failed")


class GenerationLease:
    """Release once, after BOTH foreground publication and provider drain finish."""
    def __init__(self, slots):
        self._slots = slots
        self._lock = Lock()
        self._foreground_done = False
        self._worker_done = True
        self._released = False

    def start_worker(self):
        with self._lock:
            self._worker_done = False

    def finish_worker(self):
        with self._lock:
            self._worker_done = True
            self._release_if_done()

    def finish_foreground(self):
        with self._lock:
            self._foreground_done = True
            self._release_if_done()

    def _release_if_done(self):
        if self._foreground_done and self._worker_done and not self._released:
            self._released = True
            self._slots.release()


class _SingleExecutor(ThreadPoolExecutor):
    """One default-executor operation per job, with no waiting submission queue."""
    def __init__(self):
        super().__init__(max_workers=1, thread_name_prefix="paperpilot-embedding-io")
        self._available = BoundedSemaphore(1)

    def submit(self, function, /, *args, **kwargs):
        if not self._available.acquire(blocking=False):
            raise EmbeddingError("embedding_provider_unavailable", 503)
        try:
            future = super().submit(function, *args, **kwargs)
        except BaseException:
            self._available.release()
            raise
        # Cancelling an asyncio wrapper does not release a RUNNING OS call.
        future.add_done_callback(lambda _: self._available.release())
        return future


class _ProviderJob:
    def __init__(self, texts, settings, provider, lease):
        self.texts, self.settings, self.provider, self.lease = texts, settings, provider, lease
        self.deadline = monotonic() + settings.total_deadline_seconds
        self.done = Event()
        self.abandoned = Event()
        self.lock = Lock()
        self.loop = self.task = None
        self.result = self.error = None
        self.cancellation_requested = False

    async def _invoke(self):
        remaining = self.deadline - monotonic()
        if remaining <= 0 or self.abandoned.is_set():
            raise EmbeddingError("embedding_provider_timeout", 504)
        # One idempotent timer/caller cancellation source. A second timeout
        # must never interrupt the first cancellation's HTTP/finalizer cleanup.
        handle = asyncio.get_running_loop().call_later(remaining, self._cancel)
        try:
            bounded = self.settings.model_copy(update={"total_deadline_seconds": remaining})
            return await generate_vectors(self.texts, bounded, self.provider, cancel_on_deadline=False)
        finally:
            handle.cancel()

    def _cancel(self):
        if self.task is not None and not self.task.done() and not self.cancellation_requested:
            self.cancellation_requested = True
            if not self.task.cancelling():
                self.task.cancel()

    def abandon(self):
        self.abandoned.set()
        with self.lock:
            loop = self.loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._cancel)
            except RuntimeError:
                pass # The owning worker already closed its loop.

    def run(self):
        loop = executor = None
        try:
            executor = _SingleExecutor()
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.set_exception_handler(_redacted_loop_error)
            loop.set_default_executor(executor)
            self.task = loop.create_task(self._invoke())
            with self.lock:
                self.loop = loop
            if self.abandoned.is_set():
                self._cancel()
            self.result = loop.run_until_complete(self.task)
        except (asyncio.CancelledError, TimeoutError):
            self.error = EmbeddingError("embedding_provider_timeout", 504)
        except AdmissionError as error:
            self.error = error
        except EmbeddingError as error:
            self.error = EmbeddingError(error.code, error.status)
        except BaseException:
            self.error = EmbeddingError("embedding_provider_unavailable", 503)
        finally:
            try:
                if loop is not None:
                    # Finish cancellation/finalizers before closing the loop.
                    # A non-cooperative finalizer retains this worker AND slot.
                    pending = asyncio.all_tasks(loop)
                    for task in pending:
                        if not task.cancelling():
                            task.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    loop.run_until_complete(loop.shutdown_asyncgens())
            except BaseException:
                logger.warning("Embedding provider cleanup failed")
                self.error = EmbeddingError("embedding_provider_unavailable", 503)
            finally:
                try:
                    if loop is not None:
                        loop.close()
                except BaseException:
                    logger.warning("Embedding provider loop close failed")
                    self.error = EmbeddingError("embedding_provider_unavailable", 503)
                finally:
                    asyncio.set_event_loop(None)
                    # No asyncio.run shutdown helper on the caller. Wait here
                    # for the actual underlying call; never pretend to kill it.
                    if executor is not None:
                        try:
                            executor.shutdown(wait=True, cancel_futures=True)
                        except BaseException:
                            # Unknown drain state: fail closed, retain the slot.
                            logger.warning("Embedding provider drain failed; admission retained")
                            return
                    self.texts = self.provider = self.task = self.loop = None
                    if self.abandoned.is_set():
                        self.result = None
                    self.lease.finish_worker()
                    self.done.set()


def run_provider(texts, settings, provider, lease):
    """Return/raise by the provider wait budget; drain work under the same slot.

This is a scheduler-dependent application wait, not an OS-level hard deadline.
Python cannot interrupt stuck kernel calls or an extension retaining the GIL.
"""
    job = _ProviderJob(texts, settings, provider, lease)
    return run_job(job, lease)


def run_job(job, lease):
    """Shared bounded wait/drain for embedding and chat provider jobs."""
    lease.start_worker()
    try:
        worker = Thread(target=job.run, name="paperpilot-embedding-provider", daemon=False)
        worker.start()
    except BaseException:
        lease.finish_worker()
        raise
    try:
        if not job.done.wait(max(0, job.deadline - monotonic())) or monotonic() >= job.deadline:
            raise EmbeddingError("embedding_provider_timeout", 504)
        if job.error is not None:
            raise job.error from None
        return job.result
    except BaseException:
        job.abandon()
        raise
