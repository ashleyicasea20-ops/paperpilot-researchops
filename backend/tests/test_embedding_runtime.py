"""P2: synchronous service deadlines, executor drain, admission and cleanup."""
import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import pytest
from sqlalchemy import event
from app.embeddings.errors import EmbeddingError
from app.services import document_embeddings as service
from tests.test_document_chunks import chunks
from tests.test_document_embeddings import embeddings

@pytest.mark.parametrize('existing',[False,True])
def test_service_executor_timeout_returns_before_blocker_finishes(embeddings,monkeypatch,existing):
    e=embeddings;did=e.create(('text',))
    if existing:assert e.call(did).status_code==200
    before=e.state(did)
    # Allow real worker startup, then prove return-before-drain via Events.
    # A 50ms budget can expire before the executor enters under suite load.
    cfg=e.cfg.model_copy(update={'total_deadline_seconds':3.0,'model_revision':'app-v2' if existing else 'app-v1'})
    monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg)
    release=Event();started=Event();finished=Event();active=[0];observed=[]
    engine=e.factory.kw['bind']
    def checkout(*_):active[0]+=1
    def checkin(*_):active[0]-=1
    event.listen(engine,'checkout',checkout);event.listen(engine,'checkin',checkin)
    def block():
        observed.append(active[0]);started.set()
        try:assert release.wait(10)
        finally:finished.set()
    class Blocking:
        identity=cfg.identity
        async def embed_batch(self,texts):
            await asyncio.get_running_loop().run_in_executor(None,block)
            return [[1.0]*1024 for _ in texts]
    monkeypatch.setattr(service,'get_provider',lambda _:Blocking())
    caller=ThreadPoolExecutor(max_workers=1)
    start=time.perf_counter();future=caller.submit(e.call,did)
    try:
        assert started.wait(5), 'Provider executor did not enter the controlled wait'
        response=future.result(timeout=5);elapsed=time.perf_counter()-start
        print('P2_SERVICE_TIMING='+json.dumps({'existing_result':existing,'deadline_seconds':cfg.total_deadline_seconds,'blocker_release':'after response assertions','sync_service_return_seconds':elapsed,'returned_while_executor_active':not finished.is_set(),'status':response.status_code}))
        assert started.is_set() and response.status_code==504,response.text
        assert response.json()=={'detail':'embedding_provider_timeout'}
        assert e.state(did)==before
        assert observed==[0] and active[0]==0
        assert future.done() and not release.is_set(),'Synchronous service waited for executor drain'
        assert not finished.is_set()
    finally:
        release.set();caller.shutdown(wait=True,cancel_futures=True);assert finished.wait(2)
        event.remove(engine,'checkout',checkout);event.remove(engine,'checkin',checkin)
        # Resource recovery must be true even when an assertion fails.
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            if service.GENERATION_SLOTS.acquire(False):
                if service.GENERATION_SLOTS.acquire(False):
                    service.GENERATION_SLOTS.release();service.GENERATION_SLOTS.release();break
                service.GENERATION_SLOTS.release()
            time.sleep(0.005)
        else:pytest.fail('Generation slots did not recover')
    assert e.state(did)==before


def wait_for_two_slots():
    deadline=time.monotonic()+2
    while time.monotonic()<deadline:
        if service.GENERATION_SLOTS.acquire(False):
            if service.GENERATION_SLOTS.acquire(False):
                service.GENERATION_SLOTS.release();service.GENERATION_SLOTS.release();return
            service.GENERATION_SLOTS.release()
        time.sleep(0.005)
    pytest.fail('Owned provider resources did not drain')


