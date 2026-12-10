"""Behavioral backup safety tests; synthetic files only, no database access."""
from pathlib import Path
from contextlib import contextmanager
from types import SimpleNamespace
import hashlib
import io
import json
import os
import sys
import tarfile
from unittest.mock import Mock
import pytest

HOST=Path(__file__).parents[1]/'hostdeploy'
if not HOST.exists():HOST=Path(__file__).parents[2]/'deploy'
sys.path.insert(0,str(HOST))
import backup_validation as validation
import manage
from deploy.archive_contract import Limits,scan
from deploy.volume_archive import export,restore

NAME='a'*32+'.pdf'
def archive(items=None):
    output=io.BytesIO()
    with tarfile.open(fileobj=output,mode='w',format=tarfile.USTAR_FORMAT) as tar:
        for name,data,kind in items if items is not None else [(NAME,b'PDF',tarfile.REGTYPE)]:
            item=tarfile.TarInfo(name);item.type=kind;item.size=len(data)
            if kind in (tarfile.LNKTYPE,tarfile.SYMTYPE):item.linkname='outside'
            tar.addfile(item,io.BytesIO(data))
    return output.getvalue()

class Tree:
    def __init__(self,path):self.root=path;path.mkdir()
    def names(self):return [p.name for p in self.root.iterdir()]
    def info(self,name):return (self.root/name).stat()
    def open(self,name,new=False):return os.open(self.root/name,os.O_RDWR|(os.O_CREAT|os.O_EXCL if new else 0),0o600)
    def sync(self):pass

def store(path):return SimpleNamespace(tree=Tree(path))

