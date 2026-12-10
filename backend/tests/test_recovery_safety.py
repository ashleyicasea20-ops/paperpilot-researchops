"""Targeted recovery and exact operations identity behavior; no supplier access."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import signal
import sys
from types import SimpleNamespace
from datetime import datetime,timezone,timedelta
import pytest
from sqlalchemy import select
from tests.test_backup_restore import backup,manage,HOST
from tests.test_admission import db
from tests.recovery_helpers import operation_config,initialized
from app.core.recovery import RecoveryStore,RecoveryBlocked,require_business,require_models,registration_mode
from app.admission import service as admission
from app.admission.models import ModelCall,Counter
from app.admission.providers import charged,require_attempt
from app.admission.config import policy,AdmissionError
from operation_lock import project_lock


@pytest.mark.parametrize('argv,valid',[
    (['--project','paperpilot-one'],True),
    (['--project=paperpilot-one'],True),
    (['--project','paperpilot-one','--project','paperpilot-one'],False),
    (['--project','paperpilot-one','--project=paperpilot-other'],False),
    ([],False),(['--project','bad/project'],False),
    (['--pro','paperpilot-one'],False),
])
def test_parse_once_and_exact_lock_compose_identity(tmp_path,monkeypatch,argv,valid):
    monkeypatch.setattr(manage,'ROOT',tmp_path);locks=[];commands=[];parsed=[]
    original=manage.parse_args
    def parse(args):parsed.append(1);return original(args)
    monkeypatch.setattr(manage,'parse_args',parse)
    from contextlib import contextmanager
    @contextmanager
    def lock(root,project,mode):locks.append((root,project,mode));yield
    monkeypatch.setattr(manage,'project_lock',lock)
    monkeypatch.setattr(manage.subprocess,'check_output',lambda *a,**kw:json.dumps(operation_config(tmp_path,'paperpilot-one')).encode())
    monkeypatch.setattr(manage.subprocess,'run',lambda args,**kw:commands.append(args))
    args=['status','--env-file',str(tmp_path/'cfg'),*argv]
    if not valid:
        with pytest.raises(SystemExit):manage.main(args)
        assert locks==[] and commands==[]
    else:
        manage.main(args)
        assert locks==[(tmp_path,'paperpilot-one','all')]
        assert len(commands)==1 and commands[0][commands[0].index('--project-name')+1]==locks[0][1]
    assert parsed==[1]


def test_config_project_or_recovery_binding_mismatch_stops_execution(tmp_path,monkeypatch):
    monkeypatch.setattr(manage,'ROOT',tmp_path);commands=[]
    for change in ('name','deployment_id','mount'):
        cfg=operation_config(tmp_path,'paperpilot-one')
        if change=='name':cfg['name']='paperpilot-other'
        if change=='deployment_id':cfg['services']['backend']['environment']['PAPERPILOT_DEPLOYMENT_ID']='f'*64
        if change=='mount':cfg['services']['backend']['volumes'][0]['source']=str(tmp_path/'wrong')
        monkeypatch.setattr(manage.subprocess,'check_output',lambda *a,**kw:json.dumps(cfg).encode())
        monkeypatch.setattr(manage.subprocess,'run',lambda args,**kw:commands.append(args))
        with pytest.raises(RuntimeError):manage.main(['status','--project','paperpilot-one','--env-file','cfg'])
    assert commands==[]


def test_real_process_operation_lock_modes_identity_and_death_release(tmp_path):
    code="import sys,os;sys.path.insert(0,sys.argv[1]);from pathlib import Path;from operation_lock import project_lock;\nwith project_lock(Path(sys.argv[2]),sys.argv[3],sys.argv[4]):\n print('LOCKED '+str(os.getpid()),flush=True);sys.stdin.read()"
    child=subprocess.Popen([sys.executable,'-c',code,str(HOST),str(tmp_path),'paperpilot-one','production'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        marker=child.stdout.readline().strip().split();assert marker[0]=='LOCKED';owner_pid=int(marker[1])
        with pytest.raises(RuntimeError):
            with project_lock(tmp_path,'paperpilot-one','acceptance'):pass
        with project_lock(tmp_path,'paperpilot-other','production'):pass
        # Windows venv python.exe can be a launcher; kill the actual lock owner.
        os.kill(owner_pid,signal.SIGTERM if os.name=='nt' else signal.SIGKILL);child.wait(timeout=10)
        with project_lock(tmp_path,'paperpilot-one','development'):pass
    finally:
        if child.poll() is None:child.kill();child.wait(timeout=10)


@pytest.mark.parametrize('failure',['pg_restore','after_pg_restore','migration','after_migration','model_disable','pdf_import','consistency','gates_open'])
def test_every_destructive_failure_keeps_durable_barrier(backup,tmp_path,failure):
    folder,manifest=backup;store=initialized(tmp_path,'paperpilot-target');written={};restored=[];logs=[]
    def db(source):
        for phase in ('pg_restore','after_pg_restore','migration','after_migration','model_disable'):
            store.phase(phase)
            if failure==phase:raise OSError('synthetic fault')
        restored.append(True)
    def pdf(source):
        if failure=='pdf_import':raise OSError('synthetic fault')
        written.update(manifest['private_objects'])
    with pytest.raises((OSError,RuntimeError)) as failure_info:
        manage.restore_backup(folder,tmp_path/'scratch','paperpilot-target','paperpilot_stage07',lambda s:manifest['private_objects'],
          lambda:{'documents':(2 if failure=='consistency' else 1) if restored else 0},lambda:written,db,pdf,lambda:b'20261210_0007',logs.append,
          pause=lambda:None,recovery=store,models_closed=lambda:failure!='gates_open')
    again=RecoveryStore(store.directory,store.project,store.identity)
    assert again.read()['status']=='failed'
    assert again.read()['stage']==('consistency_verification' if failure=='consistency' else 'models_closed_verification' if failure=='gates_open' else failure), (type(failure_info.value).__name__,str(failure_info.value),logs)
    with pytest.raises(RecoveryBlocked):again.require_business()
    with pytest.raises(RecoveryBlocked):again.require_models()
    with pytest.raises(RecoveryBlocked):again.confirm_admission()
    assert folder.exists() and json.loads(logs[-1].split('=',1)[1])['status']=='FAILED'


def test_only_complete_restore_verifies_and_registration_stays_closed(backup,tmp_path):
    folder,m=backup;store=initialized(tmp_path,'paperpilot-target');done=[];files={}
    result=manage.restore_backup(folder,tmp_path/'scratch','paperpilot-target','paperpilot_stage07',lambda s:m['private_objects'],
      lambda:{'documents':1 if done else 0},lambda:files,lambda s:done.append(1),lambda s:files.update(m['private_objects']),lambda:b'20261210_0007',
      pause=lambda:None,recovery=store,models_closed=lambda:True)
    assert result['status']=='PASS_RESTORE_BYTES_AND_REVISION' and store.require_business()['status']=='verified'
    with pytest.raises(RecoveryBlocked):store.require_models()
    store.confirm_admission();assert store.require_models()['admission_reconciled']


@pytest.mark.parametrize('change',['missing','malformed','duplicate','identity','project','status','hardlink'])
def test_missing_or_tampered_state_fails_closed(recovery_runtime,change,tmp_path):
    store=recovery_runtime;v=store.read()
    if change=='missing':store.path.unlink()
    elif change=='malformed':store.path.write_bytes(b'not json')
    elif change=='duplicate':store.path.write_text('{"schema":1,"schema":1}',encoding='utf-8')
    elif change=='hardlink':os.link(store.path,tmp_path/'linked')
    else:
        v[{'identity':'deployment_id','project':'project','status':'status'}[change]]='invalid';store.write(v)
    with pytest.raises(RecoveryBlocked):require_business()


@pytest.mark.parametrize('permanent',[False,True])
def test_windows_transient_replace_is_bounded_and_preserves_barrier(recovery_runtime,monkeypatch,permanent):
    from app.core import recovery
    store=recovery_runtime;store.transition('restoring','before_write');before=store.path.read_bytes();original=recovery.os.replace;attempts=[]
    def replace(source,target):
        attempts.append(1)
        if permanent or len(attempts)<3:
            error=PermissionError('diagnostic sharing violation');error.winerror=32;raise error
        return original(source,target)
    monkeypatch.setattr(recovery.os,'replace',replace);monkeypatch.setattr(recovery.time,'sleep',lambda seconds:None)
    if permanent:
        with pytest.raises(PermissionError):store.phase('after_write')
        assert store.path.read_bytes()==before and len(attempts)==8
        with pytest.raises(RecoveryBlocked):store.require_business()
    else:
        store.phase('after_write');assert store.read()['stage']=='after_write' and len(attempts)==3


def test_runtime_barrier_blocks_http_entrypoint_cli_and_provider(db,recovery_runtime,monkeypatch):
    factory,uid=db;store=recovery_runtime;store.transition('restoring','after_pg_restore');store.transition('failed','after_pg_restore');sent=[]
    from app.admission.cli import main as maintenance
    monkeypatch.setattr(sys,'argv',['maintenance','models','all','enable','--reconciled'])
    with pytest.raises(RecoveryBlocked):maintenance()
    with factory.begin() as s:
        with pytest.raises(RecoveryBlocked):admission.set_models(s,'all',True)
    async def provider():sent.append(1)
    with pytest.raises(RecoveryBlocked):asyncio.run(charged(uid,None,'test','embedding','fake','fake',3,1,0,provider))
    with pytest.raises(RecoveryBlocked):require_attempt('embedding')
    assert sent==[]
    from app.admission.middleware import AdmissionMiddleware
    import httpx
    seen=[]
    async def app(scope,receive,send):seen.append(1)
    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=AdmissionMiddleware(app)),base_url='http://local') as client:
            response=await client.get('/api/v1/workspaces');assert response.status_code==503 and response.json()['detail']=='recovery_blocked'
    asyncio.run(request());assert seen==[]
    from deploy.entrypoint import configure
    with pytest.raises(RecoveryBlocked):configure()


def test_verified_registration_requires_host_reconciliation(recovery_runtime):
    store=recovery_runtime;store.transition('restoring','test');store.transition('verified','all_checks')
    assert registration_mode('invite_only')=='closed'
    with pytest.raises(RecoveryBlocked):require_models()
    store.confirm_admission();assert registration_mode('invite_only')=='invite_only'


@pytest.mark.parametrize('action',['start','admission','recovery-confirm'])
def test_official_operations_cannot_clear_failed_barrier(tmp_path,monkeypatch,action):
    project='paperpilot-target';store=initialized(tmp_path,project);store.transition('restoring','migration');store.transition('failed','migration')
    before=store.path.read_bytes();commands=[]
    monkeypatch.setattr(manage,'ROOT',tmp_path)
    monkeypatch.setattr(manage.subprocess,'check_output',lambda *a,**k:json.dumps(operation_config(tmp_path,project)).encode())
    monkeypatch.setattr(manage.subprocess,'run',lambda args,**kw:commands.append(args))
    args=[action,'--project',project,'--env-file','cfg']
    if action=='admission':args+=['--cli','models','all','enable','--reconciled']
    if action=='recovery-confirm':args+=['--confirm',project,'--reconciled']
    with pytest.raises(RecoveryBlocked):manage.main(args)
    assert commands==[] and store.path.read_bytes()==before


def test_initialize_refuses_existing_data_and_start_cannot_recreate_missing_state(tmp_path,monkeypatch):
    project='paperpilot-target';monkeypatch.setattr(manage,'ROOT',tmp_path)
    cfg=operation_config(tmp_path,project)
    original=manage.subprocess.check_output
    def output(args,**kwargs):
        if args[0]!='docker':return original(args,**kwargs)
        return json.dumps(cfg).encode() if 'config' in args else (project+'_pgdata\n').encode()
    monkeypatch.setattr(manage.subprocess,'check_output',output)
    with pytest.raises(RecoveryBlocked):manage.main(['initialize','--project',project,'--env-file','cfg'])
    store=initialized(tmp_path,project);store.path.unlink()
    with pytest.raises(RecoveryBlocked):manage.main(['start','--project',project,'--env-file','cfg'])
    assert not store.path.exists()


@pytest.mark.parametrize('kind',['embedding','chat'])
def test_qa_pair_and_ordinary_calls_are_conservatively_bounded(db,monkeypatch,kind):
    _,uid=db;monkeypatch.setenv('PAPERPILOT_ADMISSION_CONCURRENT_CALLS','2');policy.cache_clear()
    cfg=SimpleNamespace(model='fake',max_output_tokens=5)
    ordinary=admission.reserve(uid,None,'ordinary',kind,'fake','fake',3)
    query,chat=admission.reserve_pair(uid,None,3,10,cfg,cfg)
    # The pair excludes its own first reservation only for its second admission.
    # Other callers count all active rows; this may temporarily underutilize capacity.
    with pytest.raises(AdmissionError):admission.reserve_pair(uid,None,3,10,cfg,cfg)
    admission.mark_sent(query);admission.settle(query,success=True)
    with pytest.raises(AdmissionError):admission.reserve(uid,None,'extra',kind,'fake','fake',3)
    admission.mark_sent(ordinary);admission.settle(ordinary,success=True)
    second_query,second_chat=admission.reserve_pair(uid,None,3,10,cfg,cfg)
    assert all((query,chat,second_query,second_chat))


def test_quota_day_is_reservation_day_not_send_day(db,monkeypatch):
    factory,uid=db;at=datetime(2026,12,10,23,59,59,tzinfo=timezone.utc);monkeypatch.setattr(admission,'now',lambda:at)
    call=admission.reserve(uid,None,'boundary','embedding','fake','fake',3)
    at+=timedelta(seconds=2);admission.mark_sent(call);admission.settle(call,success=True)
    with factory() as s:
        assert s.get(ModelCall,call).day=='2026-12-10'
        assert s.get(Counter,(str(uid),'2026-12-10')).embedding==1
        assert s.get(Counter,(str(uid),'2026-12-11')) is None