def test_repeated_timeouts_keep_two_real_jobs_and_reject_backlog(embeddings,monkeypatch):
    from threading import Lock, enumerate as threads
    e=embeddings;did=e.create(('text',));before=e.state(did)
    cfg=e.cfg.model_copy(update={'total_deadline_seconds':0.04})
    monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg)
    release=Event();lock=Lock();running=[0];maximum=[0];calls=[0]
    def block():
        with lock:running[0]+=1;maximum[0]=max(maximum[0],running[0])
        try:assert release.wait(3)
        finally:
            with lock:running[0]-=1
    class Blocking:
        identity=cfg.identity
        async def embed_batch(self,texts):
            calls[0]+=1
            await asyncio.to_thread(block)
            return [[1.0]*1024 for _ in texts]
    monkeypatch.setattr(service,'get_provider',lambda _:Blocking())
    try:
        assert e.call(did).status_code==504
        assert e.call(did).status_code==504
        started=time.perf_counter()
        for _ in range(12):assert e.call(did).json()=={'detail':'embedding_generation_busy'}
        elapsed=time.perf_counter()-started
        owned=[t.name for t in threads() if t.name.startswith('paperpilot-embedding-')]
        print('P2_CAPACITY='+json.dumps({'provider_calls':calls[0],'active_os_operations':running[0],'maximum_os_operations':maximum[0],'owned_threads':owned,'rejected_calls':12,'rejected_calls_seconds':elapsed}))
        assert calls[0]==running[0]==maximum[0]==2
        assert owned.count('paperpilot-embedding-provider')==2
        assert len(owned)==4
        assert e.state(did)==before
    finally:
        release.set();wait_for_two_slots()
    assert e.state(did)==before
    monkeypatch.setattr(service,'get_provider',lambda _:e.fake)
    monkeypatch.setattr(service,'get_embedding_settings',lambda:e.cfg)
    assert e.call(did).status_code==200


def test_slow_coroutine_cleanup_retains_slot_and_never_publishes(embeddings,monkeypatch):
    e=embeddings;did=e.create(('text',));before=e.state(did)
    cfg=e.cfg.model_copy(update={'total_deadline_seconds':0.3})
    monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg)
    cleaning=Event();allow_cleanup=Event();finished=Event()
    class SlowCleanup:
        identity=cfg.identity
        async def embed_batch(self,texts):
            try:await asyncio.sleep(1)
            finally:
                cleaning.set()
                while not allow_cleanup.is_set():await asyncio.sleep(0.005)
                finished.set()
            return [[1.0]*1024]
    monkeypatch.setattr(service,'get_provider',lambda _:SlowCleanup())
    try:
        start=time.perf_counter();response=e.call(did);elapsed=time.perf_counter()-start
        assert response.status_code==504 and elapsed<1.0
        assert cleaning.wait(1) and not finished.is_set()
        # Remain in cleanup past the former nested timeout's second cancellation.
        time.sleep(0.1)
        assert not finished.is_set()
        acquired=0
        try:
            if service.GENERATION_SLOTS.acquire(False): acquired+=1
            if service.GENERATION_SLOTS.acquire(False): acquired+=1
            assert acquired==1, 'Cleanup admission was released before finalizer completed'
        finally:
            for _ in range(acquired):service.GENERATION_SLOTS.release()
        assert e.state(did)==before
    finally:
        allow_cleanup.set();wait_for_two_slots()
    assert finished.is_set() and e.state(did)==before


def test_default_executor_has_no_submission_queue():
    from app.embeddings.runtime import _SingleExecutor
    release=Event();started=Event();executor=_SingleExecutor()
    def block():started.set();assert release.wait(2)
    try:
        future=executor.submit(block);assert started.wait(1)
        assert not future.cancel()
        for _ in range(5):
            with pytest.raises(EmbeddingError,match='embedding_provider_unavailable'):executor.submit(lambda:None)
        release.set();future.result(timeout=1)
        assert executor.submit(lambda:7).result(timeout=1)==7
    finally:release.set();executor.shutdown(wait=True,cancel_futures=True)


