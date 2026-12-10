"""Cross-process advisory locks; kernel releases the lock on process death."""
from contextlib import contextmanager
import hashlib,os

@contextmanager
def project_lock(root,project,mode):
    directory=root/'.runtime'/'locks';directory.mkdir(parents=True,exist_ok=True)
    name=hashlib.sha256((str(root.resolve())+'\0'+project).encode()).hexdigest()
    with (directory/(name+'.lock')).open('a+b') as stream:
        stream.seek(0,2)
        if stream.tell()==0:stream.write(b'0');stream.flush()
        stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:raise RuntimeError('Deployment project operation already in progress') from None
        try:yield
        finally:
            stream.seek(0)
            if os.name=='nt':msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
