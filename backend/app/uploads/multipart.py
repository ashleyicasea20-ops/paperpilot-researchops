"""One-pass multipart parser: one file, no form fields, bounded headers/data."""
import hashlib
import re
import unicodedata
from python_multipart import MultipartParser
from python_multipart.multipart import parse_options_header
from app.uploads.errors import InvalidPdf, InvalidUpload, UploadTooLarge

CHUNK_BYTES = 64 * 1024


def filename_is_valid(value):
    if not value or len(value) > 255 or value != value.strip() or not value.lower().endswith(".pdf"):
        return False
    if any(c in '<>:"/\\|?*%' or unicodedata.category(c).startswith("C") for c in value):
        return False
    stem = value.split(".")[0].upper()
    return stem not in {"CON", "PRN", "AUX", "NUL", *("COM" + str(n) for n in range(1, 10)), *("LPT" + str(n) for n in range(1, 10))}


class PdfMultipart:
    def __init__(self, content_type, lease, settings):
        media, options = parse_options_header(content_type)
        boundary = options.get(b"boundary", b"")
        if media.lower() != b"multipart/form-data" or not re.fullmatch(rb"[0-9A-Za-z'()+_,./:=? -]{1,70}", boundary) or boundary.endswith(b" "):
            raise InvalidUpload()
        self.lease, self.settings = lease, settings
        self.count = self.size = self.header_bytes = 0
        self.headers = {}
        self.field = bytearray()
        self.value = bytearray()
        self.ready = self.complete = False
        self.filename = None
        self.digest = hashlib.sha256()
        callbacks = {"on_part_begin": self.part_begin, "on_header_field": self.header_field,
                     "on_header_value": self.header_value, "on_header_end": self.header_end,
                     "on_headers_finished": self.headers_finished, "on_part_data": self.part_data,
                     "on_end": self.end}
        self.parser = MultipartParser(boundary, callbacks)

    def part_begin(self):
        self.count += 1
        if self.count != 1:
            raise InvalidUpload()

    def _header(self, target, data, start, end):
        self.header_bytes += end - start
        if self.header_bytes > 16 * 1024:
            raise UploadTooLarge()
        target.extend(data[start:end])

    def header_field(self, data, start, end):
        self._header(self.field, data, start, end)

    def header_value(self, data, start, end):
        self._header(self.value, data, start, end)

    def header_end(self):
        name = bytes(self.field).lower()
        if name in self.headers or name not in {b"content-disposition", b"content-type"}:
            raise InvalidUpload()
        self.headers[name] = bytes(self.value)
        self.field.clear(); self.value.clear()

    def headers_finished(self):
        raw = self.headers.get(b"content-disposition", b"")
        # Reject paths/extended/duplicate parameters before library IE filename normalization.
        if b"\\" in raw or raw.count(b";") != 2:
            raise InvalidUpload()
        media, options = parse_options_header(raw)
        if media != b"form-data" or set(options) != {b"name", b"filename"} or options[b"name"] != b"file":
            raise InvalidUpload()
        try:
            self.filename = options[b"filename"].decode("utf-8")
        except UnicodeDecodeError:
            raise InvalidUpload() from None
        if not filename_is_valid(self.filename):
            raise InvalidUpload()
        declared, _ = parse_options_header(self.headers.get(b"content-type", b""))
        if declared.lower() != b"application/pdf":
            raise InvalidPdf()
        self.ready = True

    def part_data(self, data, start, end):
        if not self.ready:
            raise InvalidUpload()
        piece = data[start:end]
        self.size += len(piece)
        if self.size > self.settings.max_file_bytes:
            raise UploadTooLarge()
        self.lease.write(piece)
        self.digest.update(piece)

    def end(self):
        self.complete = True

    def finish(self):
        self.parser.finalize()
        if not self.complete or self.count != 1 or not self.ready or self.size == 0:
            raise InvalidUpload()
