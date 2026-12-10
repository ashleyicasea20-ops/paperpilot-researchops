"""Platform-selected private storage with process-shared leases and quota.

Directory handles reject reparse/symlink ancestors and pin the tree for each
operation. The configured dedicated root must be writable only by the service
account; privileged host tampering is not a supported security boundary.
"""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import re
import stat
import sys
import time
from uuid import uuid4
from typing import Protocol
from app.uploads.errors import StorageUnavailable

logger = logging.getLogger(__name__)

KEY = re.compile(r"[0-9a-f]{32}")

class LeaseBusy(Exception):
    pass

class StorageBackend(Protocol):
    def begin(self): ...
    def lease(self, key): ...
    def keys(self): ...


def valid_key(key):
    return isinstance(key, str) and KEY.fullmatch(key) is not None


def _regular(info):
    return stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400 and info.st_nlink == 1


def _require_windows():
    # The Windows tree never falls back to POSIX operations. The separate
    # Linux backend also forbids interrupted link/unlink publication.
    if os.name != "nt":
        raise StorageUnavailable()


def _lock(fd):
    if os.name == 'posix' and sys.platform == 'linux':
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    import msvcrt
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


class _Tree:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.handles = []

    def __enter__(self):
        _require_windows()
        try:
            import ctypes
            from ctypes import wintypes
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self.kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            self.kernel.CreateFileW.restype = wintypes.HANDLE
            self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            self.kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            current = Path(self.root.anchor)
            for part in [None, *self.root.parts[1:]]:
                if part is not None:
                    current = current / part
                handle = self.kernel.CreateFileW(str(current), 0x80, 3, None, 3, 0x02200000, None)
                if handle == ctypes.c_void_p(-1).value:
                    raise OSError("Directory unavailable")
                self.handles.append(handle)
                attributes = (wintypes.DWORD * 2)()
                if not self.kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(attributes), ctypes.sizeof(attributes)):
                    raise OSError("Directory unavailable")
                if attributes[0] & 0x400 or not attributes[0] & 0x10:
                    raise OSError("Unsafe directory")
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *args):
        for handle in reversed(self.handles):
            self.kernel.CloseHandle(handle)
        self.handles.clear()

    def open(self, name, *, new=False, create=False):
        import ctypes
        import msvcrt
        handle = self.kernel.CreateFileW(str(self.root / name), 0xC0000000, 3, None, 1 if new else 4 if create else 3, 0x00200080, None)
        if handle == ctypes.c_void_p(-1).value:
            raise OSError("Object unavailable")
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        try:
            os.set_inheritable(fd, False)
            if not _regular(os.fstat(fd)):
                raise OSError("Unsafe object")
            return fd
        except BaseException:
            os.close(fd)
            raise

    def info(self, name):
        try:
            return os.stat(self.root / name, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def unlink(self, name):
        info = self.info(name)
        if info is None:
            return
        if not _regular(info):
            raise OSError("Unsafe object")
        os.unlink(self.root / name)

    def sync(self):
        # Windows durability semantics are unchanged. Linux fsyncs its dirfd.
        pass

    def names(self):
        return [entry.name for entry in os.scandir(self.root)]

    def publish(self, source, target):
        # Windows rename preserves the original no-overwrite contract.
        os.rename(self.root / source, self.root / target)


class LocalStorage:
    def __init__(self, settings):
        self.settings = settings
        if os.name == 'nt':
            self.tree = _Tree(settings.storage_root)
        elif os.name == 'posix' and sys.platform == 'linux':
            from app.uploads.posix_storage import PosixTree
            self.tree = PosixTree(settings.storage_root)
        else:
            raise StorageUnavailable()

    def __enter__(self):
        try:
            self.tree.__enter__()
            return self
        except Exception:
            pass
        raise StorageUnavailable() from None

    def __exit__(self, *args):
        self.tree.__exit__(*args)

    @contextmanager
    def gate(self):
        fd = None
        try:
            fd = self.tree.open(".gate", create=True)
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
            deadline = time.monotonic() + 3
            while True:
                try:
                    _lock(fd)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise StorageUnavailable()
                    time.sleep(0.01)
            yield
        finally:
            if fd is not None:
                os.close(fd)

    def _inventory(self):
        try:
            return self._inventory_checked()
        except OSError:
            raise StorageUnavailable() from None

    def _inventory_checked(self):
        keys, used = set(), 0
        for name in self.tree.names():
            if name == ".gate":
                continue
            match = re.fullmatch(r"([0-9a-f]{32})\.(lease|part|pdf)", name)
            info = self.tree.info(name)
            # Windows DirEntry.stat omits nlink/identity fields; use full stat.
            if match is None or info is None or not _regular(info):
                raise StorageUnavailable()
            keys.add(match[1])
            if match[2] != "lease":
                used += info.st_size
        return sorted(keys), used

    def keys(self):
        with self.gate():
            return self._inventory()[0]

    def _lease_fd(self, key, *, new=False):
        fd = self.tree.open(key + ".lease", new=new, create=not new)
        try:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
                os.fsync(fd)
                self.tree.sync()
            _lock(fd)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def begin(self):
        try:
            with self.gate():
                keys, _ = self._inventory()
                if len(keys) >= self.settings.max_objects:
                    raise StorageUnavailable()
                active = 0
                for key in keys:
                    probe = None
                    try:
                        probe = self._lease_fd(key)
                    except OSError:
                        active += 1
                    finally:
                        if probe is not None:
                            os.close(probe)
                if active >= self.settings.max_active_uploads:
                    raise StorageUnavailable()
                for _ in range(8):
                    key = uuid4().hex
                    if key not in keys:
                        fd = self._lease_fd(key, new=True)
                        return UploadLease(self, key, fd)
        except StorageUnavailable:
            raise
        except Exception:
            pass
        raise StorageUnavailable() from None

    @contextmanager
    def lease(self, key):
        if not valid_key(key):
            raise ValueError("Invalid object key")
        try:
            with self.gate():
                try:
                    fd = self._lease_fd(key)
                except OSError:
                    raise LeaseBusy() from None
            yield
        finally:
            if "fd" in locals():
                os.close(fd)

    def exists(self, key):
        info = self.tree.info(key + ".pdf")
        if info is None:
            return False
        if not _regular(info):
            raise StorageUnavailable()
        return True

    def remove_objects(self, key):
        with self.gate():
            self.tree.unlink(key + ".part")
            self.tree.unlink(key + ".pdf")
            self.tree.sync()

    def forget_lease(self, key):
        # Call after the key lease closes. Acquisition/open/removal are all
        # serialized by gate, so another cleanup cannot observe a replaced lock.
        with self.gate():
            fd = self._lease_fd(key)
            os.close(fd)
            self.tree.unlink(key + ".lease")
            self.tree.sync()


class UploadLease:
    def __init__(self, store, key, lease_fd):
        self.store, self.key, self.lease_fd = store, key, lease_fd
        self.fd = None
        self.size = 0

    def start(self):
        try:
            self.fd = self.store.tree.open(self.key + ".part", new=True)
            self.store.tree.sync()
        except Exception:
            raise StorageUnavailable() from None

    def write(self, data):
        try:
            with self.store.gate():
                _, used = self.store._inventory()
                if used + len(data) > self.store.settings.max_total_bytes:
                    raise StorageUnavailable()
                view = memoryview(data)
                while view:
                    written = os.write(self.fd, view)
                    if written <= 0:
                        raise OSError("Write failed")
                    view = view[written:]
                self.size += len(data)
        except StorageUnavailable:
            raise
        except Exception:
            raise StorageUnavailable() from None

    def seal(self):
        try:
            os.fsync(self.fd)
            os.lseek(self.fd, 0, os.SEEK_SET)
        except Exception:
            raise StorageUnavailable() from None

    def publish(self):
        try:
            with self.store.gate():
                tree = self.store.tree
                source = tree.info(self.key + ".part")
                if source is None or not _regular(source) or (source.st_dev, source.st_ino) != (os.fstat(self.fd).st_dev, os.fstat(self.fd).st_ino):
                    raise OSError("Object changed")
                # Windows rename never overwrites an existing destination.
                if os.name == 'nt':
                    os.close(self.fd)
                    self.fd = None
                tree.publish(self.key + ".part", self.key + ".pdf")
                final = tree.info(self.key + ".pdf")
                if final is None or not _regular(final) or (final.st_dev, final.st_ino) != (source.st_dev, source.st_ino):
                    raise OSError("Object changed")
                tree.sync()
                if self.fd is not None:
                    os.close(self.fd)
                    self.fd = None
        except Exception:
            raise StorageUnavailable() from None

    def close(self):
        for name in ("fd", "lease_fd"):
            fd = getattr(self, name)
            setattr(self, name, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    # Keep a primary result, including an acknowledged commit.
                    # A retained OS lease prevents maintenance from deleting it.
                    logger.warning("Upload handle cleanup failed")


def open_storage(settings):
    return LocalStorage(settings)
