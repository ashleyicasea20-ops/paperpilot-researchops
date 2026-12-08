"""Mock-transport provider limits and shared-runtime cleanup ownership."""
import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Event
import httpx
import pytest
from app.chat.config import ChatSettings, ChatError, get_chat_settings
from app.chat.deepseek import DeepSeekProvider
from app.chat.provider import FakeChatProvider
from app.chat.runtime import run_chat, GenerationLease


def config(**kw):
    return ChatSettings(enabled=True,DEEPSEEK_API_KEY='synthetic-only',**kw)


def payload(content='{"status":"insufficient_evidence","answer":"none","citation_ids":[]}',finish='stop'):
    return {'choices':[{'finish_reason':finish,'message':{'role':'assistant','content':content}}]}


def test_official_request_and_json_mode():
    calls=[]
    async def handler(request):
        calls.append(request)
        body=json.loads(request.content)
        assert str(request.url)=='https://api.deepseek.com/chat/completions'
        assert body['thinking']=={'type':'disabled'}
        assert body['response_format']=={'type':'json_object'}
        assert body['model']=='deepseek-flash' and body['max_tokens']==2048
        assert body['stream'] is False and 'tools' not in body
        return httpx.Response(200,json=payload())
    provider=DeepSeekProvider(config(),transport=httpx.MockTransport(handler))
    assert 'insufficient_evidence' in asyncio.run(provider.complete([{'role':'user','content':'json'}]))
    assert len(calls)==1


@pytest.mark.parametrize('status,code',[(429,429),(500,503),(401,503),(302,503),(400,503)])
def test_fixed_status_zero_retries(status,code):
    calls=[]
    def handler(request):
        calls.append(1)
        return httpx.Response(status,text='secret provider body')
    provider=DeepSeekProvider(config(),transport=httpx.MockTransport(handler))
    with pytest.raises(ChatError) as caught:asyncio.run(provider.complete([]))
    assert caught.value.status==code and 'secret' not in str(caught.value)
    assert calls==[1]


@pytest.mark.parametrize('body',[
    {},{'choices':[]},payload(finish='length'),payload(content=None),
    {'choices':[{'finish_reason':'stop','message':{'content':'x','tool_calls':[{}]}}]},
    payload(content=7),
])
def test_invalid_envelope(body):
    provider=DeepSeekProvider(config(),transport=httpx.MockTransport(lambda _:httpx.Response(200,json=body)))
    with pytest.raises(ChatError,match='qa_provider_invalid_response'):
        asyncio.run(provider.complete([]))


@pytest.mark.parametrize('mode',['body','encoding','json','timeout','transport'])
def test_response_failure_limits(mode):
    def handler(request):
        if mode=='timeout':raise httpx.ReadTimeout('synthetic secret')
        if mode=='transport':raise httpx.ConnectError('synthetic secret')
        if mode=='encoding':return httpx.Response(200,headers={'content-encoding':'gzip'})
        return httpx.Response(200,content=b'x'*2000 if mode=='body' else b'{broken')
    provider=DeepSeekProvider(config(max_response_bytes=1024),transport=httpx.MockTransport(handler))
    with pytest.raises(ChatError) as caught:asyncio.run(provider.complete([]))
    assert caught.value.status==({'timeout':504,'transport':503}.get(mode,502))


def test_request_limit_before_transport():
    provider=DeepSeekProvider(config(max_request_bytes=1024),transport=httpx.MockTransport(lambda _:pytest.fail('oversized request sent')))
    with pytest.raises(ChatError,match='qa_request_limit'):
        asyncio.run(provider.complete([dict(role='user',content='中'*1024)]))


def test_disabled_and_configuration_no_dotenv(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path/'.env').write_text('PAPERPILOT_CHAT_ENABLED=true\nDEEPSEEK_API_KEY=synthetic-file-key\n')
    for name in ['PAPERPILOT_CHAT_ENABLED','DEEPSEEK_API_KEY']:
        monkeypatch.delenv(name,raising=False)
    cfg=ChatSettings()
    assert not cfg.enabled and not cfg.api_key.get_secret_value()
    with pytest.raises(ChatError,match='qa_configuration_unavailable'):DeepSeekProvider(cfg)
    assert 'synthetic-only' not in repr(config())


@pytest.mark.parametrize('blocking',['executor','finalizer'])
def test_timeout_retains_admission_until_real_cleanup(blocking):
    slots=BoundedSemaphore(1);assert slots.acquire(False)
    lease=GenerationLease(slots)
    started=Event();release=Event();finished=Event()
    cfg=config(total_deadline_seconds=1.0)
    def block():
        started.set()
        try:assert release.wait(8)
        finally:finished.set()
    class BlockingProvider:
        async def complete(self,messages):
            if blocking=='executor':await asyncio.get_running_loop().run_in_executor(None,block)
            else:
                started.set()
                try:await asyncio.sleep(30)
                finally:await asyncio.get_running_loop().run_in_executor(None,block)
            return 'unused'
    def run():
        try:return run_chat([],cfg,BlockingProvider(),lease)
        finally:lease.finish_foreground()
    pool=ThreadPoolExecutor(max_workers=1)
    future=pool.submit(run)
    try:
        assert started.wait(3)
        with pytest.raises(ChatError,match='qa_provider_timeout'):future.result(timeout=3)
        assert not slots.acquire(False) and not finished.is_set()
    finally:
        release.set();pool.shutdown(wait=True)
    assert finished.wait(2)
    deadline=time.monotonic()+3
    while time.monotonic()<deadline:
        if slots.acquire(False):break
        time.sleep(.005)
    else:pytest.fail('Chat admission leaked')
    slots.release()


def test_provider_failure_releases_lease():
    slots=BoundedSemaphore(1);assert slots.acquire(False)
    lease=GenerationLease(slots)
    class Failed:
        async def complete(self,messages):raise ChatError('qa_provider_rate_limited',429)
    try:
        with pytest.raises(ChatError,match='qa_provider_rate_limited'):run_chat([],config(),Failed(),lease)
    finally:lease.finish_foreground()
    assert slots.acquire(False)
    slots.release()


@pytest.mark.parametrize('message',[None,[],"invalid"])
def test_non_object_message_is_invalid_response(message):
    body={'choices':[{'finish_reason':'stop','message':message}]}
    provider=DeepSeekProvider(config(),transport=httpx.MockTransport(lambda _:httpx.Response(200,json=body)))
    with pytest.raises(ChatError) as caught:
        asyncio.run(provider.complete([]))
    assert (caught.value.code,caught.value.status)==('qa_provider_invalid_response',502)
