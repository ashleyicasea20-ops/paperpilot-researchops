"""Linux dirfd storage. Private service UID is trusted; other UIDs are not.

Pin every ancestor without following links. All object operations are relative
to the retained root fd, including enumeration, renameat2(NOREPLACE) and fsync.
No link/unlink publication fallback: unsupported kernels/filesystems fail closed.
The configured root must already exist, be owned by euid and mode 0700.
"""
import ctypes
import errno
import os
from pathlib import Path
import re
import stat
import sys

NAME = re.compile(r'(?:\.gate|[0-9a-f]{32}\.(?:pdf|part|lease))\Z')

class PosixTree:
    def __init__(self, root):
        if sys.platform != 'linux' or os.name != 'posix':
            raise OSError('Unsupported storage platform')
        self.root = Path(root)
        if not self.root.is_absolute() or '..' in self.root.parts:
            raise OSError('Unsafe root')
        self.handles = []

    def __enter__(self):
        try:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open('/', flags); self.handles.append(fd)
            parts = self.root.parts[1:]
            if not parts:
                raise OSError('Root filesystem is not a private store')
            for index, part in enumerate(parts):
                child = os.open(part, flags, dir_fd=fd)
                self.handles.append(child)
                # Existing mounts along the explicitly configured ancestry are
                # allowed and pinned. Objects must remain on the root device.
                # Mount administration and tampering by the service UID/root
                # are outside this unprivileged-upload threat model.
                fd = child
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise OSError('Storage must be private and owned by the service')
            self.fd, self.device = fd, info.st_dev
            self.libc = ctypes.CDLL(None, use_errno=True)
            self.renameat2 = self.libc.renameat2
            self.renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            self.renameat2.restype = ctypes.c_int
            return self
        except BaseException:
            self.__exit__(); raise

    def __exit__(self, *args):
        for fd in reversed(self.handles):
            os.close(fd)
        self.handles.clear()

    def name(self, name):
        if not isinstance(name,str) or not NAME.fullmatch(name):
            raise OSError('Unsafe object name')
        return name

    def regular(self, info):
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_dev == self.device and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) & 0o077 == 0)

    def open(self, name, *, new=False, create=False):
        name = self.name(name)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        if new: flags |= os.O_CREAT | os.O_EXCL
        elif create: flags |= os.O_CREAT
        fd = os.open(name,flags,0o600,dir_fd=self.fd)
        try:
            info = os.fstat(fd)
            current = self.info(name)
            if not self.regular(info) or current is None or (info.st_dev,info.st_ino) != (current.st_dev,current.st_ino):
                raise OSError('Unsafe or replaced object')
            return fd
        except BaseException:
            os.close(fd);raise

    def info(self, name):
        try:
            info = os.stat(self.name(name),dir_fd=self.fd,follow_symlinks=False)
        except FileNotFoundError:return None
        if not self.regular(info):raise OSError('Unsafe object')
        return info

    def names(self):return os.listdir(self.fd)

    def unlink(self, name):
        if self.info(name) is not None:
            os.unlink(self.name(name),dir_fd=self.fd)

    def publish(self, source, target):
        source,target=self.name(source),self.name(target)
        if self.renameat2(self.fd,os.fsencode(source),self.fd,os.fsencode(target),1):
            error=ctypes.get_errno()
            raise OSError(error,os.strerror(error))

    def sync(self):os.fsync(self.fd)
