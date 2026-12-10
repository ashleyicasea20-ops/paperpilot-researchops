"""Shared bounded private-object contract. All limits are inclusive."""
from dataclasses import dataclass
import hashlib
import re
import tarfile
from contextlib import nullcontext

CHUNK = 65536
NAME = re.compile(r'[0-9a-f]{32}\.(?:pdf|part|lease)\Z')

@dataclass(frozen=True)
class Limits:
    object_bytes: int = 100 * 1024 * 1024
    total_bytes: int = 2 * 1024 * 1024 * 1024
    objects: int = 100000

    def __post_init__(self):
        if any(type(n) is not int or n < 0 for n in (self.object_bytes, self.total_bytes, self.objects)):
            raise ValueError('Invalid archive limits')

DEFAULT_LIMITS = Limits()

def account(name, size, seen, total, limits):
    if not NAME.fullmatch(name) or name in seen or type(size) is not int or size < 0:
        raise ValueError('Unsafe or duplicate archive object')
    if size > limits.object_bytes or total + size > limits.total_bytes or len(seen) + 1 > limits.objects:
        raise ValueError('Archive capacity exceeded')
    seen.add(name)
    return total + size

def exact(source, size):
    result = bytearray()
    while len(result) < size:
        data = source.read(min(size - len(result), CHUNK))
        if not data:
            raise ValueError('Truncated archive')
        result.extend(data)
    return bytes(result)

def scan(source, limits=DEFAULT_LIMITS, sink=None):
    """Consume every payload byte, padding and EOF; no writes without sink."""
    seen, total, hashes = set(), 0, {}
    while True:
        header = exact(source, 512)
        if header == bytes(512):
            if exact(source, 512) != bytes(512):
                raise ValueError('Invalid archive end marker')
            padding = 0
            while data := source.read(512):
                padding += len(data)
                if len(data) != 512 or any(data) or padding > 10240:
                    raise ValueError('Invalid archive trailing data')
            return hashes
        item = tarfile.TarInfo.frombuf(header, 'utf-8', 'strict')
        if item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or item.linkname or item.sparse:
            raise ValueError('Unsupported archive object')
        total = account(item.name, item.size, seen, total, limits)
        digest = hashlib.sha256()
        with sink(item.name) if sink else nullcontext(None) as target:
            remaining = item.size
            while remaining:
                data = exact(source, min(remaining, CHUNK))
                remaining -= len(data)
                digest.update(data)
                if target is not None:
                    view = memoryview(data)
                    while view:
                        count = target.write(view)
                        if not count:
                            raise OSError('Incomplete restore write')
                        view = view[count:]
            if any(exact(source, (-item.size) % 512)):
                raise ValueError('Invalid object padding')
        hashes[item.name] = digest.hexdigest()
