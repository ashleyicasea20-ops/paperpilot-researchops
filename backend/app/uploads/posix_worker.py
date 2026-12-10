"""Trusted bootstrap; limits precede importing pypdf or processing document data."""
import ctypes
import os
from pathlib import Path
import resource
import runpy
import signal
import sys

def main():
    parent=int(sys.argv[1]);script=Path(sys.argv[2]).resolve()
    allowed={Path(__file__).with_name('pdf_probe.py').resolve(),Path(__file__).parents[1]/'parsing/pdf_text_probe.py'}
    if script not in allowed or sys.platform!='linux':return 2
    libc=ctypes.CDLL(None,use_errno=True)
    # Linux kills the worker if its supervising service dies. Recheck handles
    # the race where the parent died before prctl was installed.
    if libc.prctl(1,signal.SIGKILL,0,0,0)!=0 or os.getppid()!=parent:return 2
    memory=int(sys.argv[5]);resource.setrlimit(resource.RLIMIT_AS,(memory,memory))
    resource.setrlimit(resource.RLIMIT_CPU,(30,30))
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    resource.setrlimit(resource.RLIMIT_NPROC,(1,1))
    output=int(sys.argv[10]) if len(sys.argv)>10 else 1024
    resource.setrlimit(resource.RLIMIT_FSIZE,(output,output))
    # No privilege escalation via a parsed document or helper executable.
    if libc.prctl(38,1,0,0,0)!=0:return 2
    sys.argv=[str(script),*sys.argv[3:]]
    runpy.run_path(str(script),run_name='__main__')
    return 0

if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,AttributeError):raise SystemExit(2)
