"""Bounded export, read-only preflight and safe import; never extractall."""
from contextlib import contextmanager
import hashlib
import json
import os
import sys
import tarfile
from types import SimpleNamespace
from app.uploads.storage import open_storage
from deploy.archive_contract import CHUNK, DEFAULT_LIMITS, account, scan

def export(store, output, limits=DEFAULT_LIMITS):
    seen, total, entries = set(), 0, []
    for name in sorted(store.tree.names()):
        if name == '.gate':continue
        info = store.tree.info(name)
        if info is None:raise ValueError('Missing private object')
        total = account(name, info.st_size, seen, total, limits)
        entries.append((name, info))
    for name, info in entries:
        with os.fdopen(store.tree.open(name), 'rb') as source:
            before = os.fstat(source.fileno())
            if (before.st_dev,before.st_ino,before.st_size) != (info.st_dev,info.st_ino,info.st_size):raise ValueError('Private object changed')
            item = tarfile.TarInfo(name);item.size,item.mode = info.st_size,0o600
            output.write(item.tobuf(format=tarfile.USTAR_FORMAT))
            left = info.st_size
            while left:
                data = source.read(min(left,CHUNK))
                if not data:raise ValueError('Private object truncated')
                output.write(data);left -= len(data)
            after = os.fstat(source.fileno())
            if source.read(1) or (before.st_size,before.st_mtime_ns) != (after.st_size,after.st_mtime_ns):raise ValueError('Private object changed')
            output.write(bytes((-info.st_size)%512))
    output.write(bytes(1024))

def restore(store, source, limits=DEFAULT_LIMITS):
    if any(n!='.gate' for n in store.tree.names()):raise ValueError('Restore requires empty private volume')
    @contextmanager
    def sink(name):
        with os.fdopen(store.tree.open(name,new=True),'wb',buffering=0) as target:
            yield target
            os.fsync(target.fileno())
    hashes = scan(source,limits,sink);store.tree.sync();return hashes

def main():
    mode=sys.argv[1]
    if mode=='preflight':
        print(json.dumps(scan(sys.stdin.buffer),sort_keys=True));return
    with open_storage(SimpleNamespace(storage_root='/private')) as store:
        if mode=='export':export(store,sys.stdout.buffer)
        elif mode=='import':restore(store,sys.stdin.buffer)
        elif mode=='hashes':
            hashes={}
            for name in store.tree.names():
                if name=='.gate':continue
                digest=hashlib.sha256()
                with os.fdopen(store.tree.open(name),'rb') as stream:
                    while chunk:=stream.read(CHUNK):digest.update(chunk)
                hashes[name]=digest.hexdigest()
            print(json.dumps(hashes,sort_keys=True))
        else:raise ValueError('Unsupported archive operation')

if __name__=='__main__':main()
