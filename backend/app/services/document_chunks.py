"""Bounded snapshot -> connection-free split -> locked atomic publication.

All reads and writes lock User -> Workspace -> Member -> Document. PostgreSQL
READ COMMITTED row locks serialize parse/delete/rebuild with GET materialization.
No PDF, filesystem lease, cleanup action or long-lived processing state is used.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import delete, func, insert, select
from app.chunking.config import get_chunk_settings
from app.chunking.errors import ChunkError
from app.chunking.splitter import Page, SPLITTER_VERSION, config_fingerprint, fingerprint, split_pages
from app.core.authorization import Permission
from app.db.workspace_session import workspace_write_session, WorkspaceCommitUnknownError
from app.models import DocumentEmbeddingGeneration, DocumentPage, DocumentChunk, DocumentChunkGeneration
from app.schemas.document_chunk import ChunkPage, ChunkResponse, ChunkSummary
from app.services.document_parsing import _document, _ready
from app.services.workspace_access import lock_workspace_permission


@dataclass(frozen=True)
class Source:
    parse_version: str
    run_id: object
    pages: tuple
    page_fingerprints: list
    fingerprint: str


def _locked(session, subject, workspace_id, document_id, permission):
    lock_workspace_permission(session, subject, workspace_id, permission)
    return _document(session, workspace_id, document_id, lock=True)


def _source(session, row, settings):
    if row.status != "ready":
        raise ChunkError("chunk_source_" + row.status)
    if not _ready(row):
        raise ChunkError("chunk_source_invalid")
    if row.parse_page_count > settings.max_pages:
        raise ChunkError("chunk_resource_limit", 413)
    # Aggregate lengths before retrieving text. Then fetch only one bounded
    # substring at a time, even if an out-of-protocol writer changed page text.
    count, total, largest = session.execute(select(func.count(), func.coalesce(func.sum(func.length(DocumentPage.text)), 0),
        func.coalesce(func.max(func.length(DocumentPage.text)), 0)).where(DocumentPage.document_id == row.id)).one()
    if count != row.parse_page_count:
        raise ChunkError("chunk_source_invalid")
    if total > settings.max_total_chars or largest > settings.max_page_chars:
        raise ChunkError("chunk_resource_limit", 413)
    pages, digests, consumed, has_text = [], [], 0, False
    for number in range(1, row.parse_page_count + 1):
        text = session.scalar(select(func.substr(DocumentPage.text, 1, min(settings.max_page_chars, settings.max_total_chars - consumed) + 1)).where(
            DocumentPage.document_id == row.id, DocumentPage.page_number == number))
        if text is None:
            raise ChunkError("chunk_source_invalid")
        consumed += len(text)
        if len(text) > settings.max_page_chars or consumed > settings.max_total_chars:
            raise ChunkError("chunk_resource_limit", 413)
        pages.append(Page(number, text))
        has_text = has_text or bool(text.strip())
        digests.append({"page_number": number, "chars": len(text), "sha256": fingerprint(text)})
    if consumed != total or has_text != row.parse_has_text:
        raise ChunkError("chunk_source_invalid")
    digest = fingerprint({"page_count": row.parse_page_count, "pages": digests})
    return Source(row.parse_version, row.parse_run_id, tuple(pages), digests, digest)


def _matches(generation, source, config):
    return (generation is not None and generation.source_parse_version == source.parse_version
        and generation.source_parse_run_id == source.run_id and generation.source_fingerprint == source.fingerprint
        and generation.page_fingerprints == source.page_fingerprints
        and generation.splitter_version == SPLITTER_VERSION and generation.config_fingerprint == config)


def _summary(generation, reused):
    return ChunkSummary(document_id=generation.document_id, result_version=generation.result_version,
        chunk_count=generation.chunk_count, generated_at=generation.generated_at, reused=reused)


def _complete(session, generation):
    count = session.scalar(select(func.count()).select_from(DocumentChunk).where(
        DocumentChunk.document_id == generation.document_id, DocumentChunk.result_version == generation.result_version))
    return count == generation.chunk_count


def generate_chunks(subject, workspace_id, document_id):
    settings = get_chunk_settings()
    config = config_fingerprint(settings)
    try:
        with workspace_write_session() as session:
            row = _locked(session, subject, workspace_id, document_id, Permission.RESOURCE_UPDATE)
            source = _source(session, row, settings)
            generation = session.get(DocumentChunkGeneration, document_id)
            expected = generation.result_version if generation else None
            if _matches(generation, source, config) and _complete(session, generation):
                return _summary(generation, True)
        chunks = split_pages(source.pages, settings)
        # The complete candidate exists before opening a second transaction.
        with workspace_write_session() as session:
            row = _locked(session, subject, workspace_id, document_id, Permission.RESOURCE_UPDATE)
            current = _source(session, row, settings)
            if current != source or config_fingerprint(get_chunk_settings()) != config:
                raise ChunkError("chunk_source_changed")
            generation = session.get(DocumentChunkGeneration, document_id)
            if _matches(generation, source, config) and _complete(session, generation):
                return _summary(generation, True)
            if (generation.result_version if generation else None) != expected:
                raise ChunkError("chunk_result_changed")
            # A chunk rebuild invalidates embeddings even for a zero-chunk generation.
            session.execute(delete(DocumentEmbeddingGeneration).where(DocumentEmbeddingGeneration.document_id == document_id))
            session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            if generation is None:
                generation = DocumentChunkGeneration(document_id=document_id)
                session.add(generation)
            generation.result_version = uuid4()
            generation.source_parse_version, generation.source_parse_run_id = source.parse_version, source.run_id
            generation.source_fingerprint, generation.page_fingerprints = source.fingerprint, source.page_fingerprints
            generation.splitter_version, generation.config_fingerprint = SPLITTER_VERSION, config
            generation.chunk_count, generation.generated_at = len(chunks), datetime.now(timezone.utc)
            session.flush()
            if chunks:
                session.execute(insert(DocumentChunk), [dict(id=uuid4(), document_id=document_id,
                    result_version=generation.result_version, ordinal=c.ordinal, page_number=c.page_number,
                    start_offset=c.start_offset, end_offset=c.end_offset, text=c.text) for c in chunks])
            session.flush()
            response = _summary(generation, False)
        return response
    except WorkspaceCommitUnknownError:
        # No compensating deletes. A subsequent idempotent POST locks the same
        # rows and resolves the database's actual state before reusing/rebuilding.
        raise ChunkError("chunk_commit_unknown", 503) from None


def read_chunks(subject, workspace_id, document_id, *, offset=0, limit=10, result_version=None):
    if not 0 <= offset <= 50000 or not 1 <= limit <= 50 or (offset > 0 and result_version is None):
        raise ChunkError("chunk_invalid_pagination", 422)
    settings = get_chunk_settings()
    try:
        with workspace_write_session() as session:
            row = _locked(session, subject, workspace_id, document_id, Permission.RESOURCE_READ)
            generation = session.get(DocumentChunkGeneration, document_id)
            if generation is None:
                # Still distinguish invalid/unparsed sources from no generation.
                _source(session, row, settings)
                raise ChunkError("chunk_not_generated")
            if result_version is not None and result_version != generation.result_version:
                raise ChunkError("chunk_version_expired")
            try:
                source = _source(session, row, settings)
            except ChunkError as error:
                if error.status == 413:
                    raise
                raise ChunkError("chunk_result_stale") from None
            if not _matches(generation, source, config_fingerprint(settings)) or not _complete(session, generation):
                raise ChunkError("chunk_result_stale")
            rows = session.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document_id,
                DocumentChunk.result_version == generation.result_version).order_by(DocumentChunk.ordinal).offset(offset).limit(limit)).all()
            response = ChunkPage(document_id=document_id, result_version=generation.result_version,
                chunk_count=generation.chunk_count, offset=offset, limit=limit,
                next_offset=offset + len(rows) if offset + len(rows) < generation.chunk_count else None,
                chunks=[ChunkResponse(id=c.id, ordinal=c.ordinal, page_number=c.page_number,
                    start_offset=c.start_offset, end_offset=c.end_offset, text=c.text) for c in rows])
            if len(response.model_dump_json().encode("utf-8")) > settings.max_response_bytes:
                raise ChunkError("chunk_response_limit", 413)
        return response
    except WorkspaceCommitUnknownError:
        raise ChunkError("chunk_commit_unknown", 503) from None
