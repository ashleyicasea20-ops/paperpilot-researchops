"""Bounded anonymous-file transport; never buffer unbounded stdout."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import sys
from types import SimpleNamespace
from app.uploads.windows_probe import WindowsProbe
from app.parsing.errors import ExtractionFailed
from app.parsing.protocol import EXIT_ERRORS, PARSER_VERSION, normalize_text


@dataclass(frozen=True)
class ExtractedText:
    pages: tuple[str, ...]
    parser_version: str = PARSER_VERSION

    @property
    def has_text(self):
        return any(text.strip() for text in self.pages)


def decode_output(data, settings):
    try:
        if len(data) > settings.max_output_bytes:
            raise ExtractionFailed("output_limit")
        if not data.endswith(b"\n"):
            raise ValueError()
        lines = data.decode("utf-8").split("\n", settings.max_pages + 2)[:-1]
        if len(lines) < 3:
            raise ValueError()
        header, trailer = json.loads(lines[0]), json.loads(lines[-1])
        count = header["page_count"]
        if type(count) is not int or not 1 <= count <= settings.max_pages:
            raise ValueError()
        if header != {"parser_version": PARSER_VERSION, "page_count": count}:
            raise ValueError()
        if trailer != {"complete": True, "page_count": count} or len(lines) != count + 2:
            raise ValueError()
        pages, total = [], 0
        for number, line in enumerate(lines[1:-1], 1):
            item = json.loads(line)
            if set(item) != {"page_number", "text"} or type(item["page_number"]) is not int or item["page_number"] != number:
                raise ValueError()
            text = item["text"]
            if not isinstance(text, str) or normalize_text(text) != text:
                raise ValueError()
            if len(text) > settings.max_page_chars:
                raise ExtractionFailed("page_text_limit")
            total += len(text)
            if total > settings.max_total_chars:
                raise ExtractionFailed("total_text_limit")
            pages.append(text)
        return ExtractedText(tuple(pages))
    except ExtractionFailed:
        raise
    except Exception:
        raise ExtractionFailed("internal_error") from None


def extract_pdf(fd, expected_sha, settings):
    if os.name != "nt" and not (os.name == 'posix' and sys.platform == 'linux'):
        raise ExtractionFailed("environment_error")
    env = {key: value for key, value in os.environ.items() if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    limits = SimpleNamespace(pdf_memory_bytes=settings.memory_bytes, pdf_max_pages=settings.max_pages)
    try:
        # On Windows TemporaryFile is delete-on-close. Job termination closes
        # the child's duplicate when its parent dies, including blocked workers.
        with tempfile.TemporaryFile(mode="w+b") as output:
            deadline = time.monotonic() + settings.timeout_seconds
            probe = WindowsProbe
            if os.name == 'posix':
                from app.uploads.posix_probe import PosixProbe
                probe = PosixProbe
            with probe(fd, limits, env, script=Path(__file__).with_name("pdf_text_probe.py"),
                              output_fd=output.fileno(),
                              extra_args=[str(settings.max_page_chars), str(settings.max_total_chars),
                                          str(settings.max_output_bytes), expected_sha]) as process:
                while True:
                    if os.fstat(output.fileno()).st_size > settings.max_output_bytes:
                        process.kill()
                        process.wait(timeout=5)
                        raise ExtractionFailed("output_limit")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        process.kill()
                        process.wait(timeout=5)
                        raise ExtractionFailed("timeout")
                    try:
                        code = process.wait(timeout=min(0.05, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if os.fstat(output.fileno()).st_size > settings.max_output_bytes:
                    raise ExtractionFailed("output_limit")
                if code != 0:
                    raise ExtractionFailed(EXIT_ERRORS.get(code, "resource_limit"))
            output.seek(0)
            return decode_output(output.read(settings.max_output_bytes + 1), settings)
    except ExtractionFailed:
        raise
    except Exception:
        raise ExtractionFailed("environment_error") from None
