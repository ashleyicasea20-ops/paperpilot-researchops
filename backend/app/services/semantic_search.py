"""Bounded source checks, connection-free query embedding, native exact Top-K."""
from dataclasses import dataclass
from math import isfinite
from sqlalchemy import Float, and_, bindparam, func, or_, select
from app.core.authorization import Permission
from app.db.workspace_session import workspace_write_session, WorkspaceCommitUnknownError
from app.embeddings.errors import EmbeddingError
from app.embeddings.runtime import GenerationLease, run_provider
from app.embeddings.validation import vector
from app.models import Document, DocumentPage, DocumentChunk as C, DocumentChunkEmbedding as E, DocumentEmbeddingGeneration as G
from app.models.document_embedding import PublicVector
from app.schemas.semantic_search import SearchHit, SearchResponse
from app.services import document_embeddings as embeddings
from app.services.document_parsing import _document
from app.services.workspace_access import lock_workspace_permission

MAX_DOCUMENTS = 32
MAX_VECTORS = 8192
MAX_SOURCE_PAGES = 4096
MAX_SOURCE_CHARS = 8_000_000
MAX_EXCERPT_BYTES = 1536
MAX_RESPONSE_BYTES = 262144


class SearchError(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status


@dataclass(frozen=True)
class Candidate:
    document_id: object
    chunk_version: object
    embedding_version: object
    input_fingerprint: str


def _snapshot(session, subject, workspace_id, document_ids, cfg):
    lock_workspace_permission(session, subject, workspace_id, Permission.RESOURCE_READ)
    scope = [Document.workspace_id == workspace_id]
    if document_ids is not None:
        scope.append(Document.id.in_(document_ids))
    count = session.scalar(select(func.count()).select_from(Document).where(*scope))
    if count > MAX_DOCUMENTS:
        raise SearchError("search_scope_limit", 413)
    ids = tuple(session.scalars(select(Document.id).where(*scope).order_by(Document.id).limit(MAX_DOCUMENTS + 1)))
    if document_ids is not None and set(ids) != set(document_ids):
        from app.services.workspace_access import WorkspaceNotFound
        raise WorkspaceNotFound()
    # All documents are locked in deterministic order, including stale sources.
    rows = [_document(session, workspace_id, did, lock=True) for did in ids]
    count = session.scalar(select(func.count()).select_from(E).where(E.document_id.in_(ids)))
    if count > MAX_VECTORS:
        raise SearchError("search_scope_limit", 413)
    # Bound the cumulative source work before _snapshot can materialize pages.
    # Count actual persisted pages/text, including stale sources in this scope;
    # document parse metadata alone is not evidence of the work to be performed.
    page_count, source_chars = session.execute(select(func.count(),
        func.coalesce(func.sum(func.length(DocumentPage.text)), 0)).where(
            DocumentPage.document_id.in_(ids))).one()
    if page_count > MAX_SOURCE_PAGES or source_chars > MAX_SOURCE_CHARS:
        raise SearchError("search_scope_limit", 413)
    candidates = []
    for row in rows:
        try:
            snap = embeddings._snapshot(session, row, cfg)
        except EmbeddingError as error:
            if error.status == 413:
                raise SearchError("search_scope_limit", 413) from None
            if error.status != 409:
                raise
            continue
        generation = session.get(G, row.id)
        if not snap.chunks or not embeddings._valid(session, generation, snap, cfg):
            continue
        # Count ALL rows as well as exact identity joins, detecting extra/stale/
        # orphan rows even if an out-of-protocol writer disabled FK enforcement.
        total = session.scalar(select(func.count()).select_from(E).where(E.document_id == row.id))
        matching = session.scalar(select(func.count()).select_from(E).join(C, and_(
            C.id == E.chunk_id, C.document_id == E.document_id, C.result_version == E.chunk_result_version
        )).where(E.document_id == row.id, E.chunk_result_version == snap.chunk_version,
                 E.embedding_result_version == generation.embedding_result_version))
        if total != matching or matching != len(snap.chunks):
            continue
        candidates.append(Candidate(row.id, snap.chunk_version, generation.embedding_result_version, snap.input_fingerprint))
    return ids, tuple(candidates)


def build_search_query(workspace_id, candidates, query_vector, top_k):
    """Production query, also compiled directly by offline PostgreSQL tests."""
    distance = E.embedding.op("<=>", return_type=Float)(
        bindparam("query_vector", value=query_vector, type_=PublicVector(1024))).label("cosine_distance")
    exact_scope = or_(*(and_(E.document_id == c.document_id,
        E.chunk_result_version == c.chunk_version, E.embedding_result_version == c.embedding_version) for c in candidates))
    return select(E.document_id, E.chunk_id, C.ordinal, C.page_number, C.text,
        C.start_offset, C.end_offset, E.chunk_result_version, E.embedding_result_version, distance
    ).join(C, and_(C.id == E.chunk_id, C.document_id == E.document_id, C.result_version == E.chunk_result_version)
    ).join(Document, Document.id == E.document_id).where(Document.workspace_id == workspace_id, exact_scope
    ).order_by(distance.asc(), E.document_id.asc(), C.ordinal.asc(), E.chunk_id.asc()).limit(top_k)


def _rank(session, workspace_id, candidates, query_vector, top_k):
    if session.get_bind().dialect.name != "postgresql":
        raise SearchError("search_database_unsupported", 503)
    return session.execute(build_search_query(workspace_id, candidates, query_vector, top_k)).mappings()


@dataclass(frozen=True)
class SearchSnapshot:
    response: SearchResponse
    scope: tuple
    config_fingerprint: str


def search(subject, workspace_id, request):
    return _search(subject, workspace_id, request).response


def search_with_snapshot(subject, workspace_id, request, reservation=None):
    """Internal RAG handoff captured in the same transaction as ranking."""
    return _search(subject, workspace_id, request, operation="rag_query",reservation=reservation)


def _search(subject, workspace_id, request, operation="search_query",reservation=None):
    if not embeddings.GENERATION_SLOTS.acquire(blocking=False):
        raise EmbeddingError("embedding_generation_busy", 429)
    lease = GenerationLease(embeddings.GENERATION_SLOTS)
    try:
        cfg = embeddings.get_embedding_settings()
        with workspace_write_session() as session:
            before = _snapshot(session, subject, workspace_id, request.document_ids, cfg)
            if not before[1]:
                return SearchSnapshot(SearchResponse(workspace_id=workspace_id, top_k=request.top_k, hits=[]), before, cfg.fingerprint)
        cfg.require_enabled()
        from app.admission.providers import GuardedEmbedding
        vectors = run_provider([request.query], cfg, GuardedEmbedding(subject,workspace_id,operation,embeddings.get_provider(cfg),cfg,reservation=reservation), lease)
        if not isinstance(vectors, list) or len(vectors) != 1:
            raise EmbeddingError("embedding_provider_invalid_response", 502)
        query_vector = vector(vectors[0])
        with workspace_write_session() as session:
            current_cfg = embeddings.get_embedding_settings()
            current = _snapshot(session, subject, workspace_id, request.document_ids, current_cfg)
            if current != before or cfg.fingerprint != current_cfg.fingerprint or not current_cfg.enabled:
                raise SearchError("search_source_changed")
            hits = []
            for result in _rank(session, workspace_id, current[1], query_vector, request.top_k):
                values = dict(result)
                distance = values['cosine_distance']
                if not isinstance(distance, (int, float)) or not isfinite(distance) or not -1e-6 <= distance <= 2.000001:
                    raise SearchError("search_invalid_distance", 503)
                text = values['text']
                excerpt = text.encode('utf-8')[:MAX_EXCERPT_BYTES].decode('utf-8', errors='ignore')
                values.update(text=excerpt, end_offset=values['start_offset'] + len(excerpt), truncated=excerpt != text)
                hits.append(SearchHit(**values))
            response = SearchResponse(workspace_id=workspace_id, top_k=request.top_k, hits=hits)
            if len(response.model_dump_json().encode('utf-8')) > MAX_RESPONSE_BYTES:
                raise SearchError("search_response_limit", 413)
        return SearchSnapshot(response, current, cfg.fingerprint)
    except WorkspaceCommitUnknownError:
        raise SearchError("search_transaction_unavailable", 503) from None
    finally:
        lease.finish_foreground()
