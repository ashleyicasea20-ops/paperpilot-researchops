"""Offsets are Python Unicode code points, [start, end), in unchanged text."""
from dataclasses import dataclass
from hashlib import sha256
import json
from app.chunking.errors import ChunkError

SPLITTER_VERSION = "fixed-codepoint-v1"


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")).hexdigest()


def config_fingerprint(settings):
    return fingerprint({"version": SPLITTER_VERSION, "settings": settings.model_dump()})


@dataclass(frozen=True)
class Page:
    page_number: int
    text: str


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    page_number: int
    start_offset: int
    end_offset: int
    text: str


def split_pages(pages, settings):
    chunks, total, output, previous, scanned = [], 0, 0, 0, 0
    for page in pages:
        if page.page_number <= previous:
            raise ChunkError("chunk_source_invalid")
        previous = page.page_number
        total += len(page.text)
        if previous > settings.max_pages or len(page.text) > settings.max_page_chars or total > settings.max_total_chars:
            raise ChunkError("chunk_resource_limit", 413)
        if not page.text.strip():
            continue
        start = 0
        while start < len(page.text):
            end = min(start + settings.chunk_size, len(page.text))
            scanned += end - start
            if scanned > 20000000:
                raise ChunkError("chunk_resource_limit", 413)
            text = page.text[start:end]
            if text.strip():
                output += len(text)
                if len(chunks) >= settings.max_chunks or output > settings.max_chunk_chars:
                    raise ChunkError("chunk_resource_limit", 413)
                chunks.append(Chunk(len(chunks), page.page_number, start, end, text))
            if end == len(page.text):
                break
            start += settings.chunk_size - settings.chunk_overlap
    # Windows cover every code point; skipping only wholly blank windows cannot
    # remove any nonblank character. No normalization or trimming is persisted.
    return tuple(chunks)
