"""Mock HTTP only: contract, bounded transport, precision and secret handling."""
import asyncio
import json
import math
import pytest
import httpx
from pydantic import ValidationError
from app.embeddings.config import EmbeddingSettings
from app.embeddings.dashscope import DashScopeProvider
from app.embeddings.errors import EmbeddingError
from app.embeddings.provider import generate_vectors
from app.embeddings.validation import vector


def settings(**values):
    return EmbeddingSettings(enabled=True,provider_workspace_id="test-workspace",DASHSCOPE_API_KEY="synthetic-test-only",_env_file=None,**values)

def payload(count=1):
    return dict(object="list",model="text-embedding-v4",data=[dict(object="embedding",index=i,embedding=[i+0.5]*1024) for i in reversed(range(count))])

def run(cfg,handler,texts=None):
    provider=DashScopeProvider(cfg,transport=httpx.MockTransport(handler))
    return asyncio.run(generate_vectors(["synthetic"] if texts is None else texts,cfg,provider))

@pytest.mark.parametrize("count",[1,2,10,11,21])
def test_request_contract_batching_and_index_order(count):
    calls=[]
    def handle(req):
        body=json.loads(req.content);calls.append(body)
        assert req.url=="https://test-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/embeddings"
        assert req.method=="POST" and req.headers["authorization"]=="Bearer synthetic-test-only"
        assert body["model"]=="text-embedding-v4" and body["dimensions"]==1024 and body["encoding_format"]=="float"
        return httpx.Response(200,json=payload(len(body["input"])))
    values=run(settings(),handle,[str(n) for n in range(count)])
    assert len(values)==count and len(calls)==math.ceil(count/10)
    assert [text for call in calls for text in call['input']]==[str(n) for n in range(count)]
    assert values[0][0]==0.5 and len(values[0])==1024

@pytest.mark.parametrize("fault",["duplicate","missing","out_of_range","bool_index","no_index","model","object","data","row","nested","short","bool","string","null","nan","inf","overflow","zero","underflow"])
def test_invalid_provider_outputs_rejected_without_retry(fault):
    body=payload(2);calls=[]
    if fault=="duplicate":body['data'][1]['index']=1
    elif fault=="missing":body['data'].pop()
    elif fault=="out_of_range":body['data'][0]['index']=2
    elif fault=="bool_index":body['data'][0]['index']=True
    elif fault=="no_index":del body['data'][0]['index']
    elif fault=="model":body['model']='another-1024-model'
    elif fault=="object":body['object']='invalid'
    elif fault=="data":body['data']={}
    elif fault=="row":body['data'][0]=None
    else:
        bad={'nested':[[1.0]]*1024,'short':[1.0]*1023,'bool':[True]*1024,'string':['1']*1024,
             'null':[None]*1024,'nan':[float('nan')]*1024,'inf':[float('inf')]*1024,'overflow':[1e100]*1024,
             'zero':[0.0]*1024,'underflow':[1e-100]*1024}[fault]
        body['data'][0]['embedding']=bad
    def handle(req):calls.append(1);return httpx.Response(200,json=body) if fault not in ('nan','inf') else httpx.Response(200,content=json.dumps(body).encode())
    with pytest.raises(EmbeddingError,match="embedding_provider_invalid_response"):
        run(settings(max_retries=1),handle,["first","second"])
    assert len(calls)==1

def test_float32_precision_and_no_normalization():
    values=vector([0.1]*1024)
    assert values[0]!=0.1 and values[0]>0 and sum(v*v for v in values)>1

@pytest.mark.parametrize("values",[dict(batch_size=11),dict(dimensions=512),dict(dimensions=True),dict(max_chunks=513),dict(max_retries=2),dict(max_input_bytes=8193),dict(region="us-east-1"),dict(provider_workspace_id="x/evil"),dict(provider_workspace_id="x.example.com"),dict(provider_workspace_id="x@evil"),dict(provider_workspace_id="-x"),dict(provider_workspace_id="x\nheader"),dict(model="other"),dict(provider="fake"),dict(model_revision="")])
def test_invalid_server_config(values):
    base=dict(enabled=False,provider_workspace_id="safe")
    base.update(values)
    with pytest.raises(ValidationError):EmbeddingSettings(_env_file=None,**base)

@pytest.mark.parametrize("cfg",[EmbeddingSettings(_env_file=None),EmbeddingSettings(enabled=True,_env_file=None),EmbeddingSettings(enabled=True,provider_workspace_id="test",_env_file=None)])
def test_disabled_or_missing_config_makes_no_request(cfg):
    with pytest.raises(EmbeddingError,match="embedding_configuration_unavailable"):DashScopeProvider(cfg)

@pytest.mark.parametrize("texts",[["a"*8193],["a","b"*8193],["中"*2731],[""],[" "]])
def test_whole_input_precheck_before_first_request(texts):
    calls=[]
    def handle(req):calls.append(1);raise AssertionError('network forbidden')
    with pytest.raises(EmbeddingError):run(settings(),handle,texts)
    assert calls==[]

def test_total_document_and_batch_limits():
    with pytest.raises(EmbeddingError):run(settings(max_chunks=1),lambda r:None,["a","b"])
    with pytest.raises(EmbeddingError):run(settings(max_input_bytes=10,max_total_input_bytes=10),lambda r:None,["aaaaaa","bbbbbb"])
    provider=DashScopeProvider(settings(batch_size=1),transport=httpx.MockTransport(lambda r:None))
    with pytest.raises(EmbeddingError):asyncio.run(provider.embed_batch(["a","b"]))

