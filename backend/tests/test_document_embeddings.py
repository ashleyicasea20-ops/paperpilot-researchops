"""Authenticated ASGI + enforced SQLite FKs; controlled interleavings, no HTTP."""
import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4
import pytest
from sqlalchemy import delete,event,func,insert,select,update
from sqlalchemy.orm import Session
from app.embeddings.config import EmbeddingSettings
from app.embeddings.errors import EmbeddingError
from app.models import Document,DocumentPage,DocumentChunk,DocumentChunkGeneration,DocumentChunkEmbedding as E,DocumentEmbeddingGeneration as G,User,Workspace,WorkspaceMember
from app.services import document_embeddings as service
from tests.test_document_chunks import chunks

class FakeProvider:
    """Test-only injection; never selected through production settings."""
    def __init__(self,cfg):self.identity=cfg.identity;self.calls=[];self.hook=None;self.fail_at=None
    async def embed_batch(self,texts):
        self.calls.append(list(texts))
        if self.hook:
            hook,self.hook=self.hook,None
            hook()
        if self.fail_at==len(self.calls):raise EmbeddingError('embedding_provider_unavailable',503)
        return [[1.0]+([(b-127)/128 for b in hashlib.sha256(t.encode()).digest()]*32)[:1023] for t in texts]

@pytest.fixture
def embeddings(chunks,monkeypatch,auth_client):
    cfg=EmbeddingSettings(enabled=True,provider_workspace_id='test-workspace',DASHSCOPE_API_KEY='synthetic-only',_env_file=None)
    fake=FakeProvider(cfg)
    monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg)
    monkeypatch.setattr(service,'get_provider',lambda config:fake)
    def create(texts=('Synthetic page for offline testing',),**kw):
        did=chunks.create(texts,**kw)
        if kw.get('status','ready')=='ready':assert chunks.call(did).status_code==200
        return did
    def call(did,method='post',user='A',workspace='A',**kw):
        path=f'/api/v1/workspaces/{chunks.tenants.spaces.get(workspace,workspace)}/documents/{did}/embeddings'
        kw.setdefault('headers',{} if user is None else {'Authorization':'Bearer '+chunks.tenants.tokens[user]})
        return getattr(auth_client,method)(path,**kw)
    def state(did):
        with chunks.factory() as session:
            g=session.get(G,did)
            rows=session.scalars(select(E).where(E.document_id==did)).all()
            return (None if g is None else (g.embedding_result_version,g.config_fingerprint,g.embedding_count),
                [(r.chunk_id,r.embedding_result_version,r.embedding) for r in rows])
    return SimpleNamespace(chunks=chunks,create=create,call=call,state=state,cfg=cfg,fake=fake,factory=chunks.factory)

@pytest.mark.parametrize('user',['A','C','D'])
def test_generate_batches_reuse_and_safe_summary(embeddings,user):
    e=embeddings;did=e.create();response=e.call(did,user=user)
    assert response.status_code==200,response.text
    result=response.json();assert result['status']=='current' and not result['reused'] and result['dimensions']==1024
    assert len(e.fake.calls)>1
    before=e.state(did);calls=len(e.fake.calls)
    assert len(before[1])==result['chunk_count']==result['embedding_count']
    second=e.call(did,user=user).json()
    assert second['reused'] and second['embedding_result_version']==result['embedding_result_version']
    assert len(e.fake.calls)==calls and e.state(did)==before
    read=e.call(did,'get').json()
    assert read['usable_for_configured_space'] and len(e.fake.calls)==calls
    assert not any(key in read for key in ('embedding','vectors','parse_run_id','api_key','provider_workspace_id','input_fingerprint'))

@pytest.mark.parametrize('user',['A','C','D','E'])
def test_role_reads_and_viewer_write_denied(embeddings,user):
    e=embeddings;did=e.create();e.call(did)
    assert e.call(did,'get',user=user).status_code==200
    if user=='E':assert e.call(did,user=user).status_code==403

@pytest.mark.parametrize('method',['post','get'])
@pytest.mark.parametrize('user,expected',[(None,401),('F',404),('B',404)])
def test_auth_nonmembers_isolation(embeddings,method,user,expected):
    e=embeddings;assert e.call(e.create(),method,user=user).status_code==expected

