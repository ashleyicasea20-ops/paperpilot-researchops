"""Signed JWT ASGI, explicit SQLite ranking adapter, real bounded service flow."""
import math
from types import SimpleNamespace
from uuid import UUID, uuid4
import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.dialects import postgresql
from app.models import Document, DocumentChunk as C, DocumentChunkEmbedding as E, DocumentEmbeddingGeneration as G, DocumentChunkGeneration as CG, DocumentPage, User, Workspace, WorkspaceMember
from app.schemas.semantic_search import SearchRequest
from app.services import semantic_search as service
from tests.test_document_embeddings import embeddings
from tests.test_document_chunks import chunks


def sqlite_rank(session, workspace_id, candidates, query, top_k):
    """Test-only numerical oracle; production refuses SQLite."""
    results=[]
    for candidate in candidates:
        rows=session.execute(select(E,C).join(C,C.id==E.chunk_id).join(Document,Document.id==E.document_id).where(
            Document.workspace_id==workspace_id,E.document_id==candidate.document_id,
            E.chunk_result_version==candidate.chunk_version,E.embedding_result_version==candidate.embedding_version)).all()
        for e,c in rows:
            distance=1-sum(a*b for a,b in zip(e.embedding,query))/math.sqrt(sum(a*a for a in e.embedding)*sum(a*a for a in query))
            results.append(dict(document_id=e.document_id,chunk_id=e.chunk_id,ordinal=c.ordinal,page_number=c.page_number,
                text=c.text,start_offset=c.start_offset,end_offset=c.end_offset,chunk_result_version=c.result_version,
                embedding_result_version=e.embedding_result_version,cosine_distance=distance))
    return sorted(results,key=lambda r:(r['cosine_distance'],r['document_id'],r['ordinal'],r['chunk_id']))[:top_k]


@pytest.fixture
def search(embeddings,auth_client,monkeypatch):
    e=embeddings
    monkeypatch.setattr(service,'_rank',sqlite_rank)
    def create(*args,**kw):
        did=e.create(*args,**kw)
        assert e.call(did).status_code==200
        e.fake.calls.clear()
        return did
    def call(body=None,user='A',workspace='A',**kw):
        path=f'/api/v1/workspaces/{e.chunks.tenants.spaces[workspace]}/search'
        kw.setdefault('headers',{} if user is None else {'Authorization':'Bearer '+e.chunks.tenants.tokens[user]})
        if body is not None:kw['json']=body
        return auth_client.post(path,**kw)
    return SimpleNamespace(e=e,create=create,call=call)


@pytest.mark.parametrize('value',[None,True,1,1.0,[],{},'', ' \t\n','x'*2049,'中'*683,'\ud800','a\x00b'])
def test_invalid_query(value):
    with pytest.raises(ValidationError):SearchRequest(query=value)


@pytest.mark.parametrize('value',['x'*2048,'中'*682,' 😀 query \n'])
def test_exact_query(value):
    assert SearchRequest(query=value).query==value


@pytest.mark.parametrize('value',[0,21,True,False,1.0,'5',None])
def test_invalid_top_k(value):
    with pytest.raises(ValidationError):SearchRequest(query='q',top_k=value)


@pytest.mark.parametrize('value',[1,20])
def test_top_k_boundaries(value):
    assert SearchRequest(query='q',top_k=value).top_k==value


@pytest.mark.parametrize('field',['model','provider','raw_vector','sql','api_key','region','order_by','dimensions','max_documents'])
def test_unknown_fields(field):
    with pytest.raises(ValidationError):SearchRequest(query='q',**{field:1})


def test_selection_validation():
    uid=uuid4()
    assert SearchRequest(query='q').top_k==5
    assert SearchRequest(query='q',document_ids=[uid,uid]).document_ids==[uid]
    for value in ([uid]*33,['bad'],True,'bad'):
        with pytest.raises(ValidationError):SearchRequest(query='q',document_ids=value)
    with pytest.raises(ValidationError):SearchRequest()


