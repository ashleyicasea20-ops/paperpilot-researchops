"""Job-constrained worker: descriptor input and bounded JSONL file output."""
import hashlib
import json
import logging
import os
from pathlib import Path
import sys

sys.path[:0] = [str(Path(__file__).parent), sys.argv[4]]
from protocol import PARSER_VERSION, normalize_text


class Limit(Exception):
    def __init__(self, code):
        self.code = code


def main():
    try:
        if os.name not in ("nt", "posix"):
            return 2
        from pypdf import PdfReader, __version__
        if "pypdf-" + __version__ + "/text-v1" != PARSER_VERSION:
            return 2
        logging.disable(logging.CRITICAL)
        if os.name == 'nt':
            import msvcrt
            source = msvcrt.open_osfhandle(int(sys.argv[1]), os.O_RDONLY | os.O_BINARY)
            output = msvcrt.open_osfhandle(int(sys.argv[5]), os.O_WRONLY | os.O_BINARY)
        else:
            source, output = int(sys.argv[1]), int(sys.argv[5])
        max_pages, page_chars, total_chars, output_bytes = map(int, [sys.argv[2], *sys.argv[6:9]])
        expected_sha = sys.argv[9]
        emitted = 0

        def emit(stream, value):
            nonlocal emitted
            data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            if emitted + len(data) > output_bytes:
                raise Limit(14)
            if stream.write(data) != len(data):
                raise OSError("Incomplete output write")
            stream.flush()
            emitted += len(data)

        with os.fdopen(source, "rb") as stream, os.fdopen(output, "wb", buffering=0) as out:
            digest = hashlib.sha256()
            while chunk := stream.read(65536):
                digest.update(chunk)
            if digest.hexdigest() != expected_sha:
                return 10
            stream.seek(0)
            reader = PdfReader(stream, strict=True)
            if reader.is_encrypted:
                return 10
            count = len(reader.pages)
            if not 1 <= count <= max_pages:
                return 11
            emit(out, {"parser_version": PARSER_VERSION, "page_count": count})
            total = 0
            for number, page in enumerate(reader.pages, 1):
                raw = page.extract_text() or ""
                if len(raw) > page_chars:
                    return 12
                text = normalize_text(raw)
                if len(text) > page_chars:
                    return 12
                total += len(text)
                if total > total_chars:
                    return 13
                emit(out, {"page_number": number, "text": text})
            emit(out, {"complete": True, "page_count": count})
        return 0
    except Limit as error:
        return error.code
    except MemoryError:
        return 15
    except BaseException:
        return 10


if __name__ == "__main__":
    raise SystemExit(main())
