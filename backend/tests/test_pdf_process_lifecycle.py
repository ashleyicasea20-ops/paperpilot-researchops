"""Real Windows process death regression; memory SQLite, no live database."""
import ctypes as c
from ctypes import wintypes as t
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import time
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.models import Document, FileCleanupTask
from app.services.storage_maintenance import run_maintenance, reconcile_key
from app.uploads.errors import StorageUnavailable
from app.uploads.storage import LocalStorage
# Reuse the same isolated SQLite and synthetic PDF fixtures as upload tests.
from tests.test_pdf_uploads import uploads, pdf, all_rows


def _until_json(path, process, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        assert process.poll() is None, "Validation parent exited before readiness"
        time.sleep(0.01)
    pytest.fail("Validation child did not reach the controlled block")


@pytest.mark.skipif(os.name != "nt", reason="Stage 04B Windows Job regression")
@pytest.mark.parametrize("phase", ["waiting", "created"])
def test_forced_validation_parent_death_releases_probe_and_recovers(uploads, pdf, tmp_path, phase):
    from app.services.document_uploads import create_intent
    from app.uploads.windows_probe import _kernel
    # A committed reference must survive both the crash and subsequent cleanup.
    assert uploads.post(pdf).status_code == 201
    referenced, = all_rows(uploads.factory, Document)
    k = _kernel()
    k.CreateEventW.argtypes = [c.c_void_p, t.BOOL, t.BOOL, t.LPCWSTR]
    k.CreateEventW.restype = t.HANDLE
    k.OpenProcess.argtypes = [t.DWORD, t.BOOL, t.DWORD]
    k.OpenProcess.restype = t.HANDLE
    k.TerminateProcess.argtypes = [t.HANDLE, t.UINT]
    event_name = "Local\\PaperPilotPdfTest_" + uuid4().hex
    event = k.CreateEventW(None, True, False, event_name)
    assert event
    key_file, ready, parent_ready = [tmp_path / name for name in ("key.json", "probe.json", "parent.json")]
    shim = tmp_path / "probe-packages"
    shim.mkdir()
    # Use the real PdfReader first, then block while its real input descriptor
    # is still open. No production test hook, altered parser or slow PDF needed.
    (shim / "pypdf.py").write_text("""
import ctypes as c
from ctypes import wintypes as t
import importlib,json,os,sys
from pathlib import Path
sys.modules.pop('pypdf')
sys.path.insert(0,REAL_PACKAGES)
_real=importlib.import_module('pypdf')
_reader=_real.PdfReader
sys.path.insert(0,BACKEND)
from app.uploads.windows_probe import Extended

def PdfReader(stream,strict):
    result=_reader(stream,strict=strict)
    k=c.WinDLL('kernel32',use_last_error=True)
    k.OpenEventW.argtypes=[t.DWORD,t.BOOL,t.LPCWSTR];k.OpenEventW.restype=t.HANDLE
    k.WaitForSingleObject.argtypes=[t.HANDLE,t.DWORD];k.WaitForSingleObject.restype=t.DWORD
    k.QueryInformationJobObject.argtypes=[t.HANDLE,c.c_int,c.c_void_p,t.DWORD,c.c_void_p]
    info=Extended()
    assert k.QueryInformationJobObject(None,9,c.byref(info),c.sizeof(info),None)
    gate=k.OpenEventW(0x100000,False,EVENT_NAME)
    assert gate and not stream.closed and k.WaitForSingleObject(gate,0)==258
    data=dict(pid=os.getpid(),fd=stream.fileno(),size=os.fstat(stream.fileno()).st_size,flags=info.basic.flags,memory=info.process_memory,process_limit=info.basic.processes)
    pending=Path(READY+'.tmp');pending.write_text(json.dumps(data),encoding='utf-8');pending.replace(READY)
    assert k.WaitForSingleObject(gate,0xFFFFFFFF)==0
    return result
_real.PdfReader=PdfReader
""".replace("REAL_PACKAGES", repr(sysconfig.get_path("purelib"))).replace("BACKEND", repr(str(Path(__file__).resolve().parents[1]))).replace("EVENT_NAME", repr(event_name)).replace("READY", repr(str(ready))), encoding="utf-8")
    parent_code = """
import json,os,sys,threading,sysconfig
from pathlib import Path
sys.path[:0]=sys.argv[1:3]
from app.uploads.config import UploadSettings
from app.uploads.storage import LocalStorage
from app.uploads import pdf_validation as validation
# Only the reproduction harness supplies a frozen pre-fix implementation.
legacy=sys.argv[8]
if legacy:
    import importlib.util
    spec=importlib.util.spec_from_file_location('legacy_validation',str(Path(legacy)/'pdf_validation.py'))
    validation=importlib.util.module_from_spec(spec);spec.loader.exec_module(validation)
settings=UploadSettings(storage_root=Path(sys.argv[3]),pdf_timeout_seconds=30,_env_file=None)
with LocalStorage(settings) as store:
    lease=store.begin();lease.start();lease.write(bytes.fromhex(sys.argv[4]));lease.seal()
    Path(sys.argv[5]).write_text(json.dumps(dict(key=lease.key)),encoding='utf-8')
    packages=sys.argv[6]
    sysconfig.get_path=lambda *a,**kw:packages
    if not legacy:
        start=validation._start_probe
        def controlled_start(*args):
            process=start(*args)
            Path(sys.argv[7]).write_text('{}',encoding='utf-8')
            if sys.argv[9]=='created':threading.Event().wait()
            return process
        validation._start_probe=controlled_start
    validation.validate_pdf(lease.fd,settings)
"""
    interpreter = getattr(sys, "_base_executable", None) or sys.executable
    # Baseline source is an external frozen diagnostic copy, never restored over
    # the active tree. Default execution always imports the current source.
    legacy = os.environ.get("STAGE04B_LEGACY_PROBE_DIR", "")
    process = child = None
    try:
        process = subprocess.Popen([interpreter, "-I", "-S", "-B", "-c", parent_code, sysconfig.get_path("purelib"), str(Path(__file__).resolve().parents[1]), str(uploads.root), pdf.hex(), str(key_file), str(shim), str(parent_ready), legacy, phase], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        key = _until_json(key_file, process)["key"]
        create_intent(key)
        observed = _until_json(ready, process)
        if not legacy:
            _until_json(parent_ready, process)
            assert observed["flags"] & 0x2108 == 0x2108
        assert observed["memory"] == uploads.settings.pdf_memory_bytes
        assert observed["process_limit"] == 1 and observed["size"] == len(pdf)
        child = k.OpenProcess(0x100000 | 0x1, False, observed["pid"])
        assert child and k.WaitForSingleObject(child, 0) == 258
        assert reconcile_key(uploads.settings, key) == "busy"
        part = uploads.root / (key + ".part")
        # The blocking probe really owns a non-delete-sharing descriptor.
        with pytest.raises(PermissionError):
            part.rename(part.with_suffix(".held"))
        started = time.monotonic()
        process.kill()
        process.wait(timeout=5)
        exited = k.WaitForSingleObject(child, 5000) == 0
        renamed = part.with_suffix(".held")
        try:
            part.rename(renamed)
            renamed.rename(part)
            released = True
        except PermissionError:
            released = False
        recovery = run_maintenance(uploads.settings)["counts"]
        print("PDF_PARENT_DEATH_EVIDENCE=" + json.dumps(dict(phase=phase, legacy=bool(legacy), child_pid=observed["pid"], child_exited=exited, seconds=round(time.monotonic()-started,3), job_flags=observed["flags"], file_handle_released=released, maintenance=recovery)))
        assert exited, "Probe survived forced parent death beyond 5 seconds"
        assert released, "Probe retained the upload file handle"
        assert recovery == {"deleted": 1, "referenced": 1}
        assert not part.exists() and not (uploads.root / (key + ".lease")).exists()
        assert not all_rows(uploads.factory, FileCleanupTask)
        assert (uploads.root / (referenced["storage_key"] + ".pdf")).read_bytes() == pdf
        assert len(all_rows(uploads.factory, Document)) == 1
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
        if child:
            if k.WaitForSingleObject(child, 0) == 258:
                k.TerminateProcess(child, 1)
                assert k.WaitForSingleObject(child, 5000) == 0
            k.CloseHandle(child)
        k.CloseHandle(event)


def test_unsupported_platform_is_rejected_before_any_storage_or_probe_io(uploads, monkeypatch):
    from app.uploads import storage, pdf_validation
    # Linux now has a separate real-kernel suite. Unsupported platforms still
    # fail before filesystem or child-process IO; no permissive fallback.
    fake_os = SimpleNamespace(name="unsupported")
    monkeypatch.setattr(storage, "os", fake_os)
    monkeypatch.setattr(pdf_validation, "os", fake_os)
    start = Mock()
    monkeypatch.setattr(pdf_validation, "_start_probe", start)
    with pytest.raises(StorageUnavailable):
        storage.open_storage(uploads.settings)
    with pytest.raises(StorageUnavailable):
        pdf_validation.validate_pdf(-1, uploads.settings)
    start.assert_not_called()
    assert list(uploads.root.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows Job API only")
@pytest.mark.parametrize("failure", ["job-limit", "job-attribute", "create"])
def test_windows_job_setup_failure_fails_closed_without_probe_fallback(uploads, pdf, monkeypatch, failure):
    from app.uploads import windows_probe
    from app.uploads.pdf_validation import validate_pdf
    real = windows_probe._kernel()
    proxy = SimpleNamespace(**{name: getattr(real, name) for name in ("CreateJobObjectW", "SetInformationJobObject", "GetCurrentProcess", "DuplicateHandle", "InitializeProcThreadAttributeList", "UpdateProcThreadAttribute", "DeleteProcThreadAttributeList", "CreateProcessW", "WaitForSingleObject", "GetExitCodeProcess", "TerminateJobObject", "CloseHandle")})
    proxy.CreateProcessW = Mock(return_value=False)
    if failure == "job-limit":
        proxy.SetInformationJobObject = Mock(return_value=False)
    if failure == "job-attribute":
        update = real.UpdateProcThreadAttribute
        proxy.UpdateProcThreadAttribute = lambda attrs, flags, attr, *args: False if attr == 0x2000D else update(attrs, flags, attr, *args)
    monkeypatch.setattr(windows_probe, "_kernel", lambda: proxy)
    with LocalStorage(uploads.settings) as store:
        lease = store.begin()
        try:
            lease.start(); lease.write(pdf); lease.seal()
            with pytest.raises(StorageUnavailable):
                validate_pdf(lease.fd, uploads.settings)
            assert not os.get_inheritable(lease.fd)
            if failure != "create":
                proxy.CreateProcessW.assert_not_called()
            else:
                proxy.CreateProcessW.assert_called_once()
        finally:
            lease.close()
    assert run_maintenance(uploads.settings)["counts"] == {"deleted": 1}


@pytest.mark.parametrize("suffix", ["part", "pdf"])
@pytest.mark.parametrize("referenced", [False, True])
def test_external_hardlink_is_never_normalized_or_deleted(uploads, pdf, tmp_path, suffix, referenced):
    if referenced:
        assert uploads.post(pdf).status_code == 201
        row, = all_rows(uploads.factory, Document)
        key = row["storage_key"]
    else:
        with LocalStorage(uploads.settings) as store:
            lease = store.begin()
            key = lease.key
            lease.start(); lease.write(pdf); lease.seal(); lease.close()
    original = uploads.root / (key + (".pdf" if referenced else ".part"))
    outside = tmp_path / "external.pdf"
    os.link(original, outside)
    leaf = uploads.root / (key + "." + suffix)
    if leaf != original:
        original.rename(leaf)
    assert outside.stat().st_nlink == 2
    with LocalStorage(uploads.settings) as storage:
        with pytest.raises(StorageUnavailable):
            storage.keys()
    expected = "referenced_missing" if referenced and suffix == "part" else "deferred"
    assert reconcile_key(uploads.settings, key) == expected
    assert leaf.read_bytes() == outside.read_bytes() == pdf
    assert leaf.stat().st_nlink == outside.stat().st_nlink == 2
    assert len(all_rows(uploads.factory, Document)) == int(referenced)
    task, = all_rows(uploads.factory, FileCleanupTask)
    assert task["last_error"] == ("referenced_missing" if expected == "referenced_missing" else "storage_error")
