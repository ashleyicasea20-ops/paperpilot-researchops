"""Linux PDF worker: explicit descriptor inheritance, resource bounds and reap."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import sysconfig

class PosixProbe:
    def __init__(self,fd,settings,env,*,script=None,output_fd=None,extra_args=()):
        if sys.platform!='linux' or os.name!='posix':raise OSError('Linux worker unavailable')
        inherited=(fd,) if output_fd is None else (fd,output_fd)
        args=[sys.executable,'-I','-S','-B',str(Path(__file__).with_name('posix_worker.py')),str(os.getpid()),str(script or Path(__file__).with_name('pdf_probe.py')),str(fd),str(settings.pdf_max_pages),str(settings.pdf_memory_bytes),sysconfig.get_path('purelib')]
        if output_fd is not None:args.append(str(output_fd))
        args.extend(extra_args)
        self.process=subprocess.Popen(args,env=env,pass_fds=inherited,close_fds=True,start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.pid=self.process.pid
    def wait(self,timeout=None):return self.process.wait(timeout=timeout)
    def kill(self):
        if self.process.poll() is None:
            try:os.killpg(self.pid,signal.SIGKILL)
            except ProcessLookupError:pass
    def close(self):
        self.kill();self.process.wait(timeout=5)
    def __enter__(self):return self
    def __exit__(self,*args):self.close()