@pytest.mark.parametrize('user',['A','C','D','E'])
def test_traceable_cross_document_top_k(search,user):
    s=search;ids=[s.create(('Alpha 😀 source',)),s.create(('Beta source',))]
    result=s.call({'query':' Alpha 😀 source ','top_k':20},user=user)
    assert result.status_code==200,result.text
    assert result.headers['cache-control']=='no-store'
    hits=result.json()['hits'];assert set(h['document_id'] for h in hits)==set(map(str,ids))
    assert s.e.fake.calls==[[' Alpha 😀 source ']]
    assert hits==sorted(hits,key=lambda h:(h['cosine_distance'],h['document_id'],h['ordinal'],h['chunk_id']))
    with s.e.factory() as session:
        for hit in hits:
            page=session.get(DocumentPage,( __import__('uuid').UUID(hit['document_id']),hit['page_number']))
            assert page.text[hit['start_offset']:hit['end_offset']]==hit['text']
    assert all(set(h)=={'document_id','chunk_id','ordinal','page_number','text','start_offset','end_offset','truncated','chunk_result_version','embedding_result_version','cosine_distance'} for h in hits)


@pytest.mark.parametrize('user,code',[(None,401),('B',404),('F',404)])
def test_auth_and_hidden_resources(search,user,code):
    assert search.call({'query':'q'},user=user).status_code==code
    assert not search.e.fake.calls


@pytest.mark.parametrize('selection',[None,[]])
def test_empty_no_provider(search,selection):
    assert search.call({'query':'q','document_ids':selection}).json()['hits']==[]
    assert not search.e.fake.calls


def test_selection_does_not_expand(search):
    s=search;did=s.create()
    assert s.call({'query':'q','document_ids':[]}).json()['hits']==[]
    assert s.call({'query':'q','document_ids':[str(uuid4())]}).status_code==404
    assert s.call({'query':'q','document_ids':[str(did)]},workspace='B',user='B').status_code==404
    assert not s.e.fake.calls


@pytest.mark.parametrize('mutation',['page','chunk','missing_vector','generation','model','fingerprint','revision','chunk_version'])
def test_stale_excluded_before_ranking(search,mutation):
    s=search;bad=s.create();good=s.create()
    # A still-valid, even closer vector in another tenant must not enter rank.
    other=s.e.chunks.create(workspace_id=s.e.chunks.tenants.spaces['B'],uploader_id=s.e.chunks.tenants.users['B'])
    assert s.e.chunks.call(other,user='B',workspace='B').status_code==200
    assert s.e.call(other,user='B',workspace='B').status_code==200
    s.e.fake.calls.clear()
    async def embed(texts):
        s.e.fake.calls.append(list(texts))
        return [[1.0]+[0.0]*1023]
    s.e.fake.embed_batch=embed
    with s.e.factory.begin() as session:
        # Invalid and foreign vectors have theoretical distance 0; good is 1.
        for did,values in ((bad,[1.0,0.0]),(other,[1.0,0.0]),(good,[0.0,1.0])):
            session.execute(update(E).where(E.document_id==did).values(embedding=values+[0.0]*1022))
    with s.e.factory.begin() as session:
        if mutation=='page':session.execute(update(DocumentPage).where(DocumentPage.document_id==bad).values(text='changed source'))
        elif mutation=='chunk':session.execute(update(C).where(C.document_id==bad).values(text='xxxx'))
        elif mutation=='missing_vector':session.delete(session.scalars(select(E).where(E.document_id==bad)).first())
        elif mutation=='generation':session.execute(delete(G).where(G.document_id==bad))
        elif mutation=='model':session.execute(update(G).where(G.document_id==bad).values(model_revision='different'))
        elif mutation=='fingerprint':session.execute(update(G).where(G.document_id==bad).values(config_fingerprint='a'*64))
        elif mutation=='revision':session.execute(update(Document).where(Document.id==bad).values(parse_run_id=uuid4()))
        else:session.execute(delete(CG).where(CG.document_id==bad))
    ranked=[]
    def inspect_rank(session,workspace_id,candidates,query,top_k):
        ranked.append(tuple(c.document_id for c in candidates))
        assert ranked[-1]==(good,)
        return sqlite_rank(session,workspace_id,candidates,query,top_k)
    # Fixture owns this explicit adapter; production ranking stays unchanged.
    from unittest.mock import patch
    with patch.object(service,'_rank',inspect_rank):
        response=s.call({'query':'q','top_k':1})
    assert response.status_code==200,response.text
    assert ranked==[(good,)] and s.e.fake.calls==[['q']]
    assert response.json()['hits'][0]['document_id']==str(good)
    assert response.json()['hits'][0]['cosine_distance']==1.0
    s.e.fake.calls.clear()
    assert s.call({'query':'q','document_ids':[str(bad)]}).json()['hits']==[]
    assert not s.e.fake.calls


