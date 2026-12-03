"""ASGI contracts, transaction boundaries and actual descriptor streaming."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4
import os

import pytest
from sqlalchemy import delete, event, select, update
from sqlalchemy.exc import OperationalError
from app.main import app
from app.models import Document, DocumentPage, FileCleanupTask, User, WorkspaceMember
from app.services import document_library as library
from app.services import document_parsing
from app.services.storage_maintenance import run_maintenance
from app.uploads.storage import LocalStorage
from tests.test_document_parsing import parsing, text_pdf
from tests.test_pdf_uploads import uploads, pdf, all_rows


@pytest.fixture
def shelf(parsing,uploads,auth_client,monkeypatch):
    monkeypatch.setattr(library,"get_upload_settings",lambda:uploads.settings)
    def call(method,document_id=None,*,user="A",workspace="A",suffix="",**kwargs):
        path="/api/v1/workspaces/"+str(uploads.tenants.spaces[workspace])+"/documents"
        if document_id is not None:path+="/"+str(document_id)
        path+=suffix
        headers={} if user is None else {"Authorization":"Bearer "+uploads.tenants.tokens[user]}
        return getattr(auth_client,method.lower())(path,headers=headers,**kwargs)
    return type("Shelf",(),{"call":staticmethod(call),"create":staticmethod(parsing.create),"parse":staticmethod(parsing.call)})()


@pytest.mark.parametrize("operation",["list","detail","download","delete"])
@pytest.mark.parametrize("user",["A","C","D","E","B","F",None])
def test_formal_role_matrix(shelf,user,operation):
    did=shelf.create()
    expected=401 if user is None else 404 if user in ("B","F") else 403 if operation=="delete" and user in ("D","E") else 204 if operation=="delete" else 200
    method="DELETE" if operation=="delete" else "GET"
    response=shelf.call(method,None if operation=="list" else did,user=user,suffix="/download" if operation=="download" else "")
    assert response.status_code==expected,response.text if response.status_code!=200 else ""


@pytest.mark.parametrize("suffix,method",[("","GET"),("/download","GET"),("","DELETE")])
def test_cross_workspace_and_missing_objects_share_contract(shelf,suffix,method):
    did=shelf.create()
    responses=[shelf.call(method,did,user="B",workspace="B",suffix=suffix),shelf.call(method,uuid4(),suffix=suffix)]
    assert all(r.status_code==404 and r.json()=={"detail":"Workspace not found"} for r in responses)


@pytest.mark.parametrize("operation",["list","detail","download","delete"])
def test_disabled_account_and_invalid_jwt(shelf,uploads,auth_client,operation):
    did=shelf.create()
    with uploads.factory.begin() as session:
        session.execute(update(User).where(User.id==uploads.tenants.users["D"]).values(is_active=False))
    method="DELETE" if operation=="delete" else "GET"
    target=None if operation=="list" else did
    suffix="/download" if operation=="download" else ""
    assert shelf.call(method,target,user="D",suffix=suffix).status_code==401
    path="/api/v1/workspaces/"+str(uploads.tenants.spaces["A"])+"/documents"+("/"+did if target else "")+suffix
    assert getattr(auth_client,method.lower())(path,headers={"Authorization":"Bearer invalid"}).status_code==401


def test_list_stable_ties_pagination_four_states_and_public_dtos(shelf,uploads):
    ids=[shelf.create(text_pdf([("Paper "+str(i)).encode()])) for i in range(4)]
    states=["pending","processing","ready","failed"]
    with uploads.factory.begin() as session:
        for did,state in zip(ids,states):
            session.execute(update(Document).where(Document.id==UUID(did)).values(status=state,created_at=datetime(2026,1,1,tzinfo=timezone.utc)))
    pages=[shelf.call("GET",params={"limit":2,"offset":n}).json() for n in (0,2,4)]
    found=[item for page in pages for item in page["items"]]
    assert [item["id"] for item in found]==sorted(ids,reverse=True)
    assert {item["status"] for item in found}==set(states)
    assert [p["has_more"] for p in pages]==[True,False,False]
    assert all(p["total"]==4 for p in pages)
    for item in found:
        assert set(item)==set(library.PUBLIC)
        body=shelf.call("GET",item["id"]).json()
        assert body["status"]==item["status"] and "text" not in body
        assert not {"storage_key","parse_run_id","pages"} & set(body)


@pytest.mark.parametrize("params",[{"limit":0},{"limit":101},{"offset":-1},{"offset":100001},{"limit":"x"}])
def test_pagination_bounds_redacted(shelf,params):
    response=shelf.call("GET",params=params)
    assert response.status_code==422 and response.json()=={"detail":"Invalid document input"}


def assert_unleased(uploads,key):
    with LocalStorage(uploads.settings) as store:
        with store.lease(key):pass
    file=uploads.root/(key+".pdf")
    held=file.with_suffix(".held")
    file.rename(held);held.rename(file)


def test_chinese_attachment_safe_headers_and_original_bytes(shelf,uploads,pdf):
    response=uploads.post(pdf,filename="\u7814\u7a76\u8bba\u6587.pdf")
    did=response.json()["id"]
    download=shelf.call("GET",did,suffix="/download")
    assert download.status_code==200 and download.content==pdf
    assert download.headers["content-type"]=="application/pdf"
    assert download.headers["cache-control"]=="private, no-store"
    assert "filename*=UTF-8''%E7%A0%94" in download.headers["content-disposition"]
    assert download.headers["x-content-type-options"]=="nosniff"
    row,=all_rows(uploads.factory,Document)
    assert row["storage_key"] not in str(download.headers) and str(uploads.root) not in str(download.headers)
    assert_unleased(uploads,row["storage_key"])


def test_legacy_filename_cannot_inject_headers(shelf,uploads):
    did=shelf.create()
    with uploads.factory.begin() as session:
        session.execute(update(Document).values(original_filename='bad"\r\nX-Injected: yes.pdf'))
    response=shelf.call("GET",did,suffix="/download")
    assert response.status_code==200
    assert "x-injected" not in response.headers and "%0D%0A" in response.headers["content-disposition"]


@pytest.mark.parametrize("fault",["missing","hardlink"])
def test_missing_or_unsafe_file_fixed_error_keeps_metadata(shelf,uploads,tmp_path,fault):
    did=shelf.create();row,=all_rows(uploads.factory,Document)
    file=uploads.root/(row["storage_key"]+".pdf")
    if fault=="missing":file.unlink()
    else:os.link(file,tmp_path/"outside.pdf")
    response=shelf.call("GET",did,suffix="/download")
    assert response.status_code==503 and response.json()=={"detail":"Document file is unavailable"}
    assert len(all_rows(uploads.factory,Document))==1
    with LocalStorage(uploads.settings) as store:
        with store.lease(row["storage_key"]):pass


@pytest.mark.parametrize("change,status",[("disabled",401),("revoked",404),("deleted",404)])
def test_download_rechecks_after_lease_before_open(shelf,uploads,monkeypatch,change,status):
    did=shelf.create();row,=all_rows(uploads.factory,Document)
    def settings():
        with uploads.factory.begin() as session:
            if change=="disabled":session.execute(update(User).where(User.id==uploads.tenants.users["D"]).values(is_active=False))
            elif change=="revoked":session.execute(delete(WorkspaceMember).where(WorkspaceMember.user_id==uploads.tenants.users["D"]))
            else:session.execute(delete(Document).where(Document.id==UUID(did)))
        return uploads.settings
    monkeypatch.setattr(library,"get_upload_settings",settings)
    response=shelf.call("GET",did,user="D",suffix="/download")
    assert response.status_code==status
    assert_unleased(uploads,row["storage_key"])


def scope_for(uploads,did,spec="2.4"):
    path="/api/v1/workspaces/"+str(uploads.tenants.spaces["A"])+"/documents/"+did+"/download"
    return {"type":"http","asgi":{"version":"3.0","spec_version":spec},"http_version":"1.1","method":"GET",
        "scheme":"http","path":path,"raw_path":path.encode(),"query_string":b"","root_path":"",
        "headers":[(b"authorization",("Bearer "+uploads.tenants.tokens["A"]).encode())],
        "server":("testserver",80),"client":("127.0.0.1",12345)}


@pytest.mark.parametrize("failure",["headers","body","cancel","disconnect"])
def test_stream_send_failure_cancel_disconnect_release_all_handles(shelf,uploads,failure):
    did=shelf.create();row,=all_rows(uploads.factory,Document)
    async def exercise():
        started=asyncio.Event();disconnect=asyncio.Event();hold=asyncio.Event()
        async def receive():
            await disconnect.wait()
            return {"type":"http.disconnect"}
        async def send(message):
            if message["type"]=="http.response.start" and failure=="headers":raise OSError("synthetic-send-private")
            if message["type"]=="http.response.body" and message.get("body"):
                assert uploads.factory.kw["bind"].pool.checkedout()==0
                started.set()
                if failure=="body":raise OSError("synthetic-send-private")
                await hold.wait()
        task=asyncio.create_task(app(scope_for(uploads,did,"2.3" if failure=="disconnect" else "2.4"),receive,send))
        if failure in ("headers","body"):
            with pytest.raises((RuntimeError,OSError)):await task
        else:
            await asyncio.wait_for(started.wait(),5)
            if failure=="cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):await task
            else:
                disconnect.set()
                await asyncio.wait_for(task,5)
    asyncio.run(exercise())
    assert_unleased(uploads,row["storage_key"])
    assert len(all_rows(uploads.factory,Document))==1


def test_admitted_download_survives_delete_new_requests_denied_cleanup_waits(shelf,uploads):
    data=text_pdf([b"Live original text",None])
    did=shelf.create(data)
    assert shelf.parse(did).json()["status"]=="ready"
    row,=all_rows(uploads.factory,Document)
    async def exercise():
        started,release=asyncio.Event(),asyncio.Event()
        bodies=[]
        async def receive():await asyncio.Event().wait()
        async def send(message):
            if message["type"]=="http.response.body" and message.get("body"):
                assert uploads.factory.kw["bind"].pool.checkedout()==0
                bodies.append(message["body"]);started.set();await release.wait()
        task=asyncio.create_task(app(scope_for(uploads,did),receive,send))
        await asyncio.wait_for(started.wait(),5)
        def delete_and_check():
            assert shelf.call("DELETE",did).status_code==204
            assert shelf.call("GET",did,suffix="/download").status_code==404
            assert run_maintenance(uploads.settings)["counts"]=={"busy":1}
            assert all_rows(uploads.factory,DocumentPage)==[]
        try:await asyncio.to_thread(delete_and_check)
        finally:release.set()
        await asyncio.wait_for(task,5)
        assert b"".join(bodies)==data
    asyncio.run(exercise())
    assert run_maintenance(uploads.settings)["counts"]=={"deleted":1}
    assert not (uploads.root/(row["storage_key"]+".pdf")).exists()


def test_delete_rollback_queue_and_pages_are_atomic_without_storage_config(shelf,uploads,monkeypatch):
    did=shelf.create();assert shelf.parse(did).json()["status"]=="ready"
    unused=Mock(side_effect=AssertionError("Delete must not load storage"))
    monkeypatch.setattr(library,"get_upload_settings",unused)
    engine=uploads.factory.kw["bind"]
    with engine.begin() as c:c.exec_driver_sql("CREATE TRIGGER reject_delete BEFORE DELETE ON documents BEGIN SELECT RAISE(ABORT,'synthetic-private'); END")
    response=shelf.call("DELETE",did)
    assert response.status_code==500 and response.json()=={"detail":"Document request failed"}
    assert len(all_rows(uploads.factory,DocumentPage))==3 and all_rows(uploads.factory,FileCleanupTask)==[]
    with engine.begin() as c:c.exec_driver_sql("DROP TRIGGER reject_delete")
    assert shelf.call("DELETE",did).status_code==204
    assert all_rows(uploads.factory,DocumentPage)==[] and len(all_rows(uploads.factory,FileCleanupTask))==1
    assert shelf.call("DELETE",did).status_code==404
    unused.assert_not_called()


@pytest.mark.parametrize("applied",[False,True])
def test_delete_unknown_commit_no_compensation_and_actual_state_wins(shelf,uploads,monkeypatch,applied):
    did=shelf.create();assert shelf.parse(did).json()["status"]=="ready"
    factory=uploads.factory;original=factory.class_.commit
    def after(_):raise RuntimeError("synthetic-private-after-commit")
    def before(_):raise OperationalError(None,None,RuntimeError("synthetic-private-commit"))
    try:
        if applied:event.listen(factory,"after_commit",after)
        else:monkeypatch.setattr(factory.class_,"commit",before)
        response=shelf.call("DELETE",did)
        assert response.status_code==503 and response.json()=={"detail":"Document delete commit outcome is unknown; read status before retrying"}
    finally:
        if applied:event.remove(factory,"after_commit",after)
        else:monkeypatch.setattr(factory.class_,"commit",original)
    assert len(all_rows(factory,Document))==int(not applied)
    assert len(all_rows(factory,DocumentPage))==3*int(not applied)
    assert len(all_rows(factory,FileCleanupTask))==int(applied)
    assert len(list(uploads.root.glob("*.pdf")))==1
    assert shelf.call("GET",did).status_code==(404 if applied else 200)
    if not applied:assert shelf.call("DELETE",did).status_code==204
    assert run_maintenance(uploads.settings)["counts"]=={"deleted":1}


def test_delete_during_real_parse_cannot_resurrect_pages(shelf,uploads,monkeypatch):
    did=shelf.create()
    extract=document_parsing.extract_pdf
    def competing(*args):
        result=extract(*args)
        assert shelf.call("DELETE",did,user="C").status_code==204
        assert run_maintenance(uploads.settings)["counts"]=={"busy":1}
        return result
    monkeypatch.setattr(document_parsing,"extract_pdf",competing)
    assert shelf.parse(did,user="D").status_code==404
    assert all_rows(uploads.factory,Document)==all_rows(uploads.factory,DocumentPage)==[]
    assert run_maintenance(uploads.settings)["counts"]=={"deleted":1}



def test_lists_never_cross_workspace(shelf,uploads,pdf):
    first=shelf.create()
    second=uploads.post(pdf,user="B",workspace="B").json()["id"]
    assert [r["id"] for r in shelf.call("GET").json()["items"]]==[first]
    assert [r["id"] for r in shelf.call("GET",user="B",workspace="B").json()["items"]]==[second]


def test_details_show_no_text_and_failed_metadata_without_pages(shelf,uploads,parsing):
    did=shelf.create(text_pdf([None,None]))
    assert shelf.parse(did).json()["status"]=="ready"
    body=shelf.call("GET",did).json()
    assert body["page_count"]==2 and body["has_text"] is False and body["ocr_recommended"] is True
    assert body["text_outcome"]=="no_text" and "pages" not in body
    failed=shelf.create(text_pdf([b"a",b"b",b"c"]))
    parsing.settings.max_pages=1
    assert shelf.parse(failed).json()["status"]=="failed"
    body=shelf.call("GET",failed).json()
    assert body["error_code"]=="page_limit" and body["text_outcome"]=="unavailable"


def test_cancellation_during_preparation_cannot_leak_late_registered_handles(shelf,uploads,monkeypatch):
    from threading import Event
    did=shelf.create();row,=all_rows(uploads.factory,Document)
    entered,release,finished=Event(),Event(),Event()
    original=library.download_document
    def delayed(*args,**kwargs):
        entered.set()
        assert release.wait(5)
        try:return original(*args,**kwargs)
        finally:finished.set()
    monkeypatch.setattr(library,"download_document",delayed)
    async def exercise():
        async def receive():await asyncio.Event().wait()
        async def send(_):pass
        task=asyncio.create_task(app(scope_for(uploads,did),receive,send))
        assert await asyncio.to_thread(entered.wait,5)
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):await task
        finally:release.set()
        assert await asyncio.to_thread(finished.wait,5)
    asyncio.run(exercise())
    assert_unleased(uploads,row["storage_key"])


def test_download_rejects_active_object_without_stealing_lease(shelf,uploads):
    did=shelf.create();row,=all_rows(uploads.factory,Document)
    with LocalStorage(uploads.settings) as store:
        with store.lease(row["storage_key"]):
            response=shelf.call("GET",did,suffix="/download")
            assert response.status_code==409 and response.json()=={"detail":"Document file is busy; retry later"}
    assert shelf.call("GET",did,suffix="/download").status_code==200