@pytest.mark.parametrize('method',['post','get'])
def test_wrong_workspace_missing_document_and_disabled_user(embeddings,method):
    e=embeddings;did=e.create()
    assert e.call(did,method,workspace='B').status_code==404
    assert e.call(uuid4(),method).status_code==404
    with e.factory.begin() as session:session.execute(update(User).where(User.id==e.chunks.tenants.users['A']).values(is_active=False))
    assert e.call(did,method).status_code==401

@pytest.mark.parametrize('body',[{'provider':'fake'},{'model':'other'},{'api_key':'synthetic'},{'dimensions':1},{'url':'https://attacker.invalid'},[],1])
def test_client_overrides_forbidden(embeddings,body):
    e=embeddings;assert e.call(e.create(),json=body).status_code==422
    assert e.fake.calls==[]

@pytest.mark.parametrize('status',['pending','processing','failed'])
def test_unparsed_sources(embeddings,status):
    e=embeddings;did=e.create(status=status)
    assert e.call(did).json()=={'detail':'embedding_chunk_source_'+status}
    assert e.call(did,'get').json()['status']=='document_'+status
    assert e.fake.calls==[]

def test_missing_and_expired_chunks(embeddings):
    e=embeddings;did=e.chunks.create()
    assert e.call(did).json()=={'detail':'embedding_chunk_not_generated'}
    assert e.call(did,'get').json()['status']=='chunk_missing'
    e.chunks.call(did);e.chunks.source(did)
    assert e.call(did).json()=={'detail':'embedding_source_expired'}
    assert e.call(did,'get').json()['status']=='chunk_stale'

def test_zero_generation_does_not_construct_or_call_provider(embeddings,monkeypatch):
    e=embeddings;did=e.create(('', ' \t\n'))
    monkeypatch.setattr(service,'get_provider',lambda cfg:pytest.fail('zero chunks must not construct provider'))
    first=e.call(did).json();assert first['status']=='empty' and first['embedding_count']==0
    assert e.state(did)[0] is not None and not e.state(did)[1]
    assert e.call(did).json()['reused'] and e.call(did,'get').json()['usable_for_configured_space']


def test_configuration_change_rebuild_and_disabled_safe_reads(embeddings,monkeypatch):
    e=embeddings;did=e.create();first=e.call(did).json()
    new=e.cfg.model_copy(update={'model_revision':'app-v2'})
    monkeypatch.setattr(service,'get_embedding_settings',lambda:new);e.fake.identity=new.identity
    assert e.call(did,'get').json()['status']=='stale'
    second=e.call(did).json();assert second['embedding_result_version']!=first['embedding_result_version']
    disabled=new.model_copy(update={'enabled':False})
    monkeypatch.setattr(service,'get_embedding_settings',lambda:disabled)
    count=len(e.fake.calls);read=e.call(did,'get').json()
    assert read['status']=='current' and not read['generation_enabled'] and read['usable_for_configured_space']
    assert e.call(did).status_code==503 and len(e.fake.calls)==count
    def unavailable():raise EmbeddingError('embedding_configuration_unavailable',503)
    monkeypatch.setattr(service,'get_embedding_settings',unavailable)
    assert e.call(did,'get').json()['status']=='configuration_unavailable'

@pytest.mark.parametrize('kind',['missing_embedding','page','partial_chunk','chunk_generation','document','workspace'])
def test_cascades_and_partial_results_never_current(embeddings,kind):
    e=embeddings;did=e.create();e.call(did)
    with e.factory.begin() as session:
        if kind=='missing_embedding':session.delete(session.scalars(select(E).where(E.document_id==did)).first())
        elif kind=='partial_chunk':session.delete(session.scalars(select(DocumentChunk).where(DocumentChunk.document_id==did)).first())
        elif kind=='page':session.execute(delete(DocumentPage).where(DocumentPage.document_id==did))
        elif kind=='chunk_generation':session.execute(delete(DocumentChunkGeneration).where(DocumentChunkGeneration.document_id==did))
        elif kind=='document':session.execute(delete(Document).where(Document.id==did))
        else:session.execute(delete(Workspace).where(Workspace.id==e.chunks.tenants.spaces['A']))
    response=e.call(did,'get')
    if kind in ('document','workspace'):assert response.status_code==404 and e.state(did)==(None,[])
    else:
        assert response.json()['status']!='current' and not response.json()['usable_for_configured_space']
        if kind=='missing_embedding':assert e.call(did).status_code==200