@pytest.mark.parametrize('kind,code',[('user',401),('member',404),('workspace',404),('document',404),('source',409),('chunk',409),('embedding',409),('config',409),('add',409)])
def test_revalidation_after_connection_free_provider(search,monkeypatch,kind,code):
    s=search;did=s.create();e=s.e
    def hook():
        assert e.factory.kw['bind'].pool.checkedout()==0
        if kind=='add':e.chunks.create();return
        if kind=='config':
            monkeypatch.setattr(service.embeddings,'get_embedding_settings',lambda:e.cfg.model_copy(update={'region':'cn-hongkong'}));return
        with e.factory.begin() as session:
            if kind=='user':session.execute(update(User).where(User.id==e.chunks.tenants.users['E']).values(is_active=False))
            elif kind=='member':session.execute(delete(WorkspaceMember).where(WorkspaceMember.user_id==e.chunks.tenants.users['E']))
            elif kind=='workspace':session.execute(delete(Workspace).where(Workspace.id==e.chunks.tenants.spaces['A']))
            elif kind=='document':session.execute(delete(Document).where(Document.id==did))
            elif kind=='source':session.execute(update(Document).where(Document.id==did).values(parse_run_id=uuid4()))
            elif kind=='chunk':session.execute(delete(CG).where(CG.document_id==did))
            else:session.execute(delete(G).where(G.document_id==did))
    e.fake.hook=hook
    response=s.call({'query':'private query','document_ids':None if kind=='add' else [str(did)]},user='E')
    assert response.status_code==code,response.text
    assert 'private query' not in response.text
    assert len(e.fake.calls)==1


def test_limits_precede_provider(search,monkeypatch):
    s=search;s.create();s.create()
    monkeypatch.setattr(service,'MAX_DOCUMENTS',1)
    assert s.call({'query':'q'}).status_code==413
    assert not s.e.fake.calls
    monkeypatch.setattr(service,'MAX_DOCUMENTS',32)
    monkeypatch.setattr(service,'MAX_VECTORS',1)
    assert s.call({'query':'q'}).status_code==413
    assert not s.e.fake.calls


def test_disabled_and_provider_failure(search,monkeypatch):
    s=search;s.create()
    monkeypatch.setattr(service.embeddings,'get_embedding_settings',lambda:s.e.cfg.model_copy(update={'enabled':False}))
    assert s.call({'query':'q'}).status_code==503
    assert not s.e.fake.calls
    monkeypatch.setattr(service.embeddings,'get_embedding_settings',lambda:s.e.cfg)
    s.e.fake.fail_at=1
    assert s.call({'query':'q'}).status_code==503


def test_production_has_no_sqlite_fallback(search,monkeypatch):
    s=search;s.create()
    with s.e.factory() as session:
        # Invoke the original function retained below, without test adapter.
        with pytest.raises(service.SearchError) as error:
            production_rank(session,None,(),[1.0]*1024,1)
        assert error.value.code=='search_database_unsupported'


production_rank=service._rank


