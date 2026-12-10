"""Strict manifests and bounded identity-checked private backup snapshots."""
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import shutil

CHUNK = 1024 * 1024
SHA = re.compile(r'[0-9a-f]{64}\Z')
OBJECT = re.compile(r'[0-9a-f]{32}\.(?:pdf|part|lease)\Z')

def private_directory(folder):
    folder.chmod(0o700)
    if os.name == 'nt':
        user = subprocess.check_output(['whoami','/user','/fo','csv','/nh'], text=True).strip().split(',')[-1].strip('"')
        subprocess.run(['icacls',str(folder),'/inheritance:r','/grant:r','*'+user+':(OI)(CI)F','SYSTEM:(OI)(CI)F'], check=True, stdout=subprocess.DEVNULL)

def no_links(path):
    for part in (path, *path.parents):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Backup links are forbidden')

@contextmanager
def regular_file(path):
    path = Path(path).absolute()
    no_links(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError('Backup must be a single-link regular file')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(fd, 'rb') as source:
        opened = os.fstat(source.fileno())
        # Windows Python can report creation/change time differently for a
        # path stat and a descriptor stat. Compare stable identity across the
        # open, then use descriptor-only change time during the actual read.
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_nlink)
        if identity(opened) != identity(before):
            raise ValueError('Backup file replaced')
        yield source
        after = os.fstat(source.fileno())
        if identity(after) != identity(opened) or after.st_ctime_ns != opened.st_ctime_ns:
            raise ValueError('Backup file changed while reading')

def stream_digest(source, target=None):
    digest = hashlib.sha256()
    while chunk := source.read(CHUNK):
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    return digest.hexdigest()

def digest(path):
    with regular_file(path) as source:
        return stream_digest(source)

def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate manifest key')
        result[key] = value
    return result

def manifest(folder):
    with regular_file(folder / 'manifest.json') as source:
        raw = source.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError('Manifest too large')
    data = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_pairs)
    fields = {'project','database','created','files','private_objects','database_counts','consistent_writes_paused'}
    if type(data) is not dict or set(data) != fields:
        raise ValueError('Invalid manifest fields')
    for field, pattern in (('project', r'paperpilot-[a-z0-9][a-z0-9_-]{1,48}'), ('database', r'[a-z][a-z0-9_]{2,62}')):
        if type(data[field]) is not str or not re.fullmatch(pattern, data[field]):
            raise ValueError('Invalid manifest identity')
    if type(data['created']) is not str or datetime.fromisoformat(data['created']).tzinfo is None:
        raise ValueError('Invalid manifest timestamp')
    if data['consistent_writes_paused'] is not True:
        raise ValueError('Backup writers were not paused')
    files = data['files']
    if type(files) is not dict or set(files) != {'database.dump','private.tar'}:
        raise ValueError('Both backup files are required, without extra entries')
    for field in ('files', 'private_objects'):
        values = data[field]
        if type(values) is not dict or any(type(v) is not str or not SHA.fullmatch(v) for v in values.values()):
            raise ValueError('Invalid manifest hashes')
    if any(not OBJECT.fullmatch(n) for n in data['private_objects']):
        raise ValueError('Invalid private object name')
    counts = data['database_counts']
    if type(counts) is not dict or not counts or any(not re.fullmatch(r'[a-z_]+', n) or type(v) is not int or v < 0 for n, v in counts.items()):
        raise ValueError('Invalid database counts')
    return data

@contextmanager
def verified_backup(folder, scratch):
    data = manifest(folder)
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    required=sum((folder/n).stat().st_size for n in data['files'])
    margin=64*1024*1024
    if shutil.disk_usage(scratch).free < required+margin:raise ValueError('Insufficient verification snapshot space')
    with tempfile.TemporaryDirectory(prefix='verified-restore-', dir=scratch) as directory:
        snapshot = Path(directory)
        private_directory(snapshot)
        for name, expected in data['files'].items():
            with regular_file(folder / name) as source, (snapshot / name).open('xb') as target:
                actual = stream_digest(source, target)
                target.flush()
                os.fsync(target.fileno())
            (snapshot / name).chmod(0o600)
            if actual != expected:
                raise ValueError('Backup integrity failure')
        yield data, snapshot
