"""Operational safety behavior without starting Docker."""
import io,json,os,subprocess,sys
from pathlib import Path
from types import SimpleNamespace
import pytest
from tests.test_backup_restore import backup,execute
HOST=Path(__file__).parents[1]/'hostdeploy'
if not HOST.exists():HOST=Path(__file__).parents[2]/'deploy'
sys.path.insert(0,str(HOST))
import manage,backup_validation
from tests.recovery_helpers import operation_config
from operation_lock import project_lock

@pytest.mark.parametrize('action',['config','start','stop','status','migrate'])
def test_production_always_uses_override(tmp_path,monkeypatch,action):
    monkeypatch.setattr(manage,'ROOT',tmp_path);commands=[]
    monkeypatch.setattr(sys,'argv',['manage.py',action,'--project','paperpilot-production-test','--env-file',str(tmp_path/'cfg'),'--mode','production'])
    if action=='start':
        from app.core.recovery import RecoveryStore,deployment_id
        RecoveryStore(tmp_path/'.runtime/recovery/paperpilot-production-test','paperpilot-production-test',deployment_id(tmp_path,'paperpilot-production-test')).initialize()
    config=operation_config(tmp_path,'paperpilot-production-test')
    monkeypatch.setattr(manage.subprocess,'check_output',lambda args,**kw:json.dumps(config).encode())
    monkeypatch.setattr(manage.subprocess,'run',lambda args,**kw:commands.append(args))
    manage.main();assert len(commands)==1 and str(tmp_path/'compose.production.yaml') in commands[0]
    assert commands[0].index(str(tmp_path/'compose.production.yaml'))>commands[0].index(str(tmp_path/'compose.yaml'))

@pytest.mark.parametrize('failure',['confirm','invalid_backup'])
def test_invalid_restore_does_not_stop_services(tmp_path,monkeypatch,failure):
    monkeypatch.setattr(manage,'ROOT',tmp_path);commands=[]
    monkeypatch.setattr(sys,'argv',['manage.py','restore','--project','paperpilot-target','--env-file',str(tmp_path/'cfg'),'--backup-dir',str(tmp_path/'missing'),'--confirm','wrong' if failure=='confirm' else 'paperpilot-target'])
    monkeypatch.setattr(manage.subprocess,'check_output',lambda *args,**kw:json.dumps(operation_config(tmp_path,'paperpilot-target')).encode())
    monkeypatch.setattr(manage.subprocess,'run',lambda args,**kw:commands.append(args))
    with pytest.raises((SystemExit,FileNotFoundError)):manage.main()
    assert commands==[]

def test_disk_full_before_snapshot_and_stop(backup,tmp_path,monkeypatch):
    monkeypatch.setattr(backup_validation.shutil,'disk_usage',lambda p:SimpleNamespace(free=0))
    run,calls,writes,events=execute(backup[0],tmp_path)
    with pytest.raises(ValueError):run()
    assert not calls and not writes

def test_space_and_live_target_checks_before_pause(backup,tmp_path):
    folder,m=backup;events=[];writes=[];logs=[]
    def counts():events.append('counts');return {'documents':0}
    def preflight(f):events.append('preflight');return m['private_objects']
    def space(s):events.append('space');raise RuntimeError('Insufficient estimated space')
    with pytest.raises(RuntimeError):manage.restore_backup(folder,tmp_path/'scratch','paperpilot-target','paperpilot_stage07',preflight,counts,lambda:{},lambda s:writes.append('db'),lambda s:writes.append('pdf'),lambda:b'20261210_0007',logs.append,pause=lambda:events.append('stop'),space_check=space)
    assert 'stop' not in events and writes==[]
    state=json.loads(logs[-1].split('=',1)[1]);assert not state['services_stopped'] and not state['database_restore_started']

def test_project_lock_cross_process_and_release(tmp_path):
    code="import sys;sys.path.insert(0,sys.argv[1]);from pathlib import Path;from operation_lock import project_lock;\ntry:\n with project_lock(Path(sys.argv[2]),sys.argv[3],'production'):pass\nexcept RuntimeError:sys.exit(3)"
    def child(project):return subprocess.run([sys.executable,'-c',code,str(HOST),str(tmp_path),project],capture_output=True).returncode
    with project_lock(tmp_path,'paperpilot-one','acceptance'):
        assert child('paperpilot-one')==3;assert child('paperpilot-other')==0
    assert child('paperpilot-one')==0