def test_native_query_exact_tuple_binding():
    from sqlalchemy.sql import operators
    from sqlalchemy.sql.elements import Grouping, UnaryExpression
    from app.models.document_embedding import PublicVector
    candidates=[service.Candidate(uuid4(),uuid4(),uuid4(),'a'*64) for _ in range(2)]
    workspace_id=uuid4()
    query=service.build_search_query(workspace_id,candidates,[1.0]*1024,20)
    compiled=query.compile(dialect=postgresql.dialect())
    sql=str(compiled)
    def bound(predicate):
        assert predicate.operator is operators.eq
        return compiled.params[compiled.bind_names[predicate.right]]
    workspace,scope=query.whereclause.clauses
    assert str(workspace.left)=='documents.workspace_id' and bound(workspace)==workspace_id
    if isinstance(scope,Grouping):scope=scope.element
    assert scope.operator is operators.or_ and len(scope.clauses)==2
    actual=[]
    for conjunction in scope.clauses:
        if isinstance(conjunction,Grouping):conjunction=conjunction.element
        assert conjunction.operator is operators.and_ and len(conjunction.clauses)==3
        actual.append({str(p.left):bound(p) for p in conjunction.clauses})
    assert actual==[{'document_chunk_embeddings.document_id':c.document_id,
        'document_chunk_embeddings.chunk_result_version':c.chunk_version,
        'document_chunk_embeddings.embedding_result_version':c.embedding_version} for c in candidates]
    assert ' IN ' not in sql
    chunk_join=query.get_final_froms()[0].left.onclause
    assert chunk_join.operator is operators.and_
    assert {(str(p.left),str(p.right)) for p in chunk_join.clauses}=={
        ('document_chunks.id','document_chunk_embeddings.chunk_id'),
        ('document_chunks.document_id','document_chunk_embeddings.document_id'),
        ('document_chunks.result_version','document_chunk_embeddings.chunk_result_version')}
    assert all(p.operator is operators.eq for p in chunk_join.clauses)
    vector_type=compiled.binds['query_vector'].type
    assert isinstance(vector_type,PublicVector) and vector_type.dim==1024
    assert compiled.params['query_vector']==[1.0]*1024
    with pytest.raises(ValueError):vector_type.bind_processor(postgresql.dialect())([1.0]*1023)
    assert compiled.params[compiled.bind_names[query._limit_clause]]==20
    # SQLAlchemy wraps the ordered distance label in a label-reference node.
    order=[p if isinstance(p,UnaryExpression) else p.element for p in query._order_by_clauses]
    assert len(order)==4 and all(p.modifier is operators.asc_op for p in order)
    assert order[0].element.element.operator.opstring=='<=>'
    assert order[0].element.element.right.key=='query_vector'
    assert [str(p.element) for p in order[1:]]==[
        'document_chunk_embeddings.document_id','document_chunks.ordinal','document_chunk_embeddings.chunk_id']
    assert 'embedding' not in query.selected_columns.keys()


@pytest.mark.parametrize('chunked',[False,True])
def test_body_limit_before_parsing(search,chunked):
    async def stream():
        for _ in range(20):yield b'x'*1024
    response=search.call(content=stream() if chunked else b'x'*16385)
    assert response.status_code==413
    assert response.json()=={'detail':'search_body_limit'}
    assert not search.e.fake.calls


def test_invalid_body_and_token(search):
    for body in ({},{'query':None},{'query':True},{'query':'q','top_k':True},{'query':'q','sql':'secret'}):
        assert search.call(body).status_code==422
    assert search.call({'query':'q'},headers={'Authorization':'Bearer invalid'}).status_code==401
    assert not search.e.fake.calls