@pytest.mark.parametrize('order',[('foreground','worker'),('worker','foreground')])
def test_generation_lease_releases_once_after_both_owners(order):
    from threading import BoundedSemaphore
    from app.embeddings.runtime import GenerationLease
    slots=BoundedSemaphore(1);assert slots.acquire(False)
    lease=GenerationLease(slots);lease.start_worker()
    getattr(lease,'finish_'+order[0])();assert not slots.acquire(False)
    getattr(lease,'finish_'+order[1])();assert slots.acquire(False)
    lease.finish_foreground();lease.finish_worker();assert not slots.acquire(False)
    slots.release()


@pytest.mark.parametrize('phase',['construct','start'])
def test_worker_start_failure_restores_slot(embeddings,monkeypatch,phase):
    from app.embeddings import runtime
    e=embeddings;did=e.create(('text',))
    class Broken:
        def __init__(self,**kw):
            if phase=='construct':raise RuntimeError('synthetic worker construction failure')
        def start(self):raise RuntimeError('synthetic worker start failure')
    with monkeypatch.context() as patch:
        patch.setattr(runtime,'Thread',Broken)
        assert e.call(did).status_code==500
    wait_for_two_slots()
    assert e.call(did).status_code==200


def test_interrupted_caller_cancels_task_but_keeps_running_executor_slot(monkeypatch):
    from threading import BoundedSemaphore
    from app.embeddings.config import EmbeddingSettings
    from app.embeddings import runtime
    release=Event();started=Event();slots=BoundedSemaphore(1)
    cfg=EmbeddingSettings(_env_file=None,total_deadline_seconds=1)
    class Blocking:
        identity=cfg.identity
        async def embed_batch(self,texts):
            def block():started.set();assert release.wait(2)
            await asyncio.to_thread(block)
            return [[1.0]*1024]
    jobs=[];original=runtime._ProviderJob
    class Interrupted(original):
        def __init__(self,*a,**kw):
            super().__init__(*a,**kw);jobs.append(self)
            self.original_wait=self.done.wait
            def interrupt(_):
                assert started.wait(1)
                raise KeyboardInterrupt('synthetic caller cancellation')
            self.done.wait=interrupt
    monkeypatch.setattr(runtime,'_ProviderJob',Interrupted)
    assert slots.acquire(False);lease=runtime.GenerationLease(slots)
    try:
        with pytest.raises(KeyboardInterrupt):
            try:runtime.run_provider(['synthetic'],cfg,Blocking(),lease)
            finally:lease.finish_foreground()
        assert not slots.acquire(False)
    finally:
        release.set();assert jobs[0].original_wait(2)
    assert slots.acquire(False);slots.release()


def test_owned_worker_cleans_spawned_tasks_and_async_generators():
    from threading import BoundedSemaphore
    from app.embeddings import runtime
    from app.embeddings.config import EmbeddingSettings
    cfg=EmbeddingSettings(_env_file=None,total_deadline_seconds=1)
    slots=BoundedSemaphore(1);assert slots.acquire(False);lease=runtime.GenerationLease(slots)
    task_closed=Event();generator_closed=Event()
    class Spawned:
        identity=cfg.identity
        async def embed_batch(self,texts):
            async def child():
                try:await asyncio.sleep(10)
                finally:task_closed.set()
            async def stream():
                try:yield 1;yield 2
                finally:generator_closed.set()
            self.stream=stream();await anext(self.stream)
            asyncio.create_task(child());await asyncio.sleep(0)
            return [[1.0]*1024]
    try:assert len(runtime.run_provider(['synthetic'],cfg,Spawned(),lease))==1
    finally:lease.finish_foreground()
    assert task_closed.is_set() and generator_closed.is_set()
    assert slots.acquire(False);slots.release()


