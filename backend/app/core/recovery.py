"""Durable deployment barrier outside the restored DB; runtime mounts it read-only.

Only the host operations entry writes state, under its project lock. Missing,
malformed, replaced or mismatched state fails closed. This is not a DB/PDF
transaction and does not protect against a trusted host administrator.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from uuid import uuid4


class RecoveryBlocked(RuntimeError):
    pass


def deployment_id(root, project):
    return hashlib.sha256((str(Path(root).resolve())+'\0'+project).encode()).hexdigest()


def _ordinary(info, directory=False, read_only=False):
    if getattr(info, 'st_file_attributes', 0) & 0x400:
        raise RecoveryBlocked('Recovery state reparse path refused')
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise RecoveryBlocked('Invalid recovery state object')
    if not directory and info.st_nlink != 1:
        raise RecoveryBlocked('Linked recovery state refused')
    if os.name != 'nt' and not read_only and info.st_mode & 0o022:
        raise RecoveryBlocked('Recovery state is writable by an untrusted group')


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise RecoveryBlocked('Duplicate recovery state field')
        value[key] = item
    return value


def _atomic_replace(source, target):
    # Windows scanners/readers can momentarily deny replacement. Retry only
    # Windows sharing/access violations, with a bounded wait. Permanent failure
    # preserves the previous durable barrier and still fails closed.
    for attempt in range(8):
        try:
            os.replace(source, target)
            return
        except PermissionError as error:
            if getattr(error,'winerror',None) not in (5,32,33) or attempt==7:
                raise
            time.sleep(.01*(attempt+1))


class RecoveryStore:
    def __init__(self, directory, project, identity):
        if not re.fullmatch(r'paperpilot-[a-z0-9][a-z0-9_-]{1,48}', project or ''):
            raise RecoveryBlocked('Recovery project identity missing')
        if not re.fullmatch(r'[a-f0-9]{64}', identity or ''):
            raise RecoveryBlocked('Recovery deployment identity missing')
        self.directory = Path(directory)
        self.project, self.identity = project, identity
        self.path = self.directory/'state.json'

    def read(self):
        try:
            # Docker Desktop can expose synthetic 0777 modes for a Windows ACL
            # protected bind. A read-only mount is an equivalent runtime write
            # boundary; the host writer still validates its native permissions.
            readonly = os.name != 'nt' and bool(os.statvfs(self.directory).f_flag & os.ST_RDONLY)
            _ordinary(self.directory.lstat(), directory=True, read_only=readonly)
            path_info = self.path.lstat()
            _ordinary(path_info, read_only=readonly)
            fd = os.open(self.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
            with os.fdopen(fd, 'rb') as stream:
                before = os.fstat(stream.fileno())
                _ordinary(before, read_only=readonly)
                if (path_info.st_dev, path_info.st_ino, path_info.st_size, path_info.st_mtime_ns) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
                    raise RecoveryBlocked('Recovery state replaced while opening')
                raw = stream.read(16385)
                after = os.fstat(stream.fileno())
            if len(raw) > 16384 or (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise RecoveryBlocked('Recovery state changed while reading')
            value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
            required = {'schema','project','deployment_id','status','operation_id','stage','updated_at','admission_reconciled'}
            if set(value) != required or type(value['schema']) is not int or value['schema'] != 1:
                raise RecoveryBlocked('Invalid recovery state schema')
            if value['project'] != self.project or value['deployment_id'] != self.identity:
                raise RecoveryBlocked('Recovery state deployment mismatch')
            if value['status'] not in ('ready','restoring','failed','verified') or type(value['admission_reconciled']) is not bool:
                raise RecoveryBlocked('Invalid recovery status')
            if any(not isinstance(value[k], str) or not 1 <= len(value[k]) <= 128 for k in ('operation_id','stage','updated_at')):
                raise RecoveryBlocked('Invalid recovery diagnostic field')
            if value['status'] in ('restoring','failed') and value['admission_reconciled']:
                raise RecoveryBlocked('Unsafe recovery acknowledgment')
            return value
        except RecoveryBlocked:
            raise
        except Exception:
            raise RecoveryBlocked('Recovery state unavailable; inspect host recovery-status') from None

    def write(self, value):
        _ordinary(self.directory.lstat(), directory=True)
        raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
        temporary = self.directory/('state-'+uuid4().hex+'.pending')
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            _atomic_replace(temporary, self.path)
            if os.name != 'nt':
                fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
                try: os.fsync(fd)
                finally: os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)

    def initialize(self):
        # Caller must prove no deployment data volumes exist. Never recreate
        # missing state in a previously initialized directory.
        self.directory.mkdir(parents=True, mode=0o755, exist_ok=False)
        if os.name == 'nt':
            user = subprocess.check_output(['whoami','/user','/fo','csv','/nh'], text=True).strip().split(',')[-1].strip(chr(34))
            subprocess.run(['icacls',str(self.directory),'/inheritance:r','/grant:r','*'+user+':(OI)(CI)F','SYSTEM:(OI)(CI)F'], check=True, stdout=subprocess.DEVNULL)
        value = dict(schema=1, project=self.project, deployment_id=self.identity,
                     status='ready', operation_id=uuid4().hex, stage='fresh_deployment',
                     updated_at=datetime.now(timezone.utc).isoformat(), admission_reconciled=True)
        self.write(value)
        return self.read()

    def transition(self, status, stage):
        value = self.read()
        if status == 'restoring':
            if value['status'] not in ('ready','verified'):
                raise RecoveryBlocked('Incomplete recovery retained; use a different empty project')
            value['operation_id'] = uuid4().hex
        elif status == 'verified':
            if value['status'] != 'restoring':
                raise RecoveryBlocked('No active recovery to verify')
        elif status == 'failed':
            if value['status'] not in ('restoring','failed'):
                raise RecoveryBlocked('No incomplete recovery to fail')
        else:
            raise RecoveryBlocked('Invalid recovery transition')
        value.update(status=status, stage=stage, admission_reconciled=False,
                     updated_at=datetime.now(timezone.utc).isoformat())
        self.write(value)

    def phase(self, stage):
        value = self.read()
        if value['status'] != 'restoring':
            raise RecoveryBlocked('Recovery is not in progress')
        value.update(stage=stage, updated_at=datetime.now(timezone.utc).isoformat())
        self.write(value)

    def require_business(self):
        value = self.read()
        if value['status'] not in ('ready','verified'):
            raise RecoveryBlocked('Recovery incomplete; business startup/access blocked')
        return value

    def require_models(self):
        value = self.require_business()
        if not value['admission_reconciled']:
            raise RecoveryBlocked('Recovery admission reconciliation required')
        return value

    def confirm_admission(self):
        value = self.require_business()
        if value['status'] != 'verified':
            raise RecoveryBlocked('Only a fully verified recovery can be acknowledged')
        value.update(admission_reconciled=True, updated_at=datetime.now(timezone.utc).isoformat())
        self.write(value)


def runtime_store():
    directory = os.getenv('PAPERPILOT_RECOVERY_STATE_DIR')
    if not directory and os.getenv('PAPERPILOT_RUNTIME') not in ('production','acceptance'):
        return None
    if not directory:
        raise RecoveryBlocked('Recovery mount required')
    return RecoveryStore(directory, os.getenv('PAPERPILOT_DEPLOYMENT_PROJECT'), os.getenv('PAPERPILOT_DEPLOYMENT_ID'))


def require_business():
    store = runtime_store()
    return store.require_business() if store else None


def require_models():
    store = runtime_store()
    return store.require_models() if store else None


def registration_mode(configured):
    value = require_business()
    return 'closed' if value and not value['admission_reconciled'] else configured