def test_exact_distances_ties_and_selection(search):
    s=search;ids=[s.create(('source one',)),s.create(('source two',))]
    with s.e.factory.begin() as session:
        for did,axis in zip(ids,[1.0,-1.0]):
            session.execute(update(E).where(E.document_id==did).values(embedding=[axis]+[0.0]*1023))
    async def embed(texts):
        s.e.fake.calls.append(texts)
        return [[1.0]+[0.0]*1023]
    s.e.fake.embed_batch=embed
    response=s.call({'query':'q','top_k':20}).json()
    distances=[h['cosine_distance'] for h in response['hits']]
    assert set(distances)=={0.0,2.0} and distances==sorted(distances)
    selected=s.call({'query':'q','document_ids':[str(ids[1])]}).json()['hits']
    assert selected and all(h['document_id']==str(ids[1]) and h['cosine_distance']==2.0 for h in selected)


def test_excerpt_and_serialization_budget(search,monkeypatch):
    from app.chunking.config import ChunkSettings
    s=search
    monkeypatch.setattr(service.embeddings.chunks,'get_chunk_settings',lambda:ChunkSettings(chunk_size=2000,chunk_overlap=0,_env_file=None))
    did=s.create(('中😀'*600,))
    response=s.call({'query':'q','top_k':20})
    assert response.status_code==200,response.text
    hit=response.json()['hits'][0]
    assert hit['truncated'] and len(hit['text'].encode())<=1536
    assert hit['text']==('中😀'*600)[hit['start_offset']:hit['end_offset']]
    assert len(response.content)<262144
    monkeypatch.setattr(service,'MAX_RESPONSE_BYTES',100)
    assert s.call({'query':'q'}).status_code==413


@pytest.mark.parametrize('value',[[0.0]*1024,[float('nan')]*1024,[True]*1024,[1.0]*1023,[float('inf')]*1024])
def test_query_vector_rejected(search,value):
    s=search;s.create()
    async def bad(texts):return [value]
    s.e.fake.embed_batch=bad
    assert s.call({'query':'q'}).status_code==502


def test_identity_rejected_and_empty_zero_generation(search):
    s=search;s.create(('', ' \n'))
    assert s.call({'query':'q'}).json()['hits']==[]
    assert not s.e.fake.calls
    s.create()
    s.e.fake.identity={**s.e.cfg.identity,'region':'elsewhere'}
    assert s.call({'query':'q'}).status_code==503
    assert not s.e.fake.calls


def test_actual_document_limit(search):
    s=search
    for _ in range(32):s.e.chunks.create(status='pending')
    assert s.call({'query':'q'}).status_code==200
    s.e.chunks.create(status='pending')
    assert s.call({'query':'q'}).status_code==413
    assert not s.e.fake.calls


def test_provider_timeout_retains_shared_slot(search,monkeypatch):
    from threading import BoundedSemaphore,Event,enumerate as threads
    s=search;s.create()
    slots=BoundedSemaphore(1);entered=Event();release=Event()
    monkeypatch.setattr(service.embeddings,'GENERATION_SLOTS',slots)
    monkeypatch.setattr(service.embeddings,'get_embedding_settings',lambda:s.e.cfg.model_copy(update={'total_deadline_seconds':0.1}))
    def hook():
        entered.set()
        assert release.wait(5)
    s.e.fake.hook=hook
    workers=set(threads())
    try:
        response=s.call({'query':'q'})
        assert entered.is_set() and response.status_code==504
        assert s.e.factory.kw['bind'].pool.checkedout()==0
        assert s.call({'query':'q'}).status_code==429
        assert not slots.acquire(blocking=False)
    finally:
        release.set()
        for worker in set(threads())-workers:
            if worker.name.startswith('paperpilot-embedding'):worker.join(5)
    assert slots.acquire(blocking=False)
    slots.release()
    assert s.e.factory.kw['bind'].pool.checkedout()==0


def test_no_persistence_and_permission_change_to_viewer(search):
    s=search;did=s.create();before=s.e.state(did)
    def hook():
        with s.e.factory.begin() as session:
            session.execute(update(WorkspaceMember).where(WorkspaceMember.user_id==s.e.chunks.tenants.users['C']).values(role='viewer'))
    s.e.fake.hook=hook
    assert s.call({'query':'ephemeral only'},user='C').status_code==200
    assert s.e.state(did)==before