@pytest.fixture
def backup(tmp_path):
    folder=tmp_path/'backup';folder.mkdir()
    (folder/'database.dump').write_bytes(b'synthetic database')
    (folder/'private.tar').write_bytes(archive())
    manifest=dict(project='paperpilot-source',database='paperpilot_stage07',created='2026-12-10T00:00:00+00:00',files={n:hashlib.sha256((folder/n).read_bytes()).hexdigest() for n in ('database.dump','private.tar')},private_objects={NAME:hashlib.sha256(b'PDF').hexdigest()},database_counts={'documents':1},consistent_writes_paused=True)
    (folder/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
    return folder,manifest

def execute(folder,tmp_path,fail_import=False,nonempty=False,project='paperpilot-target',database='paperpilot_stage07'):
    calls=[];written={};db={'restored':False};events=[]
    def preflight(f):calls.append('preflight');return scan(f)
    def counts():return {'documents':1 if db['restored'] or nonempty else 0}
    def restore_db(f):calls.append('database');assert f.read()==b'synthetic database';db['restored']=True
    def import_pdf(f):
        calls.append('import')
        if fail_import:raise OSError('synthetic import failure')
        written.update(scan(f))
    def run():return manage.restore_backup(folder,tmp_path/'scratch',project,database,preflight,counts,lambda:written,restore_db,import_pdf,lambda:b'20261210_0007',events.append)
    return run,calls,written,events

@pytest.mark.parametrize('change',['missing_dump_entry','missing_tar_entry','extra','duplicate','list_root','files_list','invalid_sha','invalid_count','invalid_timestamp','missing_dump','missing_tar','mismatch','directory','hardlink','symlink','parent_symlink','truncated','bad_object','oversize'])
def test_precondition_failure_has_no_restore_or_writes(backup,tmp_path,change):
    folder,m=backup;raw=None
    if change=='missing_dump_entry':del m['files']['database.dump']
    elif change=='missing_tar_entry':del m['files']['private.tar']
    elif change=='extra':m['files']['../extra']='0'*64
    elif change=='duplicate':raw=json.dumps(m).replace('"files":','"files":{},"files":')
    elif change=='list_root':m=[]
    elif change=='files_list':m['files']=[]
    elif change=='invalid_sha':m['files']['private.tar']='x'*64
    elif change=='invalid_count':m['database_counts']['documents']=True
    elif change=='invalid_timestamp':m['created']='yesterday'
    elif change in ('missing_dump','missing_tar'):(folder/('database.dump' if change=='missing_dump' else 'private.tar')).unlink()
    elif change=='mismatch':(folder/'database.dump').write_bytes(b'changed')
    elif change=='directory':(folder/'database.dump').unlink();(folder/'database.dump').mkdir()
    elif change=='hardlink':os.link(folder/'database.dump',tmp_path/'linked')
    elif change=='symlink':
        if os.name=='nt':pytest.skip('Windows symlink privilege unavailable; covered on Linux')
        (folder/'database.dump').unlink();(folder/'database.dump').symlink_to(tmp_path/'missing')
    elif change=='parent_symlink':
        if os.name=='nt':pytest.skip('Windows symlink privilege unavailable; covered on Linux')
        link=tmp_path/'linked-folder';link.symlink_to(folder,target_is_directory=True);folder=link
    else:
        content=archive()
        if change=='truncated':content=content[:514]
        elif change=='bad_object':content=archive([('../escape',b'bad',tarfile.REGTYPE)])
        elif change=='oversize':
            header=tarfile.TarInfo(NAME);header.size=100*1024*1024+1;content=header.tobuf()+bytes(1024)
        (folder/'private.tar').write_bytes(content);m['files']['private.tar']=hashlib.sha256(content).hexdigest()
    (folder/'manifest.json').write_text(raw if raw is not None else json.dumps(m),encoding='utf-8')
    run,calls,writes,events=execute(folder,tmp_path)
    with pytest.raises(Exception):run()
    assert 'database' not in calls and 'import' not in calls and writes=={}
    state=json.loads(events[-1].split('=',1)[1]);assert state['status']=='FAILED' and not state['database_restore_started']

@pytest.mark.parametrize('name,kind',[('../escape',tarfile.REGTYPE),('/absolute',tarfile.REGTYPE),(NAME,tarfile.SYMTYPE),(NAME,tarfile.LNKTYPE),(NAME,tarfile.FIFOTYPE),(NAME,tarfile.CHRTYPE),('invalid.pdf',tarfile.REGTYPE),('a'*32+'.pdf/',tarfile.REGTYPE)])
def test_archive_unsafe_objects(name,kind):
    with pytest.raises(Exception):scan(io.BytesIO(archive([(name,b'',kind)])))

def test_duplicate_objects():
    with pytest.raises(ValueError):scan(io.BytesIO(archive([(NAME,b'a',tarfile.REGTYPE),(NAME,b'b',tarfile.REGTYPE)])))

@pytest.mark.parametrize('content',[b'',b'bad',archive()[:511],archive()[:514],archive()[:1024],archive()+b'garbage'])
def test_corrupt_archive(content):
    with pytest.raises(Exception):scan(io.BytesIO(content))

@pytest.mark.parametrize('sizes,limits,ok',[
 ([3],Limits(4,10,3),True),([4],Limits(4,10,3),True),([5],Limits(4,10,3),False),
 ([2,2],Limits(4,5,3),True),([2,3],Limits(4,5,3),True),([3,3],Limits(4,5,3),False),
 ([1],Limits(4,10,2),True),([1,1],Limits(4,10,2),True),([1,1,1],Limits(4,10,2),False)])
def test_capacity_export_preflight_import_symmetry(tmp_path,sizes,limits,ok):
    original=store(tmp_path/'source');target=store(tmp_path/'target')
    for i,size in enumerate(sizes):(original.tree.root/(f'{i:032x}.pdf')).write_bytes(b'x'*size)
    out=io.BytesIO()
    if not ok:
        with pytest.raises(ValueError):export(original,out,limits)
        assert out.getvalue()==b''
        raw=archive([(f'{i:032x}.pdf',b'x'*s,tarfile.REGTYPE) for i,s in enumerate(sizes)])
        with pytest.raises(ValueError):scan(io.BytesIO(raw),limits)
        assert target.tree.names()==[]
    else:
        export(original,out,limits);raw=out.getvalue();expected=scan(io.BytesIO(raw),limits)
        assert restore(target,io.BytesIO(raw),limits)==expected
        assert {p.name:p.read_bytes() for p in target.tree.root.iterdir()}=={p.name:p.read_bytes() for p in original.tree.root.iterdir()}

@pytest.mark.parametrize('size',[0,7,validation.CHUNK*2+17])
def test_streaming_hash_bounded_and_standard(tmp_path,size):
    data=b'a'*size;requests=[]
    class Bounded(io.BytesIO):
        def read(self,n=-1):assert 0<n<=validation.CHUNK;requests.append(n);return super().read(n)
    assert validation.stream_digest(Bounded(data))==hashlib.sha256(data).hexdigest();assert requests
    p=tmp_path/'data';p.write_bytes(data);assert validation.digest(p)==hashlib.sha256(data).hexdigest()

def test_hash_read_failure():
    class Broken:
        def read(self,n):raise OSError('read failure')
    with pytest.raises(OSError):validation.stream_digest(Broken())

def test_hash_file_written_by_child_process(tmp_path):
    import subprocess
    p=tmp_path/'child-written'
    with p.open('xb') as target:
        subprocess.run([sys.executable,'-c',"import sys;sys.stdout.buffer.write(b'x'*65536)"],stdout=target,check=True)
    p.chmod(0o600)
    assert validation.digest(p)==hashlib.sha256(b'x'*65536).hexdigest()

def test_snapshot_remains_verified_when_original_replaced(backup,tmp_path):
    folder,m=backup
    with validation.verified_backup(folder,tmp_path/'scratch') as (_,snapshot):
        replacement=tmp_path/'replacement';replacement.write_bytes(b'changed');os.replace(replacement,folder/'private.tar')
        assert scan((snapshot/'private.tar').open('rb'))==m['private_objects']
    assert not list((tmp_path/'scratch').iterdir())

def test_success_and_phase_order(backup,tmp_path):
    run,calls,written,events=execute(backup[0],tmp_path);state=run()
    assert calls==['preflight','database','import'];assert state['status']=='PASS_RESTORE_BYTES_AND_REVISION' and state['services_stopped']

@pytest.mark.parametrize('reason',['same_project','wrong_database','nonempty'])
def test_isolation_and_empty_target_guards(backup,tmp_path,reason):
    run,calls,writes,events=execute(backup[0],tmp_path,project='paperpilot-source' if reason=='same_project' else 'paperpilot-target',database='wrong_db' if reason=='wrong_database' else 'paperpilot_stage07',nonempty=reason=='nonempty')
    with pytest.raises(RuntimeError):run()
    assert calls==['preflight'] and writes=={}

def test_import_failure_reports_partial_and_preserves_backup(backup,tmp_path):
    folder,_=backup;before={p.name:p.read_bytes() for p in folder.iterdir()}
    run,calls,writes,events=execute(folder,tmp_path,fail_import=True)
    with pytest.raises(OSError):run()
    state=json.loads(events[-1].split('=',1)[1]);assert state['partial_restore'] and state['database_restored'] and state['failed_stage']=='pdf_import' and state['services_stopped']
    assert state['status']=='FAILED';assert {p.name:p.read_bytes() for p in folder.iterdir()}==before


def test_export_failure_cannot_publish_success_manifest(tmp_path,monkeypatch):
    monkeypatch.setattr(manage,'ROOT',tmp_path/'checkout');manage.ROOT.mkdir()
    folder=tmp_path/'incomplete';cfg=tmp_path/'config.env';cfg.write_text('synthetic')
    monkeypatch.setattr(sys,'argv',['manage.py','backup','--project','paperpilot-target','--env-file',str(cfg),'--backup-dir',str(folder)])
    from tests.recovery_helpers import operation_config,initialized
    initialized(manage.ROOT,'paperpilot-target')
    monkeypatch.setattr(manage.subprocess,'check_output',lambda *a,**k:json.dumps(operation_config(manage.ROOT,'paperpilot-target','paperpilot_stage07')).encode())
    monkeypatch.setattr(manage,'private_directory',lambda p:None)
    def command(args,**kw):
        if 'export' in args:
            kw['stdout'].write(b'partial');raise RuntimeError('Archive capacity exceeded')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(manage.subprocess,'run',command)
    with pytest.raises(RuntimeError):manage.main()
    assert not (folder/'manifest.json').exists()


@pytest.mark.parametrize('sizes,limits',[([5],Limits(4,10,3)),([3,3],Limits(4,5,3)),([1,1,1],Limits(4,10,2))])
def test_overlimit_preflight_never_reaches_database(backup,tmp_path,monkeypatch,sizes,limits):
    folder,m=backup
    raw=archive([(f'{i:032x}.pdf',b'x'*s,tarfile.REGTYPE) for i,s in enumerate(sizes)])
    (folder/'private.tar').write_bytes(raw);m['files']['private.tar']=hashlib.sha256(raw).hexdigest()
    (folder/'manifest.json').write_text(json.dumps(m),encoding='utf-8')
    original=scan
    monkeypatch.setitem(globals(),'scan',lambda source:original(source,limits))
    run,calls,writes,events=execute(folder,tmp_path)
    with pytest.raises(ValueError):run()
    assert calls==['preflight'] and writes=={}