@pytest.mark.parametrize("status,retryable,code",[(429,True,'embedding_provider_rate_limited'),(503,True,'embedding_provider_unavailable'),(500,True,'embedding_provider_unavailable'),(401,False,'embedding_provider_unavailable'),(403,False,'embedding_provider_unavailable'),(400,False,'embedding_provider_input_rejected'),(413,False,'embedding_provider_input_rejected'),(302,False,'embedding_provider_unavailable')])
def test_status_classification_retry_and_no_raw_body(status,retryable,code):
    calls=[]
    def handle(req):calls.append(1);return httpx.Response(status,headers={'Location':'https://attacker.invalid'},content=b'private credential and paper body')
    with pytest.raises(EmbeddingError) as found:run(settings(max_retries=1),handle)
    assert found.value.code==code and str(found.value)==code
    assert len(calls)==(2 if retryable else 1)

@pytest.mark.parametrize("error",[httpx.ReadTimeout,httpx.ConnectError])
def test_transport_failures_and_one_retry(error):
    calls=[]
    def handle(req):
        calls.append(1)
        if len(calls)==1:raise error('private upstream details',request=req)
        return httpx.Response(200,json=payload())
    assert len(run(settings(max_retries=1),handle))==1 and len(calls)==2

@pytest.mark.parametrize("kind",["timeout","read","batches","retry"])
def test_total_deadline_includes_waiting_reading_batches_and_retry(kind):
    cfg=settings(total_deadline_seconds=0.03,max_retries=1,batch_size=1)
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for part in [b'{',b'"x"',b':',b'1}']:
                await asyncio.sleep(0.02);yield part
    async def handle(req):
        if kind=='read':return httpx.Response(200,stream=SlowStream())
        if kind=='retry':return httpx.Response(503)
        await asyncio.sleep(0.02 if kind=='batches' else 0.1)
        return httpx.Response(200,json=payload())
    with pytest.raises(EmbeddingError,match="embedding_provider_timeout"):
        run(cfg,handle,["a","b"] if kind=='batches' else ["a"])

def test_response_size_and_encoding_rejected():
    for response in [httpx.Response(200,content=b' '*2048),httpx.Response(200,headers={'Content-Encoding':'gzip'},content=__import__('gzip').compress(b'not used'))]:
        with pytest.raises(EmbeddingError):run(settings(max_response_bytes=1024),lambda req:response)

def test_transport_security_flags(monkeypatch):
    real=httpx.AsyncClient;seen=[]
    def client(**kw):seen.append(kw);return real(**kw)
    monkeypatch.setattr(httpx,'AsyncClient',client)
    run(settings(),lambda req:httpx.Response(200,json=payload()))
    assert seen[0]['verify'] is True and seen[0]['trust_env'] is False and seen[0]['follow_redirects'] is False

def test_config_identity_excludes_key_timeouts_retries_but_separates_semantics():
    cfg=settings()
    assert cfg.fingerprint==cfg.model_copy(update={'api_key':None,'max_retries':1,'request_timeout_seconds':1,'enabled':False}).fingerprint
    for field,value in [('model_revision','app-v2'),('region','cn-hongkong'),('provider_workspace_id','other')]:
        assert cfg.fingerprint!=cfg.model_copy(update={field:value}).fingerprint


def test_cpu_validation_cannot_return_after_deadline():
    import time
    cfg=settings(total_deadline_seconds=0.01)
    class Slow:
        identity=cfg.identity
        async def embed_batch(self,texts):
            time.sleep(0.03)
            return [[0.5]*1024]
    with pytest.raises(EmbeddingError,match='embedding_provider_timeout'):
        asyncio.run(generate_vectors(['a'],cfg,Slow()))


def test_invalid_embedding_environment_does_not_break_health(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setenv('PAPERPILOT_EMBEDDING_PROVIDER','unsupported')
    monkeypatch.setenv('PAPERPILOT_EMBEDDING_DIMENSIONS','512')
    with TestClient(app) as client:assert client.get('/api/v1/health').status_code==200


def test_environment_parsing_uses_process_values_only(monkeypatch):
    monkeypatch.setenv('PAPERPILOT_EMBEDDING_BATCH_SIZE','3')
    monkeypatch.setenv('PAPERPILOT_EMBEDDING_DIMENSIONS','1024')
    monkeypatch.setenv('PAPERPILOT_EMBEDDING_REQUEST_TIMEOUT_SECONDS','2.5')
    cfg=EmbeddingSettings(_env_file=None)
    assert cfg.batch_size==3 and cfg.dimensions==1024 and cfg.request_timeout_seconds==2.5


def test_cancellation_closes_stream_and_transport():
    closed=[]
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(1);yield b'{}'
        async def aclose(self):closed.append('stream')
    with pytest.raises(EmbeddingError,match='embedding_provider_timeout'):
        run(settings(total_deadline_seconds=0.01),lambda req:httpx.Response(200,stream=Stream()))
    assert closed==['stream']


@pytest.fixture(autouse=True)
def isolated_transport_development_policy(monkeypatch):
    # These pre-existing tests exercise mocked HTTP/SQLite, not admission.
    # Production and acceptance admission are tested in test_admission(_pg).
    from app.admission.config import policy
    monkeypatch.setenv('PAPERPILOT_RUNTIME','development')
    monkeypatch.setenv('PAPERPILOT_ADMISSION_ENABLED','false')
    policy.cache_clear()
    yield
    policy.cache_clear()