def test_expired_token(search,auth_settings):
    import jwt,time
    from app.core.token import issue_access_token
    token=issue_access_token(search.e.chunks.tenants.users['A'],auth_settings)
    claims=jwt.decode(token,options={'verify_signature':False})
    claims.update(iat=int(time.time())-1000,nbf=int(time.time())-1000,exp=int(time.time())-100)
    expired=jwt.encode(claims,bytes.fromhex(auth_settings.jwt_secret_key.get_secret_value()),algorithm='HS256')
    assert search.call({'query':'q'},headers={'Authorization':'Bearer '+expired}).status_code==401


@pytest.mark.parametrize('resource',['pages','chars'])
@pytest.mark.parametrize('over',[False,True])
def test_cumulative_source_budget_before_page_materialization(search,monkeypatch,resource,over):
    from sqlalchemy import event
    s=search;ids=[s.create(('abcd','efgh')),s.create(('ijkl','mnop'))]
    # Every document individually fits; total is four pages / 16 code points.
    monkeypatch.setattr(service,'MAX_SOURCE_PAGES',4-int(over) if resource=='pages' else 4096)
    monkeypatch.setattr(service,'MAX_SOURCE_CHARS',16-int(over) if resource=='chars' else 8_000_000)
    snapshots=[];page_reads=[]
    original=service.embeddings._snapshot
    def snapshot(*args):
        snapshots.append(args[1].id)
        return original(*args)
    monkeypatch.setattr(service.embeddings,'_snapshot',snapshot)
    def observe(conn,cursor,statement,parameters,context,executemany):
        if 'substr(document_pages.text' in statement.lower():page_reads.append(statement)
    engine=s.e.factory.kw['bind']
    event.listen(engine,'before_cursor_execute',observe)
    try:
        response=s.call({'query':'query only'})
        assert response.status_code==(413 if over else 200),response.text
        if over:
            assert response.json()=={'detail':'search_scope_limit'}
            assert not snapshots and not page_reads and not s.e.fake.calls
            # Narrowing the selection succeeds, rather than silently truncating.
            selected=s.call({'query':'query only','document_ids':[str(ids[0])]} )
            assert selected.status_code==200 and selected.json()['hits']
            assert {h['document_id'] for h in selected.json()['hits']}=={str(ids[0])}
            assert s.e.fake.calls==[['query only']]
        else:
            assert len(snapshots)==4 and len(page_reads)==8
            assert s.e.fake.calls==[['query only']]
    finally:
        event.remove(engine,'before_cursor_execute',observe)


def test_source_budget_uses_actual_pages_not_declared_metadata(search,monkeypatch):
    s=search;ids=[s.create(('abcd','efgh')),s.create(('ijkl','mnop'))]
    with s.e.factory.begin() as session:
        session.execute(update(Document).where(Document.id.in_(ids)).values(parse_page_count=1))
    monkeypatch.setattr(service,'MAX_SOURCE_PAGES',3)
    monkeypatch.setattr(service.embeddings,'_snapshot',lambda *args:pytest.fail('must reject before full validation'))
    assert s.call({'query':'q'}).json()=={'detail':'search_scope_limit'}
    assert not s.e.fake.calls


@pytest.mark.parametrize('resource',['pages','chars'])
def test_source_growth_hits_final_budget_before_full_validation(search,monkeypatch,resource):
    s=search;did=s.create(('abcd',));snapshots=[]
    original=service.embeddings._snapshot
    def snapshot(*args):
        snapshots.append(args[1].id)
        return original(*args)
    monkeypatch.setattr(service.embeddings,'_snapshot',snapshot)
    monkeypatch.setattr(service,'MAX_SOURCE_PAGES',1 if resource=='pages' else 4096)
    monkeypatch.setattr(service,'MAX_SOURCE_CHARS',4 if resource=='chars' else 8_000_000)
    def grow():
        assert s.e.factory.kw['bind'].pool.checkedout()==0
        with s.e.factory.begin() as session:
            if resource=='pages':
                session.add(DocumentPage(document_id=did,page_number=2,text='more'))
                session.execute(update(Document).where(Document.id==did).values(parse_page_count=2))
            else:session.execute(update(DocumentPage).where(DocumentPage.document_id==did).values(text='abcde'))
    s.e.fake.hook=grow
    response=s.call({'query':'q'})
    assert response.status_code==413 and response.json()=={'detail':'search_scope_limit'}
    assert snapshots==[did] and s.e.fake.calls==[['q']]


