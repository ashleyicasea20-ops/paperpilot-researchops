"""PDF upload and recovery tests use memory SQLite and private temporary roots."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import hashlib
import json
import os
import subprocess
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import httpx
from pypdf import PdfWriter
import pytest
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.exc import OperationalError

from app.main import app
from app.models import Document, FileCleanupTask, User, Workspace, WorkspaceMember
from app.uploads.config import UploadSettings
from app.uploads.errors import StorageUnavailable
from app.uploads.storage import LocalStorage
from app.services.storage_maintenance import run_maintenance, reconcile_key

@pytest.fixture
def pdf():
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    out = BytesIO(); writer.write(out)
    return out.getvalue()

@pytest.fixture
def uploads(workspace_tenants, workspace_database, auth_client, tmp_path, monkeypatch):
    root = tmp_path / "private-store"; root.mkdir(mode=0o700)
    settings = UploadSettings(storage_root=root, _env_file=None)
    monkeypatch.setattr("app.services.document_uploads.get_upload_settings", lambda: settings)
    def post(data, *, user="A", workspace="A", filename="paper.pdf", mime="application/pdf", **kwargs):
        path = "/api/v1/workspaces/" + str(workspace_tenants.spaces.get(workspace, workspace)) + "/documents"
        headers = {} if user is None else {"Authorization":"Bearer " + workspace_tenants.tokens[user]}
        return auth_client.post(path, files={"file":(filename,data,mime)}, headers=headers, **kwargs)
    return type("Uploads", (), {"post":staticmethod(post), "settings":settings, "root":root, "factory":workspace_database, "tenants":workspace_tenants})()

def all_rows(factory, model):
    with factory() as session:
        return session.execute(select(model.__table__)).mappings().all()


def test_success_uses_real_pdf_probe_public_fields_and_server_metadata(uploads, pdf):
    response = uploads.post(pdf)
    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {"id","workspace_id","uploader_id","original_filename","file_size","sha256","status","created_at","updated_at"}
    assert body["sha256"] == hashlib.sha256(pdf).hexdigest() and body["file_size"] == len(pdf)
    assert body["workspace_id"] == str(uploads.tenants.spaces["A"]) and body["uploader_id"] == str(uploads.tenants.users["A"])
    assert body["status"] == "pending" and body["original_filename"] == "paper.pdf"
    record, = all_rows(uploads.factory, Document)
    assert (uploads.root / (record["storage_key"] + ".pdf")).read_bytes() == pdf
    assert record["storage_key"] not in response.text and str(uploads.root) not in response.text
    assert all_rows(uploads.factory, FileCleanupTask) == []
    assert response.headers["cache-control"] == "no-store"

@pytest.mark.parametrize("user,status", [("A",201),("C",201),("D",201),("E",403),("F",404),("B",404),(None,401)])
def test_role_permissions(uploads, pdf, user, status):
    response = uploads.post(pdf,user=user)
    assert response.status_code == status, response.text
    assert len(all_rows(uploads.factory, Document)) == (status == 201)

@pytest.mark.parametrize("filename", ["../secret.pdf", "a/b.pdf", "C:\\secret.pdf", "\\\\host\\secret.pdf", "NUL.pdf", "paper.txt", "a"*256+".pdf", "evil\x00.pdf"])
def test_malicious_filename_is_rejected(uploads,pdf,filename):
    response=uploads.post(pdf,filename=filename)
    assert response.status_code == 422, response.text
    assert not all_rows(uploads.factory,Document)
    assert not list(uploads.root.glob("*.pdf")) and not list(uploads.root.glob("*.part"))

@pytest.mark.parametrize("kind", ["mime", "fake", "broken", "encrypted", "empty"])
def test_invalid_and_unsupported_pdf_contract(uploads,pdf,kind):
    data=pdf; mime="application/pdf"
    if kind=="mime": mime="text/plain"
    if kind=="fake": data=b"not a PDF"
    if kind=="broken": data=b"%PDF-1.7\ninvalid\n%%EOF"
    if kind=="empty": data=b""
    if kind=="encrypted":
        writer=PdfWriter(); writer.add_blank_page(width=100,height=100); writer.encrypt("synthetic",algorithm="RC4-128")
        out=BytesIO();writer.write(out);data=out.getvalue()
    response=uploads.post(data,mime=mime)
    assert response.status_code == (422 if kind=="empty" else 415),response.text
    assert str(uploads.root) not in response.text
    assert all_rows(uploads.factory,Document)==[]
    assert all_rows(uploads.factory,FileCleanupTask)==[]


def test_duplicate_is_local_and_different_spaces_use_distinct_objects(uploads,pdf):
    first=uploads.post(pdf); second=uploads.post(pdf); other=uploads.post(pdf,user="B",workspace="B")
    assert [first.status_code,second.status_code,other.status_code]==[201,409,201]
    assert second.json()=={"detail":"Document already exists"}
    docs=all_rows(uploads.factory,Document)
    assert len(docs)==2 and len({r["storage_key"] for r in docs})==2
    assert len(list(uploads.root.glob("*.pdf")))==2
    assert all_rows(uploads.factory,FileCleanupTask)==[]


def multipart(pdf, *, filename="paper.pdf", extra=b""):
    return (b'--test-boundary\r\nContent-Disposition: form-data; name="file"; filename="' + filename.encode() +
            b'"\r\nContent-Type: application/pdf\r\n\r\n' + pdf + b'\r\n' + extra + b'--test-boundary--\r\n')


def stream_request(uploads, content, *, length=None, mutate=None, chunk_size=19):
    async def perform():
        async def pieces():
            for offset in range(0,len(content),chunk_size):
                assert uploads.factory.kw["bind"].pool.checkedout()==0
                if offset==0 and mutate:
                    mutate()
                yield content[offset:offset+chunk_size]
        headers={"Authorization":"Bearer "+uploads.tenants.tokens["A"],"Content-Type":"multipart/form-data; boundary=test-boundary"}
        if length is not None: headers["Content-Length"]=length
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://testserver") as client:
            return await client.post("/api/v1/workspaces/"+str(uploads.tenants.spaces["A"])+"/documents",content=pieces(),headers=headers)
    return asyncio.run(perform())

@pytest.mark.parametrize("declared", [None,"1"])
def test_untrusted_or_absent_content_length_and_no_connection_during_stream(uploads,pdf,declared):
    uploads.settings.max_file_bytes=len(pdf)
    response=stream_request(uploads,multipart(pdf),length=declared)
    assert response.status_code==201,response.text

@pytest.mark.parametrize("declared", [None,"1"])
def test_file_limit_enforced_without_trusting_length(uploads,pdf,declared):
    uploads.settings.max_file_bytes=len(pdf)-1
    response=stream_request(uploads,multipart(pdf),length=declared)
    assert response.status_code==413
    assert response.json()=={"detail":"Upload limit exceeded"}
    assert not all_rows(uploads.factory,Document)
    assert not list(uploads.root.glob("*.part"))

@pytest.mark.parametrize("kind", ["two-files","field","wrong-field","headers","incomplete","length","large-body"])
def test_multipart_and_request_limits(uploads,pdf,kind):
    uploads.settings.max_file_bytes=len(pdf)
    extra=b''; data=pdf; length=None
    if kind=="two-files": extra=b'--test-boundary\r\nContent-Disposition: form-data; name="file"; filename="other.pdf"\r\nContent-Type: application/pdf\r\n\r\n'+pdf+b'\r\n'
    if kind=="field": extra=b'--test-boundary\r\nContent-Disposition: form-data; name="uploader_id"\r\n\r\nspoof\r\n'
    body=multipart(data,extra=extra)
    if kind=="wrong-field": body=body.replace(b'name="file"',b'name="storage_key"')
    if kind=="headers": body=body.replace(b'filename="paper.pdf"',b'filename="'+b'x'*17000+b'.pdf"')
    if kind=="incomplete": body=body[:-25]
    if kind=="length": length=str(uploads.settings.max_request_bytes+1)
    if kind=="large-body": body=b'x'*(uploads.settings.max_request_bytes+1)
    response=stream_request(uploads,body,length=length,chunk_size=len(body))
    assert response.status_code==(413 if kind in {"headers","length","large-body"} else 422),response.text
    assert not all_rows(uploads.factory,Document)

@pytest.mark.parametrize("change,status", [("disabled",401),("revoked",404),("viewer",403),("workspace",404)])
def test_final_transaction_rechecks_state_after_stream(uploads,pdf,change,status):
    # Use editor D so membership removal is distinct from immutable ownership.
    import app.services.document_uploads as service
    authorize=service.authorize_upload
    def authorize_then_change(subject, workspace_id):
        authorize(subject, workspace_id)
        with uploads.factory.begin() as session:
            if change=="disabled": session.execute(update(User).where(User.id==subject).values(is_active=False))
            if change=="revoked": session.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id==workspace_id,WorkspaceMember.user_id==subject))
            if change=="viewer": session.execute(update(WorkspaceMember).where(WorkspaceMember.workspace_id==workspace_id,WorkspaceMember.user_id==subject).values(role="viewer"))
            if change=="workspace": session.execute(delete(Workspace).where(Workspace.id==workspace_id))
    original=service.authorize_upload
    service.authorize_upload=authorize_then_change
    try: response=uploads.post(pdf,user="D")
    finally: service.authorize_upload=original
    assert response.status_code==status,response.text
    assert not all_rows(uploads.factory,Document)
    assert not list(uploads.root.glob("*.pdf"))


def test_same_space_competing_uploads_use_constraint_and_clean_loser(uploads,pdf,monkeypatch):
    from app.services import document_uploads
    commit=document_uploads.commit_document
    barrier=Barrier(2)
    def together(*args):
        barrier.wait(timeout=10)
        return commit(*args)
    monkeypatch.setattr(document_uploads,"commit_document",together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:uploads.post(pdf),range(2)))
    assert sorted(r.status_code for r in results)==[201,409]
    assert len(all_rows(uploads.factory,Document))==1
    assert len(list(uploads.root.glob("*.pdf")))==1
    assert not all_rows(uploads.factory,FileCleanupTask)


def test_workspace_delete_outbox_survives_cascade_then_cleans_only_owned_objects(uploads,pdf,workspace_api):
    assert uploads.post(pdf).status_code==201
    assert uploads.post(pdf,user="B",workspace="B").status_code==201
    before=all_rows(uploads.factory,Document)
    deleted=next(r for r in before if r['workspace_id']==uploads.tenants.spaces['A'])
    kept=next(r for r in before if r['workspace_id']==uploads.tenants.spaces['B'])
    response=workspace_api("DELETE",workspace="A")
    assert response.status_code==204
    task,=all_rows(uploads.factory,FileCleanupTask)
    assert task['storage_key']==deleted['storage_key']
    assert len(list(uploads.root.glob("*.pdf")))==2
    result=run_maintenance(uploads.settings)
    assert result['counts']=={'deleted':1,'referenced':1}
    assert not (uploads.root/(deleted['storage_key']+'.pdf')).exists()
    assert (uploads.root/(kept['storage_key']+'.pdf')).read_bytes()==pdf
    assert not all_rows(uploads.factory,FileCleanupTask)


def test_workspace_delete_rollback_retains_reference_and_object(uploads,pdf,workspace_api):
    assert uploads.post(pdf).status_code==201
    before=all_rows(uploads.factory,Document)
    with uploads.factory.kw['bind'].begin() as connection:
        connection.exec_driver_sql("CREATE TRIGGER block_delete BEFORE DELETE ON documents BEGIN SELECT RAISE(ABORT, 'synthetic-fault'); END")
    response=workspace_api('DELETE',workspace='A')
    assert response.status_code==500
    assert all_rows(uploads.factory,Document)==before
    assert not all_rows(uploads.factory,FileCleanupTask)
    assert run_maintenance(uploads.settings)['counts']=={'referenced':1}
    assert len(list(uploads.root.glob('*.pdf')))==1


@pytest.mark.parametrize('applied',[True,False])
def test_unknown_commit_preserves_object_until_reference_is_resolved(uploads,pdf,monkeypatch,applied):
    factory=uploads.factory
    @event.listens_for(factory,'before_flush')
    def mark(session,*_):
        if any(isinstance(row,Document) for row in session.new):session.info['document-write']=True
    if applied:
        @event.listens_for(factory,'after_commit')
        def fail(session):
            if session.info.get('document-write'):raise RuntimeError('synthetic-after-commit-private')
    else:
        commit=factory.class_.commit
        def fail(self):
            if self.info.get('document-write'):raise OperationalError(None,None,RuntimeError('synthetic-commit-private'))
            return commit(self)
        monkeypatch.setattr(factory.class_,'commit',fail)
    response=uploads.post(pdf)
    assert response.status_code==503,response.text
    assert response.json()=={'detail':'Document commit outcome is unknown; reconcile before retrying'}
    assert len(list(uploads.root.glob('*.pdf')))==1
    assert len(all_rows(factory,Document))==int(applied)
    result=run_maintenance(uploads.settings)
    assert result['counts']=={'referenced' if applied else 'deleted':1}
    assert len(list(uploads.root.glob('*.pdf')))==int(applied)
    assert not all_rows(factory,FileCleanupTask)

@pytest.mark.parametrize('where',['intent','flush','publish','write','start','seal'])
def test_known_faults_do_not_leak_and_candidates_are_recoverable(uploads,pdf,monkeypatch,caplog,where):
    from app.services import document_uploads
    from app.uploads.storage import UploadLease
    marker='synthetic-private-path-and-driver-fault'
    if where=='intent':monkeypatch.setattr(document_uploads,'create_intent',Mock(side_effect=RuntimeError(marker)))
    if where=='flush':
        @event.listens_for(uploads.factory,'before_flush')
        def fail(session,*_):
            if any(isinstance(row,Document) for row in session.new):raise RuntimeError(marker)
    if where in {'publish','write','start','seal'}:monkeypatch.setattr(UploadLease,where,Mock(side_effect=StorageUnavailable()))
    response=uploads.post(pdf)
    assert response.status_code in {500,503}
    assert marker not in response.text+caplog.text
    assert not all_rows(uploads.factory,Document)
    assert not list(uploads.root.glob('*.pdf'))
    assert not list(uploads.root.glob('*.part'))

@pytest.mark.parametrize('phase',['lease','part','published'])
def test_reconciliation_recovers_process_interruption_and_orphan_objects(uploads,pdf,phase):
    from app.services.document_uploads import create_intent
    with LocalStorage(uploads.settings) as store:
        lease=store.begin();key=lease.key
        if phase!='lease':
            create_intent(key);lease.start();lease.write(pdf);lease.seal()
        if phase=='published':lease.publish()
        lease.close() # Simulates process death releasing OS locks, without cleanup.
    result=run_maintenance(uploads.settings)
    assert result['counts']=={'deleted':1}
    assert not all_rows(uploads.factory,FileCleanupTask)
    assert list(uploads.root.iterdir())==[uploads.root/'.gate']


def test_active_upload_is_never_reconciled_and_quota_is_shared(uploads,pdf):
    uploads.settings.max_active_uploads=1
    with LocalStorage(uploads.settings) as store:
        lease=store.begin()
        try:
            lease.start();lease.write(pdf)
            assert reconcile_key(uploads.settings,lease.key)=='busy'
            assert uploads.post(pdf).status_code==503
            assert (uploads.root/(lease.key+'.part')).read_bytes()==pdf
        finally:lease.close()
    assert run_maintenance(uploads.settings)['counts']=={'deleted':1}

@pytest.mark.parametrize('quota',['bytes','objects'])
def test_persistent_storage_limits_bound_orphan_and_live_usage(uploads,pdf,quota):
    uploads.settings.max_file_bytes=len(pdf)
    if quota=='bytes':uploads.settings.max_total_bytes=len(pdf)
    else:uploads.settings.max_objects=1
    assert uploads.post(pdf).status_code==201
    assert uploads.post(pdf,user='B',workspace='B').status_code==503
    assert len(list(uploads.root.glob('*.pdf')))==1
    assert not list(uploads.root.glob('*.part'))


def test_failed_cleanup_remains_durable_and_retries(uploads,pdf,workspace_api,monkeypatch):
    assert uploads.post(pdf).status_code==201
    assert workspace_api('DELETE',workspace='A').status_code==204
    remove=LocalStorage.remove_objects
    monkeypatch.setattr(LocalStorage,'remove_objects',Mock(side_effect=OSError('synthetic-private-delete-path')))
    assert run_maintenance(uploads.settings)['counts']=={'deferred':1}
    task,=all_rows(uploads.factory,FileCleanupTask)
    assert task['attempts']==1 and task['last_error']=='storage_error'
    assert len(list(uploads.root.glob('*.pdf')))==1
    monkeypatch.setattr(LocalStorage,'remove_objects',remove)
    assert run_maintenance(uploads.settings)['counts']=={'deleted':1}
    assert not all_rows(uploads.factory,FileCleanupTask)


def test_referenced_missing_object_is_reported_without_deleting_metadata(uploads,pdf):
    assert uploads.post(pdf).status_code==201
    file,=uploads.root.glob('*.pdf');file.unlink()
    assert run_maintenance(uploads.settings)['counts']=={'referenced_missing':1}
    assert len(all_rows(uploads.factory,Document))==1
    task,=all_rows(uploads.factory,FileCleanupTask)
    assert task['last_error']=='referenced_missing'


def test_maintenance_cursor_reaches_later_keys_and_legacy_keys_are_not_paths(uploads):
    with uploads.factory.begin() as session:
        session.add(FileCleanupTask(storage_key='../outside.pdf'))
    result=run_maintenance(uploads.settings,limit=1)
    assert result['counts']=={'invalid_key':1}
    task,=all_rows(uploads.factory,FileCleanupTask)
    assert task['storage_key']=='../outside.pdf'
    keys=[]
    with LocalStorage(uploads.settings) as store:
        for _ in range(3):
            lease=store.begin();keys.append(lease.key);lease.close()
    cursor=None;seen=0
    while True:
        result=run_maintenance(uploads.settings,limit=1,after_key=cursor)
        seen+=result['counts'].get('deleted',0)
        cursor=result['next_cursor']
        if cursor is None:break
    assert seen==3


def test_no_overwrite_and_reparse_ancestor_or_hardlink_escape(uploads,pdf,monkeypatch,tmp_path):
    outside=tmp_path/'outside.pdf';outside.write_bytes(b'synthetic-outside')
    with LocalStorage(uploads.settings) as store:
        lease=store.begin()
        try:
            lease.start();lease.write(pdf);lease.seal()
            os.link(outside,uploads.root/(lease.key+'.pdf'))
            with pytest.raises(StorageUnavailable):lease.publish()
            assert outside.read_bytes()==b'synthetic-outside'
        finally:lease.close()
    # A directory junction is available without Windows symlink privilege.
    target=tmp_path/'external-directory';target.mkdir()
    junction=tmp_path/'junction'
    if os.name=='nt':
        result=subprocess.run(['cmd','/c','mklink','/J',str(junction),str(target)],capture_output=True)
        assert result.returncode==0
    else:junction.symlink_to(target,target_is_directory=True)
    settings=UploadSettings(storage_root=junction,_env_file=None)
    with pytest.raises(StorageUnavailable):
        with LocalStorage(settings):pass
    assert list(target.iterdir())==[]


def test_storage_settings_do_not_break_health_or_authentication(uploads,pdf,monkeypatch):
    from app.uploads.config import get_upload_settings
    monkeypatch.setenv('PAPERPILOT_UPLOAD_STORAGE_ROOT','relative-invalid')
    get_upload_settings.cache_clear()
    assert app is not None
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as c:
            assert (await c.get('/api/v1/health')).status_code==200
            assert (await c.get('/api/v1/auth/me',headers={'Authorization':'Bearer '+uploads.tenants.tokens['A']})).status_code==200
    asyncio.run(check())
    with pytest.raises(StorageUnavailable):get_upload_settings()
    get_upload_settings.cache_clear()


def test_request_interruption_is_recoverable(uploads,pdf):
    from starlette.requests import ClientDisconnect
    async def perform():
        async def pieces():
            yield multipart(pdf)[:150]
            raise ClientDisconnect()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as c:
            return await c.post('/api/v1/workspaces/'+str(uploads.tenants.spaces['A'])+'/documents',content=pieces(),headers={'Authorization':'Bearer '+uploads.tenants.tokens['A'],'Content-Type':'multipart/form-data; boundary=test-boundary'})
    assert asyncio.run(perform()).status_code==422
    assert not all_rows(uploads.factory,Document)
    assert not list(uploads.root.glob('*.part'))


def test_pdf_page_and_worker_time_limits(uploads,pdf,monkeypatch):
    writer=PdfWriter();writer.add_blank_page(width=100,height=100);writer.add_blank_page(width=100,height=100)
    out=BytesIO();writer.write(out)
    uploads.settings.pdf_max_pages=1
    assert uploads.post(out.getvalue()).status_code==415
    from app.uploads.pdf_validation import validate_pdf
    from app.uploads.errors import InvalidPdf
    fake=Mock()
    fake.__enter__=Mock(return_value=fake);fake.__exit__=Mock(return_value=False)
    fake.wait.side_effect=[subprocess.TimeoutExpired('synthetic',1),0]
    monkeypatch.setattr('app.uploads.pdf_validation._start_probe',Mock(return_value=fake))
    with LocalStorage(uploads.settings) as store:
        lease=store.begin()
        try:
            lease.start();lease.write(pdf);lease.seal()
            with pytest.raises(InvalidPdf):validate_pdf(lease.fd,uploads.settings)
            fake.kill.assert_called_once_with()
        finally:lease.close()
    run_maintenance(uploads.settings)


def test_db_outage_during_recovery_never_deletes_unknown_reference(uploads,pdf,monkeypatch):
    assert uploads.post(pdf).status_code==201
    from app.services import storage_maintenance as maintenance
    record,=all_rows(uploads.factory,Document)
    write=maintenance.workspace_write_session
    monkeypatch.setattr(maintenance,'workspace_write_session',Mock(side_effect=RuntimeError('synthetic-db-outage')))
    assert reconcile_key(uploads.settings,record['storage_key'])=='deferred'
    assert (uploads.root/(record['storage_key']+'.pdf')).read_bytes()==pdf
    monkeypatch.setattr(maintenance,'workspace_write_session',write)
    assert reconcile_key(uploads.settings,record['storage_key'])=='referenced'



def test_existing_database_object_identifier_is_never_reused(uploads,pdf,monkeypatch):
    assert uploads.post(pdf).status_code==201
    row,=all_rows(uploads.factory,Document)
    key=row['storage_key']
    # Simulate a missing old object/journal; the database still owns this key.
    (uploads.root/(key+'.pdf')).unlink();(uploads.root/(key+'.lease')).unlink()
    monkeypatch.setattr('app.uploads.storage.uuid4',lambda:type('Fixed',(),{'hex':key})())
    assert uploads.post(pdf,user='B',workspace='B').status_code==503
    assert all_rows(uploads.factory,Document)==[row]
    assert not (uploads.root/(key+'.pdf')).exists()


def test_reconcile_orphan_object_without_task_rebuilds_durable_candidate(uploads,pdf):
    with LocalStorage(uploads.settings) as store:
        lease=store.begin()
        lease.start();lease.write(pdf);lease.seal();lease.publish();lease.close()
    assert not all_rows(uploads.factory,FileCleanupTask)
    assert run_maintenance(uploads.settings)['counts']=={'deleted':1}
    assert not list(uploads.root.glob('*.pdf'))



def test_actual_process_lease_blocks_cleanup_and_process_death_is_recovered(uploads,pdf):
    import sys
    from app.services.document_uploads import create_intent
    with LocalStorage(uploads.settings) as storage:
        lease=storage.begin();key=lease.key
        create_intent(key);lease.close()
    code="""
