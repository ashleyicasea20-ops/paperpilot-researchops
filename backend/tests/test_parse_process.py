"""Actual Windows parsing processes, controlled blocking and bounded cleanup."""
import ctypes as c
from ctypes import wintypes as t
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import update
from app.models import Document, DocumentPage
from app.services import document_parsing as service
from app.services.storage_maintenance import run_maintenance
from app.uploads.storage import LocalStorage
from app.uploads.windows_probe import _kernel
from app.parsing.protocol import PARSER_VERSION
from tests.test_document_parsing import parsing, text_pdf
from tests.test_pdf_uploads import uploads, pdf, all_rows


def kernel():
    k = _kernel()
    k.CreateEventW.argtypes = [c.c_void_p,t.BOOL,t.BOOL,t.LPCWSTR]
    k.CreateEventW.restype = t.HANDLE
    k.OpenProcess.argtypes = [t.DWORD,t.BOOL,t.DWORD]
    k.OpenProcess.restype = t.HANDLE
    k.TerminateProcess.argtypes = [t.HANDLE,t.UINT]
    return k


def wait_json(path, *, parent=None, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        if parent is not None:
            assert parent.poll() is None, "Parsing supervisor exited before worker readiness"
        time.sleep(0.01)
    pytest.fail("Parser never reached its controlled process state")


def probe_packages(tmp_path, *, mode="block"):
    """Wrap real text extraction; signal only after the text has been extracted."""
    k = kernel()
    event_name = "Local\\PaperPilotText_" + uuid4().hex
    gate = k.CreateEventW(None,True,False,event_name)
    assert gate
    packages = tmp_path/"probe-packages"
    packages.mkdir()
    ready = tmp_path/"parse-ready.json"
    code = """
import ctypes as c
from ctypes import wintypes as t
import importlib,json,os,sys
from pathlib import Path
sys.modules.pop('pypdf')
sys.path.insert(0,REAL_PACKAGES)
real=importlib.import_module('pypdf')
reader,extract=real.PdfReader,real._page.PageObject.extract_text
source=None

def PdfReader(stream,*args,**kwargs):
    global source
    source=stream
    return reader(stream,*args,**kwargs)

def extract_text(self,*args,**kwargs):
    text=extract(self,*args,**kwargs)
    sys.path.insert(0,BACKEND)
    from app.uploads.windows_probe import Extended
    k=c.WinDLL('kernel32',use_last_error=True)
    k.OpenEventW.argtypes=[t.DWORD,t.BOOL,t.LPCWSTR];k.OpenEventW.restype=t.HANDLE
    k.WaitForSingleObject.argtypes=[t.HANDLE,t.DWORD];k.WaitForSingleObject.restype=t.DWORD
    k.QueryInformationJobObject.argtypes=[t.HANDLE,c.c_int,c.c_void_p,t.DWORD,c.c_void_p]
    k.GetFinalPathNameByHandleW.argtypes=[t.HANDLE,t.LPWSTR,t.DWORD,t.DWORD]
    info=Extended()
    assert k.QueryInformationJobObject(None,9,c.byref(info),c.sizeof(info),None)
    event=k.OpenEventW(0x100000,False,EVENT_NAME)
    assert event and k.WaitForSingleObject(event,0)==258 and not source.closed
    buffer=c.create_unicode_buffer(32768)
    assert k.GetFinalPathNameByHandleW(int(sys.argv[5]),buffer,len(buffer),0)
    forbidden=[name for name in os.environ if name.startswith(('DB_','PG','PAPERPILOT_PG_')) or name=='JWT_SECRET_KEY']
    data=dict(pid=os.getpid(),fd=source.fileno(),text=text,flags=info.basic.flags,memory=info.process_memory,process_limit=info.basic.processes,forbidden_environment=forbidden,output_path=buffer.value)
    pending=Path(READY+'.tmp');pending.write_text(json.dumps(data),encoding='utf-8');pending.replace(READY)
    if MODE=='memory':
        value=bytearray(256*1024*1024)
        raise AssertionError('Memory limit was not enforced')
    assert k.WaitForSingleObject(event,0xFFFFFFFF)==0
    return text

real.PdfReader=PdfReader
real._page.PageObject.extract_text=extract_text
"""
    for token,value in {"REAL_PACKAGES":sysconfig.get_path("purelib"),"BACKEND":str(Path(__file__).resolve().parents[1]),"EVENT_NAME":event_name,"READY":str(ready),"MODE":mode}.items():
        code = code.replace(token,repr(value))
    (packages/"pypdf.py").write_text(code,encoding="utf-8")
    return k,gate,packages,ready


@pytest.mark.skipif(os.name!="nt",reason="Windows Job support boundary")
@pytest.mark.parametrize("phase",["waiting","created"])
def test_actual_parse_parent_kill_releases_worker_transport_lease_and_allows_retry(parsing, uploads, tmp_path, phase):
    document_id = parsing.create(text_pdf([b"Actual extracted text",None,b"Last physical page"]))
    row, = all_rows(uploads.factory,Document)
    old_token = uuid4()
    # In-memory SQLite is not shared with OS children. Seed the durable claim,
    # then crash the actual supervisor/worker pair that owns its object lease.
    with uploads.factory.begin() as session:
        session.execute(update(Document).values(status="processing",parse_run_id=old_token,parse_version=PARSER_VERSION))
    k,gate,packages,ready = probe_packages(tmp_path)
    parent_ready = tmp_path/"parent-ready.json"
    code = """
import json,os,sys,sysconfig,threading
from pathlib import Path
sys.path[:0]=sys.argv[1:3]
from app.uploads.config import UploadSettings
from app.uploads.storage import LocalStorage
from app.parsing.config import ParseSettings
from app.parsing import extraction
storage_settings=UploadSettings(storage_root=Path(sys.argv[3]),_env_file=None)
settings=ParseSettings(timeout_seconds=60,_env_file=None)
with LocalStorage(storage_settings) as store:
    with store.lease(sys.argv[4]):
        fd=store.tree.open(sys.argv[4]+'.pdf')
        packages=sys.argv[6]
        sysconfig.get_path=lambda *a,**k:packages
        launch=extraction.WindowsProbe
        def controlled_launch(*args,**kwargs):
            process=launch(*args,**kwargs)
            Path(sys.argv[7]).write_text('{}',encoding='utf-8')
            if sys.argv[8]=='created':threading.Event().wait()
            return process
        extraction.WindowsProbe=controlled_launch
        extraction.extract_pdf(fd,sys.argv[5],settings)
"""
    interpreter = getattr(sys,"_base_executable",None) or sys.executable
    parent = child = None
    try:
        env = dict(os.environ,DB_PASSWORD="synthetic-never-in-worker",JWT_SECRET_KEY="synthetic-never-in-worker")
        parent = subprocess.Popen([interpreter,"-I","-S","-B","-c",code,sysconfig.get_path("purelib"),str(Path(__file__).resolve().parents[1]),str(uploads.root),row["storage_key"],row["sha256"],str(packages),str(parent_ready),phase],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,env=env)
        observed = wait_json(ready,parent=parent)
        wait_json(parent_ready,parent=parent)
        assert observed["text"] == "Actual extracted text"
        assert observed["flags"] & 0x2108 == 0x2108
        assert observed["memory"] == 256*1024*1024 and observed["process_limit"] == 1
        assert observed["forbidden_environment"] == []
        child = k.OpenProcess(0x100000|0x1,False,observed["pid"])
        assert child and k.WaitForSingleObject(child,0) == 258
        assert parsing.call(document_id).status_code == 409
        assert run_maintenance(uploads.settings)["counts"] == {"busy":1}
        pdf_path = uploads.root/(row["storage_key"]+".pdf")
        with pytest.raises(PermissionError):
            pdf_path.rename(pdf_path.with_suffix(".held"))
        started = time.monotonic()
        parent.kill();parent.wait(timeout=5)
        assert k.WaitForSingleObject(child,5000) == 0
        elapsed = time.monotonic()-started
        pdf_path.rename(pdf_path.with_suffix(".held"))
        pdf_path.with_suffix(".held").rename(pdf_path)
        assert not Path(observed["output_path"]).exists()
        with LocalStorage(uploads.settings) as store:
            with store.lease(row["storage_key"]): pass
        assert parsing.call(document_id).json()["status"] == "ready"
        after, = all_rows(uploads.factory,Document)
        assert after["parse_run_id"] != old_token
        pages = parsing.call(document_id,method="GET").json()["pages"]
        assert [p["page_number"] for p in pages] == [1,2,3] and pages[1]["text"] == ""
        assert run_maintenance(uploads.settings)["counts"] == {"referenced":1}
        print("PARSE_PARENT_DEATH_EVIDENCE="+json.dumps(dict(phase=phase,pid=observed["pid"],child_exited=True,seconds=round(elapsed,3),file_handle_released=True,output_transport_removed=True,lease_recovered=True,retry_ready=True,forbidden_worker_environment=observed["forbidden_environment"])))
    finally:
        if parent is not None:
            if parent.poll() is None:parent.kill()
            parent.wait(timeout=5)
        if child:
            if k.WaitForSingleObject(child,0)==258:
                k.TerminateProcess(child,1)
                assert k.WaitForSingleObject(child,5000)==0
            k.CloseHandle(child)
        k.CloseHandle(gate)


def test_real_worker_timeout_terminates_blocked_parser_without_partial_pages(parsing, uploads, tmp_path, monkeypatch):
    document_id = parsing.create(text_pdf([b"Before timeout"]))
    k,gate,packages,ready = probe_packages(tmp_path)
    parsing.settings.timeout_seconds = 1
    child = None
    try:
        monkeypatch.setattr("app.uploads.windows_probe.sysconfig.get_path",lambda *a,**k:str(packages))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(parsing.call,document_id)
            observed = wait_json(ready)
            child = k.OpenProcess(0x100000|0x1,False,observed["pid"])
            assert child and k.WaitForSingleObject(child,0)==258
            body = future.result(timeout=8).json()
        assert body["status"]=="failed" and body["error_code"]=="timeout"
        assert k.WaitForSingleObject(child,5000)==0
        assert all_rows(uploads.factory,DocumentPage)==[]
        assert not Path(observed["output_path"]).exists()
    finally:
        if child:
            if k.WaitForSingleObject(child,0)==258:
                k.TerminateProcess(child,1);k.WaitForSingleObject(child,5000)
            k.CloseHandle(child)
        k.CloseHandle(gate)


def test_real_job_memory_limit_reports_failure(parsing, uploads, tmp_path, monkeypatch):
    document_id = parsing.create(text_pdf([b"Before allocation"]))
    k,gate,packages,ready = probe_packages(tmp_path,mode="memory")
    parsing.settings.memory_bytes = 64*1024*1024
    try:
        monkeypatch.setattr("app.uploads.windows_probe.sysconfig.get_path",lambda *a,**k:str(packages))
        body = parsing.call(document_id).json()
        assert body["status"]=="failed" and body["error_code"]=="resource_limit",body
        observed = json.loads(ready.read_text(encoding="utf-8"))
        assert observed["memory"]==64*1024*1024
        assert all_rows(uploads.factory,DocumentPage)==[]
        assert not Path(observed["output_path"]).exists()
    finally:
        k.CloseHandle(gate)


def test_parent_detects_oversized_transport_before_decoding(parsing, uploads, tmp_path, monkeypatch):
    document_id = parsing.create()
    parsing.settings.max_output_bytes = 1024
    script = tmp_path/"oversize_probe.py"
    script.write_text("import msvcrt,os,sys,time\nfd=msvcrt.open_osfhandle(int(sys.argv[5]),os.O_WRONLY|os.O_BINARY)\nos.write(fd,b'x'*8192)\ntime.sleep(60)\n",encoding="utf-8")
    from app.parsing import extraction
    launch = extraction.WindowsProbe
    def oversized(*args,**kwargs):
        kwargs["script"] = script
        return launch(*args,**kwargs)
    monkeypatch.setattr(extraction,"WindowsProbe",oversized)
    monkeypatch.setattr(extraction,"decode_output",lambda *a:pytest.fail("Oversized output must not be decoded"))
    started = time.monotonic()
    body = parsing.call(document_id).json()
    assert time.monotonic()-started < 8
    assert body["status"]=="failed" and body["error_code"]=="output_limit"
    assert all_rows(uploads.factory,DocumentPage)==[]
