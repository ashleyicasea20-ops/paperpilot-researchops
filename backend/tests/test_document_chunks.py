"""Real authenticated ASGI + memory SQLite; deterministic interleavings.

These tests establish transaction/fault behavior, not PostgreSQL row-lock proof.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4
import pytest
import jwt
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.exc import OperationalError
from app.chunking.config import ChunkSettings
from app.core.token import issue_access_token
from app.models import Document, DocumentPage, DocumentChunk, DocumentChunkGeneration, Workspace, WorkspaceMember, User
from app.services import document_chunks as service


@pytest.fixture
def chunks(workspace_database, workspace_tenants, auth_client, monkeypatch):
    cfg=ChunkSettings(chunk_size=4,chunk_overlap=1,_env_file=None)
    monkeypatch.setattr(service,"get_chunk_settings",lambda:cfg)
    f=workspace_database;t=workspace_tenants
    def create(texts=("a😀中文bcdef", " \t\n", "Last page"), **changes):
        did=uuid4()
        values=dict(id=did,workspace_id=t.spaces["A"],uploader_id=t.users["A"],original_filename="test.pdf",
            storage_key=uuid4().hex,file_size=10,sha256=uuid4().hex*2,status="ready",parse_page_count=len(texts),
            parse_has_text=any(text.strip() for text in texts),parse_version="pdf-text-v1",parse_run_id=uuid4())
        values.update(changes)
        with f.begin() as s:
            s.add(Document(**values));s.flush()
            s.add_all([DocumentPage(document_id=did,page_number=n,text=text) for n,text in enumerate(texts,1)])
        return did
    def call(did,method="post",user="A",workspace="A",**kw):
        path=f"/api/v1/workspaces/{t.spaces.get(workspace,workspace)}/documents/{did}/chunks"
        kw.setdefault("headers",{} if user is None else {"Authorization":"Bearer "+t.tokens[user]})
        return getattr(auth_client,method)(path,**kw)
    def change(did,**values):
        with f.begin() as s:s.execute(update(Document).where(Document.id==did).values(**values))
    def source(did,text="new source😀"):
        with f.begin() as s:
            s.execute(update(Document).where(Document.id==did).values(parse_run_id=uuid4(),parse_page_count=1,parse_has_text=True))
            s.execute(delete(DocumentPage).where(DocumentPage.document_id==did))
            s.add(DocumentPage(document_id=did,page_number=1,text=text))
    def state(did):
        with f() as s:
            g=s.get(DocumentChunkGeneration,did)
            return (None if g is None else (g.result_version,g.chunk_count,g.generated_at),
                [(v.id,v.result_version,v.text) for v in s.scalars(select(DocumentChunk).where(DocumentChunk.document_id==did).order_by(DocumentChunk.ordinal))])
    return SimpleNamespace(create=create,call=call,change=change,source=source,state=state,factory=f,tenants=t,settings=cfg)


@pytest.mark.parametrize("user",["A","C","D"])
def test_generate_reuse_and_source_offsets(chunks,user):
    did=chunks.create()
    response=chunks.call(did,user=user)
    assert response.status_code==200,response.text
    assert not response.json()["reused"] and "chunks" not in response.json()
    before=chunks.state(did)
    repeat=chunks.call(did,user=user)
    assert repeat.json()["reused"] and repeat.json()["result_version"]==response.json()["result_version"]
    assert chunks.state(did)==before
    read=chunks.call(did,"get",user=user).json()
    with chunks.factory() as s:
        pages={p.page_number:p.text for p in s.scalars(select(DocumentPage).where(DocumentPage.document_id==did))}
        generation=s.get(DocumentChunkGeneration,did)
        assert len(generation.page_fingerprints)==3
    assert read["chunk_count"]==len(read["chunks"])
    assert all(c["text"]==pages[c["page_number"]][c["start_offset"]:c["end_offset"]] for c in read["chunks"])
    assert all(c["page_number"]!=2 for c in read["chunks"])


@pytest.mark.parametrize("user",["A","C","D","E"])
def test_all_roles_read_but_viewer_cannot_generate(chunks,user):
    did=chunks.create();chunks.call(did)
    assert chunks.call(did,"get",user=user).status_code==200
    if user=="E":assert chunks.call(did,user=user).status_code==403


@pytest.mark.parametrize("method",["get","post"])
@pytest.mark.parametrize("user,status",[(None,401),("F",404),("B",404)])
def test_unauthenticated_and_nonmembers(chunks,method,user,status):
    assert chunks.call(chunks.create(),method,user=user).status_code==status


@pytest.mark.parametrize("method",["get","post"])
def test_cross_workspace_missing_invalid_jwt_and_disabled(chunks,method,auth_settings):
    did=chunks.create()
    assert chunks.call(did,method,workspace="B").status_code==404
    assert chunks.call(uuid4(),method).status_code==404
    for token in ("invalid",jwt.encode({"sub":str(chunks.tenants.users["A"]),"iat":1,"nbf":1,"exp":2,"iss":"paperpilot-researchops","aud":"paperpilot-api","token_type":"access"},bytes.fromhex(auth_settings.jwt_secret_key.get_secret_value()),algorithm="HS256")):
        assert chunks.call(did,method,headers={"Authorization":"Bearer "+token}).status_code==401
    with chunks.factory.begin() as s:s.execute(update(User).where(User.id==chunks.tenants.users["A"]).values(is_active=False))
    assert chunks.call(did,method).status_code==401


@pytest.mark.parametrize("status",["pending","processing","failed"])
def test_nonready_sources(chunks,status):
    did=chunks.create(status=status)
    assert chunks.call(did).json()=={"detail":"chunk_source_"+status}
    assert chunks.state(did)==(None,[])


@pytest.mark.parametrize("change",[dict(parse_page_count=None),dict(parse_has_text=None),dict(parse_version=None),dict(parse_run_id=None),dict(parse_page_count=4),dict(parse_has_text=False),dict(parse_error="internal_error")])
def test_incomplete_or_untrusted_source(chunks,change):
    did=chunks.create(**change)
    assert chunks.call(did).json()=={"detail":"chunk_source_invalid"}


def test_missing_physical_page_and_same_count_wrong_number(chunks):
    did=chunks.create()
    with chunks.factory.begin() as s:s.execute(update(DocumentPage).where(DocumentPage.document_id==did,DocumentPage.page_number==2).values(page_number=4))
    assert chunks.call(did).json()=={"detail":"chunk_source_invalid"}
    with chunks.factory.begin() as s:s.execute(delete(DocumentPage).where(DocumentPage.document_id==did,DocumentPage.page_number==4))
    assert chunks.call(did).json()=={"detail":"chunk_source_invalid"}


def test_zero_chunks_and_not_generated(chunks):
    did=chunks.create(("", " \t\n"))
    assert chunks.call(did,"get").json()=={"detail":"chunk_not_generated"}
    response=chunks.call(did).json()
    assert response["chunk_count"]==0
    assert chunks.call(did,"get").json()["chunks"]==[]
    assert chunks.call(did).json()["reused"]


def test_rebuild_config_source_stale_and_bound_pagination(chunks,monkeypatch):
    did=chunks.create();first=chunks.call(did).json();version=first["result_version"]
    selected=chunks.call(did,"get",params={"limit":1}).json()
    assert selected["next_offset"]==1
    assert chunks.call(did,"get",params={"offset":1}).status_code==422
    second=chunks.call(did,"get",params={"offset":1,"limit":1,"result_version":version}).json()
    assert second["chunks"][0]["ordinal"]==1
    cfg=ChunkSettings(chunk_size=3,chunk_overlap=0,_env_file=None)
    monkeypatch.setattr(service,"get_chunk_settings",lambda:cfg)
    assert chunks.call(did,"get").json()=={"detail":"chunk_result_stale"}
    rebuilt=chunks.call(did).json();assert rebuilt["result_version"]!=version
    assert chunks.call(did,"get",params={"result_version":version}).json()=={"detail":"chunk_version_expired"}
    chunks.source(did)
    assert chunks.call(did,"get").json()=={"detail":"chunk_result_stale"}
    assert chunks.call(did).json()["result_version"]!=rebuilt["result_version"]
    chunks.change(did,status="processing")
    assert chunks.call(did,"get").json()=={"detail":"chunk_result_stale"}


@pytest.mark.parametrize("params",[dict(limit=0),dict(limit=51),dict(offset=-1),dict(offset=50001),dict(result_version="bad"),dict(offset="bad")])
def test_invalid_pagination(chunks,params):
    assert chunks.call(chunks.create(),"get",params=params).status_code==422


@pytest.mark.parametrize("body",[{"parse_run_id":"fake"},{"chunk_size":1},{"source":[]},{"workspace_id":"fake"}])
def test_client_cannot_supply_source_or_configuration(chunks,body):
    assert chunks.call(chunks.create(),json=body).status_code==422


@pytest.mark.parametrize("field,value",[("max_pages",2),("max_page_chars",3),("max_total_chars",10),("max_chunks",1),("max_chunk_chars",4)])
def test_limits_do_not_publish(chunks,monkeypatch,field,value):
    did=chunks.create()
    data=chunks.settings.model_dump();data[field]=value
    if field=="max_total_chars":data["max_page_chars"]=10
    cfg=ChunkSettings(_env_file=None,**data);monkeypatch.setattr(service,"get_chunk_settings",lambda:cfg)
    assert chunks.call(did).status_code==413
    assert chunks.state(did)==(None,[])


def test_response_bytes_are_limited(chunks,monkeypatch):
    cfg=ChunkSettings(chunk_size=2000,chunk_overlap=0,max_response_bytes=1024,_env_file=None)
    monkeypatch.setattr(service,"get_chunk_settings",lambda:cfg)
    did=chunks.create(("😀"*2000,))
    assert chunks.call(did).status_code==200
    response=chunks.call(did,"get")
    assert response.status_code==413 and response.json()=={"detail":"chunk_response_limit"}


@pytest.mark.parametrize("action,status",[("permission",403),("account",401),("reparse",409),("document",404),("workspace",404),("source",409),("config",409)])
def test_computation_releases_connection_and_rechecks_authority_and_source(chunks,monkeypatch,action,status):
    did=chunks.create();original=service.split_pages
    def split(pages,cfg):
        assert chunks.factory.kw["bind"].pool.checkedout()==0
        with chunks.factory.begin() as s:
            if action=="permission":s.execute(update(WorkspaceMember).where(WorkspaceMember.user_id==chunks.tenants.users["D"]).values(role="viewer"))
            elif action=="account":s.execute(update(User).where(User.id==chunks.tenants.users["D"]).values(is_active=False))
            elif action=="reparse":s.execute(update(Document).where(Document.id==did).values(status="processing",parse_run_id=uuid4()))
            elif action=="document":s.execute(delete(Document).where(Document.id==did))
            elif action=="workspace":s.execute(delete(Workspace).where(Workspace.id==chunks.tenants.spaces["A"]))
            elif action=="source":s.execute(update(DocumentPage).where(DocumentPage.document_id==did,DocumentPage.page_number==1).values(text="changed"))
            elif action=="config":monkeypatch.setattr(service,"get_chunk_settings",lambda:ChunkSettings(chunk_size=5,chunk_overlap=1,_env_file=None))
        return original(pages,cfg)
    monkeypatch.setattr(service,"split_pages",split)
    assert chunks.call(did,user="D").status_code==status
    assert chunks.state(did)==(None,[])


def test_two_identical_requests_interleave_and_reuse_one_generation(chunks,monkeypatch):
    did=chunks.create();started=Event();release=Event();original=service.split_pages
    def blocked(pages,cfg):
        started.set();assert release.wait(10);return original(pages,cfg)
    monkeypatch.setattr(service,"split_pages",blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(chunks.call,did)
        assert started.wait(10)
        monkeypatch.setattr(service,"split_pages",original)
        winner=chunks.call(did).json();before=chunks.state(did);release.set();late=future.result(10)
    assert late.status_code==200 and late.json()["reused"]
    assert late.json()["result_version"]==winner["result_version"] and chunks.state(did)==before


def test_late_old_source_cannot_overwrite_new_result(chunks,monkeypatch):
    did=chunks.create();original=service.split_pages;winner=[]
    def interleave(pages,cfg):
        monkeypatch.setattr(service,"split_pages",original);chunks.source(did)
        winner.append(chunks.call(did).json());return original(pages,cfg)
    monkeypatch.setattr(service,"split_pages",interleave)
    assert chunks.call(did).json()=={"detail":"chunk_source_changed"}
    assert str(chunks.state(did)[0][0])==winner[0]["result_version"]


@pytest.mark.parametrize("when",["chunks","metadata","before_commit"])
def test_faults_rollback_rebuild_and_preserve_previous_generation(chunks,monkeypatch,when):
    did=chunks.create();chunks.call(did);before=chunks.state(did)
    cfg=ChunkSettings(chunk_size=5,chunk_overlap=1,_env_file=None);monkeypatch.setattr(service,"get_chunk_settings",lambda:cfg)
    engine=chunks.factory.kw["bind"]
    def fail_sql(conn,cursor,statement,parameters,context,executemany):
        if (when=="chunks" and statement.startswith("INSERT INTO document_chunks")) or (when=="metadata" and statement.startswith("UPDATE document_chunk_generations")):
            raise RuntimeError("synthetic private SQL /secret/path")
    def fail_commit(session):raise RuntimeError("synthetic lost ack")
    event.listen(engine,"before_cursor_execute",fail_sql)
    if when=="before_commit":event.listen(chunks.factory.class_,"before_commit",fail_commit)
    try:
        response=chunks.call(did)
        assert response.status_code==(503 if when=="before_commit" else 500)
        assert "secret" not in response.text and "SQL" not in response.text
    finally:
        event.remove(engine,"before_cursor_execute",fail_sql)
        if when=="before_commit":event.remove(chunks.factory.class_,"before_commit",fail_commit)
    assert chunks.state(did)==before
    assert chunks.call(did).status_code==200


def test_commit_applied_but_ack_lost_preserves_published_result_and_retry(chunks):
    did=chunks.create();engine=chunks.factory.kw["bind"]
    def lost(session):raise RuntimeError("lost acknowledgement /private/path")
    # Snapshot commits first; inject only after the publication INSERT.
    def arm(conn,cursor,statement,parameters,context,executemany):
        if statement.startswith("INSERT INTO document_chunks"):
            event.listen(chunks.factory.class_,"after_commit",lost,once=True)
    event.listen(engine,"after_cursor_execute",arm)
    try:
        response=chunks.call(did)
        assert response.status_code==503 and response.json()=={"detail":"chunk_commit_unknown"}
    finally:event.remove(engine,"after_cursor_execute",arm)
    before=chunks.state(did);assert before[0] and before[1]
    retry=chunks.call(did).json();assert retry["reused"] and chunks.state(did)==before


def test_get_materializes_one_version_then_rebuild_cannot_mix_rows(chunks,monkeypatch):
    did=chunks.create();first=chunks.call(did).json()
    original=service.workspace_write_session
    from contextlib import contextmanager
    @contextmanager
    def interleave():
        with original() as s:yield s
        monkeypatch.setattr(service,"workspace_write_session",original)
        chunks.source(did);assert chunks.call(did).status_code==200
    monkeypatch.setattr(service,"workspace_write_session",interleave)
    page=chunks.call(did,"get",params={"limit":1}).json()
    assert page["result_version"]==first["result_version"] and page["chunks"][0]["text"]=="a😀中文"
    assert chunks.call(did,"get",params={"offset":1,"result_version":page["result_version"]}).json()=={"detail":"chunk_version_expired"}


def test_database_failure_is_redacted(chunks,monkeypatch):
    def fail(*a,**kw):raise OperationalError("private SQL",{},Exception("private credentials"))
    did=chunks.create();monkeypatch.setattr(service,"_source",fail)
    response=chunks.call(did)
    assert response.status_code==503 and response.json()=={"detail":"Database is unavailable"}


def test_partial_physical_insert_is_rolled_back(chunks,monkeypatch):
    did=chunks.create();chunks.call(did);before=chunks.state(did)
    monkeypatch.setattr(service,"get_chunk_settings",lambda:ChunkSettings(chunk_size=3,chunk_overlap=0,_env_file=None))
    engine=chunks.factory.kw["bind"];inserted=[]
    def partial(cursor,statement,parameters,context):
        if statement.startswith("INSERT INTO document_chunks"):
            cursor.execute(statement,parameters[0]);inserted.append(True)
            raise RuntimeError("synthetic fault after first inserted chunk")
    event.listen(engine,"do_executemany",partial)
    try:assert chunks.call(did).status_code==500
    finally:event.remove(engine,"do_executemany",partial)
    assert inserted==[True] and chunks.state(did)==before


def test_input_limit_rejects_before_any_page_text_is_loaded(chunks,monkeypatch):
    did=chunks.create(("a"*20,));cfg=ChunkSettings(max_page_chars=10,_env_file=None)
    monkeypatch.setattr(service,"get_chunk_settings",lambda:cfg)
    engine=chunks.factory.kw["bind"];texts=[]
    def observe(conn,cursor,statement,parameters,context,executemany):
        if "substr(document_pages.text" in statement:texts.append(True)
    event.listen(engine,"before_cursor_execute",observe)
    try:assert chunks.call(did).status_code==413
    finally:event.remove(engine,"before_cursor_execute",observe)
    assert texts==[] and chunks.state(did)==(None,[])


def test_same_run_text_edit_and_same_run_page_count_change_invalidate(chunks):
    did=chunks.create();chunks.call(did)
    with chunks.factory.begin() as s:
        s.execute(update(DocumentPage).where(DocumentPage.document_id==did,DocumentPage.page_number==1).values(text="same run edited text"))
    assert chunks.call(did,"get").json()=={"detail":"chunk_result_stale"}
    first=chunks.call(did).json()
    with chunks.factory.begin() as s:
        s.execute(update(Document).where(Document.id==did).values(parse_page_count=4))
        s.add(DocumentPage(document_id=did,page_number=4,text="last"))
    assert chunks.call(did,"get").json()=={"detail":"chunk_result_stale"}
    assert chunks.call(did).json()["result_version"]!=first["result_version"]
