"""Runs only on a real Linux kernel, never emulates Linux syscalls on Windows."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4
import pytest
from app.uploads.storage import open_storage
from app.uploads.errors import StorageUnavailable

pytestmark=pytest.mark.skipif(sys.platform!='linux',reason='Requires real Linux dirfd, flock and renameat2')

@pytest.fixture
def store_settings(tmp_path):
    root=tmp_path/'private';root.mkdir(mode=0o700)
    return SimpleNamespace(storage_root=root,max_objects=50,max_active_uploads=4,max_total_bytes=1024*1024)

def test_roundtrip_no_overwrite_and_cleanup(store_settings):
    with open_storage(store_settings) as store:
        lease=store.begin()
        try:
            lease.start();lease.write(b'original');lease.seal()
            other=store.tree.open(lease.key+'.pdf',new=True);os.write(other,b'existing');os.close(other)
            with pytest.raises(StorageUnavailable):lease.publish()
            fd=store.tree.open(lease.key+'.pdf');assert os.read(fd,20)==b'existing';os.close(fd)
            store.tree.unlink(lease.key+'.pdf');lease.publish()
            fd=store.tree.open(lease.key+'.pdf');assert os.read(fd,20)==b'original';os.close(fd)
        finally:lease.close()
        with store.lease(lease.key):store.remove_objects(lease.key)
        store.forget_lease(lease.key);assert store.keys()==[]

@pytest.mark.parametrize('name',['../outside','/etc/passwd','x.pdf','a'*32+'.pdf/../x','a'*32+'.pdf\x00'])
def test_traversal_rejected(store_settings,name):
    with open_storage(store_settings) as store:
        with pytest.raises(OSError):store.tree.open(name,new=True)

@pytest.mark.parametrize('kind',['symlink','hardlink','fifo','directory','public-mode'])
def test_unsafe_object_rejected_without_blocking(store_settings,tmp_path,kind):
    key=uuid4().hex;dest=store_settings.storage_root/(key+'.pdf');outside=tmp_path/'outside';outside.write_bytes(b'protected')
    if kind=='symlink':dest.symlink_to(outside)
    elif kind=='hardlink':os.link(outside,dest)
    elif kind=='fifo':os.mkfifo(dest,0o600)
    elif kind=='directory':dest.mkdir()
    else:dest.write_bytes(b'data');dest.chmod(0o644)
    with open_storage(store_settings) as store:
        with pytest.raises(OSError):store.tree.open(key+'.pdf')
    assert outside.read_bytes()==b'protected'

def test_intermediate_symlink_rejected(store_settings,tmp_path):
    link=tmp_path/'linked';link.symlink_to(store_settings.storage_root,target_is_directory=True)
    store_settings.storage_root=link
    with pytest.raises(StorageUnavailable):
        with open_storage(store_settings):pass

def test_root_descriptor_survives_name_replacement(store_settings,tmp_path):
    with open_storage(store_settings) as store:
        old=store_settings.storage_root;old.rename(tmp_path/'pinned')
        old.mkdir(mode=0o700);key=uuid4().hex
        fd=store.tree.open(key+'.part',new=True);os.write(fd,b'pinned');os.close(fd)
        assert not list(old.iterdir()) and (tmp_path/'pinned'/(key+'.part')).read_bytes()==b'pinned'

def test_partial_write_failure_retains_private_part_for_cleanup(store_settings,monkeypatch):
    with open_storage(store_settings) as store:
        lease=store.begin();lease.start();original=os.write;called=False
        def write(fd,data):
            nonlocal called
            if fd==lease.fd:
                if called:raise OSError('injected write failure')
                called=True;return original(fd,data[:2])
            return original(fd,data)
        monkeypatch.setattr(os,'write',write)
        with pytest.raises(StorageUnavailable):lease.write(b'abcdef')
        lease.close();assert store.tree.info(lease.key+'.pdf') is None
        with store.lease(lease.key):store.remove_objects(lease.key)
        store.forget_lease(lease.key)

def test_cross_process_lease_contention(store_settings):
    with open_storage(store_settings) as store:
        lease=store.begin()
        try:
            code="import fcntl,os,sys; f=os.open(sys.argv[1],os.O_RDWR); fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)"
            child=subprocess.run([sys.executable,'-c',code,str(store_settings.storage_root/(lease.key+'.lease'))],capture_output=True,timeout=5)
            assert child.returncode!=0
        finally:lease.close()

def test_atomic_publish_keeps_open_descriptor_identity(store_settings):
    with open_storage(store_settings) as store:
        lease=store.begin()
        try:
            lease.start();lease.write(b'atomic');lease.seal();identity=os.fstat(lease.fd).st_ino;lease.publish()
            assert store.tree.info(lease.key+'.part') is None
            assert store.tree.info(lease.key+'.pdf').st_ino==identity
            assert store.tree.info(lease.key+'.pdf').st_nlink==1
        finally:lease.close()

def test_real_linux_probe_and_text_extraction(store_settings):
    from app.uploads.pdf_validation import validate_pdf
    from app.parsing.extraction import extract_pdf
    from app.parsing.config import ParseSettings
    root=Path(__file__).parents[1];pdf=root.parent/'frontend/tests/fixtures/synthetic.pdf'
    data=pdf.read_bytes();limits=SimpleNamespace(pdf_memory_bytes=256*1024*1024,pdf_max_pages=10,pdf_timeout_seconds=5)
    with open_storage(store_settings) as store:
        lease=store.begin()
        try:
            lease.start();lease.write(data);lease.seal();validate_pdf(lease.fd,limits)
            os.lseek(lease.fd,0,0)
            parsed=extract_pdf(lease.fd,hashlib.sha256(data).hexdigest(),ParseSettings(_env_file=None))
            assert parsed.has_text
        finally:lease.close()