def test_chunk_rebuild_invalidates_generation_including_empty(embeddings,monkeypatch):
    from app.chunking.config import ChunkSettings
    from app.services import document_chunks
    e=embeddings
    for texts in [('text',),('',)]:
        did=e.create(texts);e.call(did)
        old=e.chunks.settings
        new=ChunkSettings(chunk_size=3,chunk_overlap=0,_env_file=None)
        monkeypatch.setattr(document_chunks,'get_chunk_settings',lambda:new)
        assert e.chunks.call(did).status_code==200
        assert e.state(did)==(None,[])
        monkeypatch.setattr(document_chunks,'get_chunk_settings',lambda:old)

@pytest.mark.parametrize('kind',['count','single','total'])
def test_input_limits_before_provider(embeddings,monkeypatch,kind):
    e=embeddings;did=e.create()
    cfg=e.cfg.model_copy(update={'max_chunks':1} if kind=='count' else {'max_input_bytes':2,'max_total_input_bytes':2} if kind=='single' else {'max_input_bytes':8192,'max_total_input_bytes':10})
    monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg)
    assert e.call(did).status_code==413 and e.fake.calls==[] and e.state(did)==(None,[])


def test_failed_later_batch_leaves_old_results_intact(embeddings,monkeypatch):
    e=embeddings;did=e.create();e.call(did);before=e.state(did)
    cfg=e.cfg.model_copy(update={'model_revision':'app-v2'});e.fake.identity=cfg.identity
    monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg)
    e.fake.fail_at=len(e.fake.calls)+2
    assert e.call(did).status_code==503 and e.state(did)==before

@pytest.mark.parametrize('change',['source','chunks','revoke','disable','document','workspace','config'])
def test_final_revalidation_rejects_changes_during_provider(embeddings,monkeypatch,change):
    e=embeddings;did=e.create()
    def during():
        if change=='source':e.chunks.source(did)
        elif change=='chunks':
            e.chunks.source(did)
            from app.services.document_chunks import generate_chunks
            generate_chunks(e.chunks.tenants.users['A'],e.chunks.tenants.spaces['A'],did)
        elif change=='config':monkeypatch.setattr(service,'get_embedding_settings',lambda:e.cfg.model_copy(update={'model_revision':'app-v2'}))
        else:
            with e.factory.begin() as session:
                if change=='revoke':session.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id==e.chunks.tenants.spaces['A'],WorkspaceMember.user_id==e.chunks.tenants.users['D']))
                elif change=='disable':session.execute(update(User).where(User.id==e.chunks.tenants.users['A']).values(is_active=False))
                elif change=='document':session.execute(delete(Document).where(Document.id==did))
                else:session.execute(delete(Workspace).where(Workspace.id==e.chunks.tenants.spaces['A']))
    e.fake.hook=during
    response=e.call(did,user='D' if change=='revoke' else 'A')
    assert response.status_code in (401,404,409),response.text
    assert e.state(did)==(None,[])


def test_same_source_interleaving_reuses_winner_and_releases_connection(embeddings):
    e=embeddings;did=e.create();entered=Event();resume=Event();active=[0]
    engine=e.factory.kw['bind']
    def checkout(*a):active[0]+=1
    def checkin(*a):active[0]-=1
    event.listen(engine,'checkout',checkout);event.listen(engine,'checkin',checkin)
    def block():
        assert active[0]==0,'Provider retained a database connection'
        entered.set();assert resume.wait(10)
    e.fake.hook=block
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending=pool.submit(e.call,did)
            assert entered.wait(10)
            winner=e.call(did);assert winner.status_code==200,winner.text
            resume.set();late=pending.result(timeout=10)
        assert late.status_code==200 and late.json()['reused']
        assert late.json()['embedding_result_version']==winner.json()['embedding_result_version']
        assert len(e.state(did)[1])==winner.json()['chunk_count'] and active[0]==0
    finally:
        resume.set();event.remove(engine,'checkout',checkout);event.remove(engine,'checkin',checkin)


