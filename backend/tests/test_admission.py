"""Admission behavior without live suppliers."""
import asyncio,json
from datetime import timedelta
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine,select,func
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app.db.base import Base
from app.models import User
from app.admission.config import policy,Policy,AdmissionError
from app.admission import service as a
from app.admission.models import Invite,AccountGrant,Control,Counter,ModelCall,RateWindow
from app.admission.providers import charged,GuardedEmbedding,GuardedChat,require_attempt
from app.admission.middleware import source_ip,classify
@pytest.fixture
def db(monkeypatch,recovery_runtime):
    monkeypatch.setenv('PAPERPILOT_RUNTIME','acceptance');monkeypatch.setenv('PAPERPILOT_ADMISSION_REGISTRATION','invite_only');monkeypatch.setenv('PAPERPILOT_ADMISSION_ENABLED','true');policy.cache_clear()
    for key,value in {'USER_EMBEDDING':'20','USER_CHAT':'5','GLOBAL_EMBEDDING':'200','GLOBAL_CHAT':'30','LIFETIME_CALLS':'1000'}.items():monkeypatch.setenv('PAPERPILOT_ADMISSION_'+key,value)
    policy.cache_clear()
    engine=create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False},hide_parameters=True);Base.metadata.create_all(engine);factory=sessionmaker(engine,expire_on_commit=False);monkeypatch.setattr(a,'get_session_factory',lambda:factory)
    with factory.begin() as s:
        for key in ('all','embedding','chat','rate'):s.add(Control(scope=key,enabled=True))
        user=User(email='synthetic@example.com',password_hash='synthetic-hash');s.add(user);s.flush();uid=user.id
    yield factory,uid
    engine.dispose();policy.cache_clear()
def reserve(uid,kind='embedding'):return a.reserve(uid,None,'test',kind,'fake','fake-model',3,1,0)
def test_invite_atomic_rollback(db):
    factory,uid=db
    with factory.begin() as s:identifier,code=a.create_invite(s)
    with pytest.raises(RuntimeError):
        with factory.begin() as s:a.redeem(s,SimpleNamespace(get_secret_value=lambda:code));raise RuntimeError()
    with factory() as s:assert s.get(Invite,identifier).uses==0 and s.get(Invite,identifier).digest!=code
    with factory.begin() as s:a.redeem(s,SimpleNamespace(get_secret_value=lambda:code))
    with factory.begin() as s:
        with pytest.raises(AdmissionError):a.redeem(s,SimpleNamespace(get_secret_value=lambda:code))
@pytest.mark.parametrize('state',['expired','revoked','invalid','exhausted','closed'])
def test_invitation_rejections(db,monkeypatch,state):
    factory,uid=db
    with factory.begin() as s:
        identifier,code=a.create_invite(s);r=s.get(Invite,identifier)
        if state=='expired':r.expires_at=a.now()-timedelta(seconds=1)
        if state=='revoked':r.revoked=True
        if state=='exhausted':r.uses=r.max_uses
    if state=='closed':monkeypatch.setenv('PAPERPILOT_ADMISSION_REGISTRATION','closed');policy.cache_clear()
    with factory.begin() as s:
        with pytest.raises(AdmissionError):a.redeem(s,SimpleNamespace(get_secret_value=lambda:code if state!='invalid' else 'invalid'))
@pytest.mark.parametrize('condition',['expired','revoked'])
def test_demo_grant_server_side(db,condition):
    factory,uid=db
    with factory.begin() as s:s.add(AccountGrant(user_id=uid,expires_at=a.now()+timedelta(days=1) if condition=='revoked' else a.now()-timedelta(days=1),revoked=condition=='revoked',embedding_limit=1,chat_limit=1))
    with pytest.raises(AdmissionError):reserve(uid)
    from app.services.authentication import require_active_identity
    from app.core.token import InvalidAccessToken
    with factory() as s:
        with pytest.raises(InvalidAccessToken):require_active_identity(s,uid)
@pytest.mark.parametrize('key',['USER_EMBEDDING','GLOBAL_EMBEDDING','LIFETIME_CALLS'])
def test_budget_last_call_never_sends_extra(db,monkeypatch,key):
    factory,uid=db;monkeypatch.setenv('PAPERPILOT_ADMISSION_'+key,'1');policy.cache_clear();sent=[]
    async def send():sent.append(1);return 'ok'
    assert asyncio.run(charged(uid,None,'search_query','embedding','fake','fake',3,1,0,send))=='ok'
    with pytest.raises(AdmissionError):asyncio.run(charged(uid,None,'search_query','embedding','fake','fake',3,1,0,send))
    assert len(sent)==1
    with factory() as s:assert s.scalar(select(func.count()).select_from(ModelCall))==1 and s.get(Counter,('global','lifetime')).embedding==1
