"""Validate a sealed descriptor with a parent-owned Windows Job."""
import os
import subprocess
from app.uploads.errors import InvalidPdf, StorageUnavailable


def _start_probe(fd, settings, env):
    from app.uploads.windows_probe import WindowsProbe
    return WindowsProbe(fd, settings, env)


def validate_pdf(fd, settings):
    # Stage 04B has no supported POSIX storage/probe implementation.
    if os.name != "nt":
        raise StorageUnavailable()
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        with _start_probe(fd, settings, env) as process:
            try:
                code = process.wait(timeout=settings.pdf_timeout_seconds)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise InvalidPdf() from None
        if code == 2:
            raise StorageUnavailable()
        if code != 0:
            raise InvalidPdf()
    except (InvalidPdf, StorageUnavailable):
        raise
    except Exception:
        raise StorageUnavailable() from None