def test_late_configuration_does_not_overwrite_winner(embeddings,monkeypatch):
    e=embeddings;did=e.create();entered=Event();resume=Event()
    e.fake.hook=lambda:(entered.set(),resume.wait(10))
    with ThreadPoolExecutor(max_workers=1) as pool:
        late=pool.submit(e.call,did);assert entered.wait(10)
        cfg=e.cfg.model_copy(update={'model_revision':'app-v2'})
        monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg);e.fake.identity=cfg.identity
        winner=e.call(did);before=e.state(did);resume.set();response=late.result(timeout=10)
    assert winner.status_code==200 and response.status_code==409 and e.state(did)==before

@pytest.mark.parametrize('phase',['insert','flush','commit_before','commit_after'])
def test_partial_failure_rollback_and_commit_unknown(embeddings,monkeypatch,phase):
    e=embeddings;did=e.create();e.call(did);before=e.state(did)
    cfg=e.cfg.model_copy(update={'model_revision':'app-v2'});e.fake.identity=cfg.identity
    monkeypatch.setattr(service,'get_embedding_settings',lambda:cfg)
    original_execute=Session.execute;original_commit=Session.commit;original_flush=Session.flush
    def execute(session,statement,*args,**kw):
        if phase=='insert' and getattr(getattr(statement,'table',None),'name',None)=='document_chunk_embeddings' and getattr(statement,'is_insert',False):
            original_execute(session,statement,[args[0][0]],**kw)
            raise RuntimeError('synthetic private failure')
        return original_execute(session,statement,*args,**kw)
    def flush(session,*a,**kw):
        if phase=='flush' and any(isinstance(row,G) for row in session.new):raise RuntimeError('synthetic private flush')
        return original_flush(session,*a,**kw)
    def commit(session):
        # Snapshot transaction is read-only; inject only during publication.
        if session.info.get('embedding_publication'):
            if phase=='commit_after':original_commit(session)
            if phase.startswith('commit'):raise RuntimeError('synthetic private commit')
        return original_commit(session)
    def mark(session,statement,*a,**kw):
        if getattr(getattr(statement,'table',None),'name',None)=='document_embedding_generations' and getattr(statement,'is_delete',False):session.info['embedding_publication']=True
        return execute(session,statement,*a,**kw)
    with monkeypatch.context() as patch:
        patch.setattr(Session,'execute',mark);patch.setattr(Session,'flush',flush);patch.setattr(Session,'commit',commit)
        response=e.call(did)
    assert response.status_code==(503 if phase.startswith('commit') else 500),response.text
    assert 'private' not in response.text
    if phase=='commit_after':
        count=len(e.fake.calls);assert e.call(did).json()['reused'] and len(e.fake.calls)==count
        assert e.state(did)!=before
    else:assert e.state(did)==before


def test_process_slots_fail_closed_and_recover(embeddings):
    e=embeddings;did=e.create()
    assert service.GENERATION_SLOTS.acquire(False) and service.GENERATION_SLOTS.acquire(False)
    try:assert e.call(did).json()=={'detail':'embedding_generation_busy'}
    finally:service.GENERATION_SLOTS.release();service.GENERATION_SLOTS.release()
    assert e.call(did).status_code==200


def test_corrupted_chunk_text_does_not_match_trusted_page(embeddings):
    e=embeddings;did=e.create(('text',))
    with e.factory.begin() as session:
        session.execute(update(DocumentChunk).where(DocumentChunk.document_id==did).values(text='FAKE'))
    assert e.call(did).json()=={'detail':'embedding_source_expired'} and e.fake.calls==[]


def test_valid_large_chunk_is_rejected_before_embedding_request(embeddings,monkeypatch):
    from app.chunking.config import ChunkSettings
    from app.services import document_chunks
    e=embeddings
    monkeypatch.setattr(document_chunks,'get_chunk_settings',lambda:ChunkSettings(chunk_size=20000,chunk_overlap=0,_env_file=None))
    did=e.create(('x'*9000,))
    assert e.call(did).json()=={'detail':'embedding_input_limit_exceeded'} and e.fake.calls==[]


def test_not_generated_summary_and_get_never_constructs_provider(embeddings,monkeypatch):
    e=embeddings;did=e.create()
    monkeypatch.setattr(service,'get_provider',lambda cfg:pytest.fail('GET called provider'))
    response=e.call(did,'get').json()
    assert response['status']=='not_generated' and response['embedding_result_version'] is None