def test_source_budget_isolated_from_other_workspace(search,monkeypatch):
    s=search;did=s.create(('abcd',))
    other=s.e.chunks.create(('longer','foreign','pages'),workspace_id=s.e.chunks.tenants.spaces['B'],uploader_id=s.e.chunks.tenants.users['B'])
    monkeypatch.setattr(service,'MAX_SOURCE_PAGES',1)
    monkeypatch.setattr(service,'MAX_SOURCE_CHARS',4)
    response=s.call({'query':'q'})
    assert response.status_code==200 and {h['document_id'] for h in response.json()['hits']}=={str(did)}
    s.e.fake.calls.clear()
    response=s.call({'query':'q'},workspace='B',user='B')
    assert response.status_code==413 and not s.e.fake.calls


def test_search_interrupted_caller_keeps_running_worker_slot(search,monkeypatch):
    """Interrupt the actual Search foreground after its provider executor starts."""
    import asyncio
    from contextlib import contextmanager
    from threading import BoundedSemaphore,Event
    from app.embeddings import runtime
    s=search;did=s.create();entered=Event();release=Event();provider_closed=Event()
    slots=BoundedSemaphore(1)
    monkeypatch.setattr(service.embeddings,'GENERATION_SLOTS',slots)
    monkeypatch.setattr(service.embeddings,'get_embedding_settings',lambda:s.e.cfg.model_copy(update={'total_deadline_seconds':5}))
    calls=[];transactions=[];jobs=[]
    class Blocking:
        identity=s.e.cfg.identity
        async def embed_batch(self,texts):
            calls.append(list(texts))
            def block():
                entered.set()
                assert release.wait(5)
            try:
                await asyncio.to_thread(block)
                return [[1.0]+[0.0]*1023]
            finally:provider_closed.set()
    monkeypatch.setattr(service.embeddings,'get_provider',lambda cfg:Blocking())
    original_transaction=service.workspace_write_session
    @contextmanager
    def track_transaction():
        with original_transaction() as session:
            transactions.append(session)
            yield session
    monkeypatch.setattr(service,'workspace_write_session',track_transaction)
    monkeypatch.setattr(service,'_rank',lambda *args:pytest.fail('interrupted search must not rank stale hits'))
    original_job=runtime._ProviderJob
    class CallerInterrupted(BaseException):pass
    class Interrupted(original_job):
        def __init__(self,*args,**kw):
            super().__init__(*args,**kw);jobs.append(self)
            self.real_wait=self.done.wait
            def interrupt(_):
                assert entered.wait(3)
                assert len(transactions)==1 and not transactions[0].in_transaction()
                assert s.e.factory.kw['bind'].pool.checkedout()==0
                raise CallerInterrupted()
            self.done.wait=interrupt
    monkeypatch.setattr(runtime,'_ProviderJob',Interrupted)
    try:
        with pytest.raises(CallerInterrupted):
            service.search(s.e.chunks.tenants.users['A'],s.e.chunks.tenants.spaces['A'],SearchRequest(query='singleton query'))
        assert len(transactions)==1 and calls==[['singleton query']]
        assert not slots.acquire(blocking=False)
        assert s.call({'query':'other request'}).status_code==429
        assert len(transactions)==1 and len(jobs)==1
    finally:
        release.set()
        if jobs:assert jobs[0].real_wait(5)
    assert provider_closed.is_set() and jobs[0].abandoned.is_set()
    assert slots.acquire(blocking=False) and not slots.acquire(blocking=False)
    slots.release()
    with pytest.raises(ValueError):slots.release()  # exactly one release, never two
    assert len(transactions)==1 and s.e.factory.kw['bind'].pool.checkedout()==0