@pytest.mark.parametrize('failure',['timeout','cancel','network','settlement'])
def test_uncertain_cost_not_refunded(db,monkeypatch,failure):
    factory,uid=db
    async def send():
        if failure=='timeout':raise TimeoutError()
        if failure=='cancel':raise asyncio.CancelledError()
        if failure=='network':raise OSError('private details')
        return 'ok'
    if failure=='settlement':monkeypatch.setattr(a,'settle',lambda *args,**kw:(_ for _ in ()).throw(RuntimeError()))
    with pytest.raises(BaseException):asyncio.run(charged(uid,None,'rag_chat','chat','fake','fake',3,1,5,send))
    with factory() as s:
        row=s.scalar(select(ModelCall));assert row.status in ('reconcile','possibly_sent') and row.usage is None
        assert s.get(Counter,('global','lifetime')).chat==1

def test_database_failure_no_send(db,monkeypatch):
    _,uid=db;sent=[];monkeypatch.setattr(a,'get_session_factory',lambda:(_ for _ in ()).throw(OSError()))
    async def send():sent.append(1)
    with pytest.raises(AdmissionError):asyncio.run(charged(uid,None,'rag_chat','chat','fake','fake',3,1,5,send))
    assert not sent

def test_circuit_and_restart_reservation(db):
    factory,uid=db;identifier=reserve(uid);a.mark_sent(identifier)
    with factory.begin() as s:a.set_models(s,'all',False)
    with pytest.raises(AdmissionError):reserve(uid)
    with factory() as s:assert s.get(ModelCall,identifier).status=='possibly_sent'
    with factory.begin() as s:a.set_models(s,'all',True)
    with factory() as s:assert s.get(Counter,('global','lifetime')).embedding==1
@pytest.mark.parametrize('kind',['embedding','chat'])
def test_transport_cannot_bypass_guard(db,kind):
    with pytest.raises(AdmissionError):require_attempt(kind)

def test_all_fake_paths_and_batches(db):
    factory,uid=db
    class Fake:
        identity={'test':True}
        async def embed_batch(self,texts):return [[1.] for t in texts]
        async def complete(self,messages):return 'answer'
    cfg=SimpleNamespace(model='fake',max_output_tokens=5);provider=GuardedEmbedding(uid,None,'document_embedding',Fake(),cfg)
    for text in ['chunk1','chunk2']:asyncio.run(provider.embed_batch([text]))
    for op in ['search_query','rag_query']:asyncio.run(GuardedEmbedding(uid,None,op,Fake(),cfg).embed_batch(['query']))
    asyncio.run(GuardedChat(uid,None,Fake(),cfg).complete([{'role':'user','content':'question'}]))
    with factory() as s:
        rows=list(s.scalars(select(ModelCall)));assert len(rows)==5 and [r.kind for r in rows].count('embedding')==4
        assert {r.operation for r in rows}=={'document_embedding','search_query','rag_query','rag_chat'} and all(r.status=='succeeded' for r in rows)
def test_rate_boundaries_reset(db):
    factory,uid=db;t=a.now();key='a'*64;a.rate_limit(key,2,t);a.rate_limit(key,2,t)
    with pytest.raises(AdmissionError) as error:a.rate_limit(key,2,t)
    assert error.value.status==429 and 1<=error.value.retry<=60;a.rate_limit(key,2,t+timedelta(seconds=61))
def test_rate_records_bounded_and_pruned(db,monkeypatch):
    factory,uid=db;monkeypatch.setenv('PAPERPILOT_ADMISSION_RATE_MAX_ROWS','10');policy.cache_clear()
    for i in range(10):a.rate_limit(f'{i:064x}',1)
    with pytest.raises(AdmissionError):a.rate_limit('f'*64,1)
    a.rate_limit('f'*64,1,a.now()+timedelta(minutes=4))
    with factory() as s:assert s.scalar(select(func.count()).select_from(RateWindow))==1
@pytest.mark.parametrize('peer,forwarded,expected',[('192.0.2.4','203.0.113.9','192.0.2.4'),('::ffff:192.0.2.4','203.0.113.9','192.0.2.4'),('10.0.0.10','203.0.113.9','203.0.113.9')])
def test_proxy_source_trust(peer,forwarded,expected):
    p=SimpleNamespace(trusted_proxies='10.0.0.10/32');scope={'client':(peer,8),'headers':[(b'x-forwarded-for',b'1.1.1.1'),(b'x-paperpilot-client-ip',forwarded.encode())]};assert source_ip(scope,{},p)==expected
@pytest.mark.parametrize('path,kind',[('/api/v1/auth/register','register'),('/api/v1/auth/login','login'),('/api/v1/workspaces/a/documents','upload'),('/api/v1/workspaces/a/documents/b/parse','parse'),('/api/v1/workspaces/a/documents/b/chunks','parse'),('/api/v1/workspaces/a/documents/b/embeddings','embedding'),('/api/v1/workspaces/a/search','search'),('/api/v1/workspaces/a/qa','qa')])
def test_rate_route_coverage(path,kind):assert classify('POST',path)==kind
@pytest.mark.parametrize('change',[{'enabled':False},{'registration':'open'},{'trusted_proxies':'0.0.0.0/0'},{'lifetime_calls':0},{'user_chat':0},{'rate_login':0}])
def test_production_fail_closed(monkeypatch,change):
    monkeypatch.setenv('PAPERPILOT_RUNTIME','production')
    with pytest.raises(ValueError):Policy(_env_file=None,**dict({'trusted_proxies':'10.0.0.10/32'},**change))