@pytest.mark.parametrize('kind',['success','timeout','retry'])
def test_owned_http_client_stream_and_transport_cleanup(kind,monkeypatch):
    import httpx
    from threading import BoundedSemaphore
    from app.embeddings.config import EmbeddingSettings
    from app.embeddings.dashscope import DashScopeProvider
    from app.embeddings import runtime
    cfg=EmbeddingSettings(enabled=True,provider_workspace_id='synthetic',DASHSCOPE_API_KEY='synthetic-only',_env_file=None,total_deadline_seconds=0.08 if kind=='timeout' else 1,max_retries=1)
    closed=[];calls=[]
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            if kind=='timeout':await asyncio.sleep(1)
            yield json.dumps({'object':'list','model':cfg.model,'data':[{'object':'embedding','index':0,'embedding':[1.0]*1024}]}).encode()
        async def aclose(self):closed.append('stream')
    def handle(req):
        calls.append(1)
        if kind=='retry' and len(calls)==1:return httpx.Response(503)
        return httpx.Response(200,stream=Stream())
    class Transport(httpx.MockTransport):
        async def aclose(self):closed.append('transport');await super().aclose()
    slots=BoundedSemaphore(1);assert slots.acquire(False);lease=runtime.GenerationLease(slots)
    try:
        if kind=='timeout':
            with pytest.raises(EmbeddingError,match='embedding_provider_timeout'):runtime.run_provider(['synthetic'],cfg,DashScopeProvider(cfg,transport=Transport(handle)),lease)
        else:assert len(runtime.run_provider(['synthetic'],cfg,DashScopeProvider(cfg,transport=Transport(handle)),lease))==1
    finally:lease.finish_foreground()
    limit=time.monotonic()+2
    while not slots.acquire(False):
        assert time.monotonic()<limit
        time.sleep(0.005)
    slots.release()
    assert closed.count('stream')==closed.count('transport')==1
    assert len(calls)==(2 if kind=='retry' else 1)


def test_owned_loop_redacts_unhandled_task_exceptions(caplog):
    from threading import BoundedSemaphore
    from app.embeddings import runtime
    from app.embeddings.config import EmbeddingSettings
    cfg=EmbeddingSettings(_env_file=None,total_deadline_seconds=1)
    slots=BoundedSemaphore(1);assert slots.acquire(False);lease=runtime.GenerationLease(slots)
    class BackgroundFailure:
        identity=cfg.identity
        async def embed_batch(self,texts):
            async def fail():raise RuntimeError('synthetic private header and paper text')
            task=asyncio.create_task(fail());await asyncio.sleep(0)
            del task
            await asyncio.sleep(0)
            return [[1.0]*1024]
    try:assert runtime.run_provider(['synthetic'],cfg,BackgroundFailure(),lease)
    finally:lease.finish_foreground()
    assert 'Embedding provider background task failed' in caplog.text
    assert 'synthetic private' not in caplog.text
    assert slots.acquire(False);slots.release()


def test_unknown_executor_drain_fails_closed_without_leaking_details(monkeypatch,caplog):
    from threading import BoundedSemaphore
    from app.embeddings import runtime
    from app.embeddings.config import EmbeddingSettings
    cfg=EmbeddingSettings(_env_file=None,total_deadline_seconds=0.08)
    original=runtime._SingleExecutor.shutdown
    def fail_on_wait(self,wait=True,**kw):
        if wait:raise RuntimeError('synthetic private executor details')
        return original(self,wait=wait,**kw)
    monkeypatch.setattr(runtime._SingleExecutor,'shutdown',fail_on_wait)
    slots=BoundedSemaphore(1);assert slots.acquire(False);lease=runtime.GenerationLease(slots)
    class Normal:
        identity=cfg.identity
        async def embed_batch(self,texts):return [[1.0]*1024]
    try:
        with pytest.raises(EmbeddingError,match='embedding_provider_timeout'):
            runtime.run_provider(['synthetic'],cfg,Normal(),lease)
    finally:lease.finish_foreground()
    assert not slots.acquire(False)
    assert 'admission retained' in caplog.text and 'synthetic private' not in caplog.text