def test_equal_distance_top_k_stable_versions_and_slices(search):
    s=search;ids=[s.create(('中😀abcdef',)),s.create(('ghijklmnop',))]
    with s.e.factory.begin() as session:
        session.execute(update(E).where(E.document_id.in_(ids)).values(embedding=[0.0,1.0]+[0.0]*1022))
        expected=sorted([(str(e.document_id),c.ordinal,str(c.id)) for e,c in session.execute(
            select(E,C).join(C,C.id==E.chunk_id).where(E.document_id.in_(ids)))])
        versions={str(g.document_id):(str(g.chunk_result_version),str(g.embedding_result_version)) for g in session.scalars(select(G).where(G.document_id.in_(ids)))}
        pages={(str(p.document_id),p.page_number):p.text for p in session.scalars(select(DocumentPage).where(DocumentPage.document_id.in_(ids)))}
    async def embed(texts):
        s.e.fake.calls.append(list(texts));return [[1.0]+[0.0]*1023]
    s.e.fake.embed_batch=embed
    for top_k in (1,4,20):
        results=[]
        for _ in range(2):
            response=s.call({'query':'q','top_k':top_k})
            assert response.status_code==200,response.text
            hits=response.json()['hits']
            results.append([(h['document_id'],h['ordinal'],h['chunk_id']) for h in hits])
            assert all(h['cosine_distance']==1.0 for h in hits)
            for h in hits:
                assert (h['chunk_result_version'],h['embedding_result_version'])==versions[h['document_id']]
                assert h['text']==pages[(h['document_id'],h['page_number'])][h['start_offset']:h['end_offset']]
        assert results[0]==results[1]==expected[:top_k]


def test_http_disconnect_after_body_does_not_cancel_sync_handler(search,monkeypatch):
    """ASGI disconnect availability is not a cancellation signal to sync work."""
    import asyncio,json
    from threading import Event
    from app.main import app
    s=search;s.create();entered=Event();release=Event();disconnected=Event()
    received=[];sent=[]
    def hook():
        entered.set();assert release.wait(5)
    s.e.fake.hook=hook
    path=f'/api/v1/workspaces/{s.e.chunks.tenants.spaces["A"]}/search'
    async def scenario():
        async def receive():
            received.append('disconnect' if disconnected.is_set() else 'body')
            if disconnected.is_set():return {'type':'http.disconnect'}
            return {'type':'http.request','body':b'{"query":"q"}','more_body':False}
        async def send(message):sent.append(message)
        scope=dict(type='http',asgi={'version':'3.0'},http_version='1.1',method='POST',scheme='http',
            path=path,raw_path=path.encode(),query_string=b'',root_path='',server=('testserver',80),client=('testclient',123),
            headers=[(b'content-type',b'application/json'),(b'authorization',('Bearer '+s.e.chunks.tenants.tokens['A']).encode())])
        task=asyncio.create_task(app(scope,receive,send))
        try:
            assert await asyncio.to_thread(entered.wait,3)
            assert s.e.factory.kw['bind'].pool.checkedout()==0
            disconnected.set()
            assert not task.done() and not sent
        finally:
            release.set()
            await asyncio.wait_for(task,5)
    asyncio.run(scenario())
    assert received==['body']  # no receiver polls disconnect while sync work runs
    assert next(m['status'] for m in sent if m['type']=='http.response.start')==200
    result=json.loads(b''.join(m.get('body',b'') for m in sent if m['type']=='http.response.body'))
    assert result['hits'] and s.e.fake.calls==[['q']]
    assert s.e.factory.kw['bind'].pool.checkedout()==0