def test_quota_no_global_detail(db):
    _,uid=db;reserve(uid);view=a.quota(uid);assert view['embedding']['used']==1 and set(view)=={'embedding','chat','models_enabled','resets_at'}
def test_audit_survives_user_delete(db):
    factory,uid=db;identifier=reserve(uid);a.mark_sent(identifier);a.settle(identifier,success=True)
    with factory.begin() as s:s.delete(s.get(User,uid))
    with factory() as s:assert s.get(ModelCall,identifier) and s.get(Counter,('global','lifetime')).embedding==1


def test_registration_failure_does_not_consume_invite(db,monkeypatch):
    factory,uid=db
    from app.services.registration import register_user,EmailAlreadyRegistered
    from app.schemas.auth import RegisterRequest
    with factory.begin() as s:identifier,code=a.create_invite(s)
    monkeypatch.setattr('app.services.registration.hash_password',lambda value:'synthetic-hash')
    with factory() as s:
        with pytest.raises(EmailAlreadyRegistered):register_user(s,RegisterRequest(email='synthetic@example.com',password='Synthetic long passphrase 123',invite_code=code))
    with factory() as s:assert s.get(Invite,identifier).uses==0

def test_confirmed_unsent_can_release_but_possible_send_cannot(db):
    factory,uid=db;first=reserve(uid);a.release_unsent(first)
    with factory() as s:assert s.get(ModelCall,first).status=='released_unsent' and s.get(Counter,('global','lifetime')).embedding==0
    second=reserve(uid);a.mark_sent(second);a.release_unsent(second)
    with factory() as s:assert s.get(ModelCall,second).status=='possibly_sent' and s.get(Counter,('global','lifetime')).embedding==1

def test_http_429_and_retry_after(db,monkeypatch):
    import httpx
    from app.admission.middleware import AdmissionMiddleware
    from pydantic import SecretStr
    monkeypatch.setenv('PAPERPILOT_ADMISSION_RATE_LOGIN','1');policy.cache_clear()
    monkeypatch.setattr('app.core.config.get_auth_settings',lambda:SimpleNamespace(jwt_secret_key=SecretStr('synthetic-ip-hmac-key')))
    seen=[]
    async def app(scope,receive,send):
        seen.append(1);await send({'type':'http.response.start','status':204,'headers':[]});await send({'type':'http.response.body','body':b''})
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=AdmissionMiddleware(app)),base_url='http://local') as client:
            assert (await client.post('/api/v1/auth/login')).status_code==204
            response=await client.post('/api/v1/auth/login',headers={'X-Forwarded-For':'8.8.8.8','X-Real-IP':'9.9.9.9'})
            assert response.status_code==429 and int(response.headers['Retry-After'])>0
    asyncio.run(check());assert len(seen)==1


@pytest.mark.parametrize('usage,expected',[({'prompt_tokens':3,'completion_tokens':2,'total_tokens':5},True),({'total_tokens':-1},False),({'prompt_tokens':True,'total_tokens':1},False),({'prompt_tokens':3,'total_tokens':99},False),(None,False)])
def test_usage_is_whitelisted_not_a_refund(db,usage,expected):
    from app.admission.providers import record_usage
    factory,uid=db
    async def send():record_usage(usage);return 'ok'
    asyncio.run(charged(uid,None,'rag_chat','chat','fake','fake',3,1,10,send))
    with factory() as s:
        row=s.scalar(select(ModelCall));assert bool(row.usage)==expected
        assert row.output_tokens==10 and s.get(Counter,('global','lifetime')).chat==1


def test_qa_chat_denial_precedes_any_provider_send(db,monkeypatch):
    factory,uid=db;monkeypatch.setenv('PAPERPILOT_ADMISSION_USER_CHAT','1');policy.cache_clear()
    first=reserve(uid,'chat');a.mark_sent(first);a.settle(first,success=True)
    with pytest.raises(AdmissionError):a.reserve_pair(uid,None,3,100,SimpleNamespace(model='fake'),SimpleNamespace(model='fake',max_output_tokens=5))
    with factory() as s:
        life=s.get(Counter,('global','lifetime'));assert life.embedding==0 and life.chat==1
        assert s.scalar(select(ModelCall.status).where(ModelCall.kind=='embedding'))=='released_unsent'


def test_known_provider_failure_remains_charged(db):
    from app.embeddings.errors import EmbeddingError
    factory,uid=db
    async def send():raise EmbeddingError('embedding_provider_invalid_response',502)
    with pytest.raises(EmbeddingError):asyncio.run(charged(uid,None,'search_query','embedding','fake','fake',3,1,0,send))
    with factory() as s:assert s.scalar(select(ModelCall.status))=='failed_may_bill' and s.get(Counter,('global','lifetime')).embedding==1
