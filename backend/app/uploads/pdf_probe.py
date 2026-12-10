"""Isolated bounded PDF structure probe. Fixed stdout; no text extraction."""
import math
import os
import sys

def main():
    try:
        if os.name not in ("nt", "posix"):
            return 2
        sys.path.insert(0, sys.argv[4])
        import logging
        logging.disable(logging.CRITICAL)
        from pypdf import PdfReader
        if os.name == 'nt':
            import msvcrt
            fd = msvcrt.open_osfhandle(int(sys.argv[1]), os.O_RDONLY | os.O_BINARY)
        else:
            fd = int(sys.argv[1])
    except Exception:
        return 2
    try:
        with os.fdopen(fd, "rb") as stream:
            import re
            if not re.match(rb"%PDF-(?:1\.[0-7]|2\.0)[\r\n]", stream.read(16)):
                return 1
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 1024))
            if not stream.read(1024).rstrip().endswith(b"%%EOF"):
                return 1
            stream.seek(0)
            reader = PdfReader(stream, strict=True)
            if reader.is_encrypted or not 1 <= len(reader.pages) <= int(sys.argv[2]):
                return 1
            for page in reader.pages:
                box = page.mediabox
                if not all(math.isfinite(float(value)) for value in box) or box.width <= 0 or box.height <= 0:
                    return 1
                # Parse content instructions for basic readability; never call
                # extract_text, render, execute actions or write transformed PDFs.
                content = page.get_contents()
                if content is not None:
                    _ = content.operations
        return 0
    except BaseException:
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