import os,sys
sys.path[:0]=sys.argv[4:6]
from pathlib import Path
from app.uploads.config import UploadSettings
from app.uploads.storage import LocalStorage
settings=UploadSettings(storage_root=Path(sys.argv[1]),_env_file=None)
with LocalStorage(settings) as storage:
    with storage.lease(sys.argv[2]):
        fd=storage.tree.open(sys.argv[2]+'.part',new=True)
        os.write(fd,bytes.fromhex(sys.argv[3]));os.fsync(fd)
        print('READY',flush=True)
        sys.stdin.buffer.read(1)
"""
    options={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}
    import sysconfig
    interpreter=getattr(sys,'_base_executable',None) or sys.executable
    process=subprocess.Popen([interpreter,'-I','-S','-B','-c',code,str(uploads.root),key,pdf.hex(),sysconfig.get_path('purelib'),str(Path(__file__).resolve().parents[1])],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,**options)
    with ThreadPoolExecutor(max_workers=1) as reader:
        try:
            assert reader.submit(process.stdout.readline).result(timeout=10).strip()==b'READY'
            assert reconcile_key(uploads.settings,key)=='busy'
            assert (uploads.root/(key+'.part')).exists()
            process.kill();process.wait(timeout=5)
        finally:
            if process.poll() is None:process.kill();process.wait(timeout=5)
            process.stdin.close();process.stdout.close();process.stderr.close()
    assert run_maintenance(uploads.settings)['counts']=={'deleted':1}
    assert not (uploads.root/(key+'.part')).exists()
    assert not all_rows(uploads.factory,FileCleanupTask)



@pytest.mark.parametrize('length,status',[('+1',422),('-1',422),('invalid',422),('0'*5000+'1',413)])
def test_malformed_or_unbounded_length_field_is_safe(uploads,pdf,length,status):
    response=stream_request(uploads,multipart(pdf),length=length)
    assert response.status_code==status,response.text
    assert not all_rows(uploads.factory,Document)
    assert not all_rows(uploads.factory,FileCleanupTask)
