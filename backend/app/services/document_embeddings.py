"""Locked snapshot -> connection-free bounded HTTP -> revalidated atomic publish."""
from dataclasses import dataclass
from datetime import datetime,timezone
from threading import BoundedSemaphore
from uuid import uuid4
from sqlalchemy import delete,func,insert,select
from app.chunking.errors import ChunkError
from app.chunking.splitter import config_fingerprint,fingerprint
from app.core.authorization import Permission
from app.db.workspace_session import workspace_write_session,WorkspaceCommitUnknownError
from app.embeddings.config import get_embedding_settings
from app.embeddings.dashscope import DashScopeProvider
from app.embeddings.errors import EmbeddingError
from app.embeddings.runtime import GenerationLease, run_provider
from app.embeddings.validation import inputs
from app.models import DocumentChunk,DocumentChunkGeneration,DocumentChunkEmbedding,DocumentEmbeddingGeneration
from app.schemas.document_embedding import EmbeddingSummary
from app.services import document_chunks as chunks

# Process-local, non-waiting admission; not a distributed rate/billing limiter.
GENERATION_SLOTS=BoundedSemaphore(2)
get_provider=DashScopeProvider

@dataclass(frozen=True)
class Snapshot:
    chunk_version: object
    chunks: tuple
    input_fingerprint: str

def _snapshot(session,row,cfg):
    try:
        settings=chunks.get_chunk_settings()
        source=chunks._source(session,row,settings)
    except ChunkError as error:
        raise EmbeddingError("embedding_"+error.code,error.status) from None
    generation=session.get(DocumentChunkGeneration,row.id)
    if generation is None: raise EmbeddingError("embedding_chunk_not_generated")
    if not chunks._matches(generation,source,config_fingerprint(settings)) or not chunks._complete(session,generation):
        raise EmbeddingError("embedding_source_expired")
    if generation.chunk_count>cfg.max_chunks:
        raise EmbeddingError("embedding_input_limit_exceeded",413)
    count,total,largest=session.execute(select(func.count(),func.coalesce(func.sum(func.length(DocumentChunk.text)),0),
        func.coalesce(func.max(func.length(DocumentChunk.text)),0)).where(DocumentChunk.document_id==row.id)).one()
    if count!=generation.chunk_count: raise EmbeddingError("embedding_source_expired")
    if total>cfg.max_total_input_bytes or largest>cfg.max_input_bytes:
        raise EmbeddingError("embedding_input_limit_exceeded",413)
    # Counts/character lengths checked before bounded, incremental materialization.
    values=[];byte_count=0
    query=select(DocumentChunk.id,DocumentChunk.result_version,DocumentChunk.ordinal,DocumentChunk.page_number,
        DocumentChunk.start_offset,DocumentChunk.end_offset,func.substr(DocumentChunk.text,1,cfg.max_input_bytes+1)).where(
        DocumentChunk.document_id==row.id).order_by(DocumentChunk.ordinal).limit(cfg.max_chunks+1)
    for cid,version,ordinal,page,start,end,text in session.execute(query).yield_per(1):
        try: byte_count+=len(text.encode("utf-8"))
        except UnicodeError: raise EmbeddingError("embedding_input_limit_exceeded",413) from None
        if len(text.encode("utf-8"))>cfg.max_input_bytes or byte_count>cfg.max_total_input_bytes:
            raise EmbeddingError("embedding_input_limit_exceeded",413)
        if version!=generation.result_version or ordinal!=len(values) or not 1<=page<=len(source.pages) or text!=source.pages[page-1].text[start:end]:
            raise EmbeddingError("embedding_source_expired")
        values.append((cid,ordinal,page,start,end,text))
    if len(values)!=generation.chunk_count: raise EmbeddingError("embedding_source_expired")
    inputs([v[-1] for v in values],cfg)
    digest=fingerprint(dict(chunk_version=str(generation.result_version),source=source.fingerprint,
        chunks=[[str(v[0]),*v[1:5],fingerprint(v[5])] for v in values]))
    return Snapshot(generation.result_version,tuple(values),digest)

def _valid(session,generation,snapshot,cfg):
    if generation is None or generation.chunk_result_version!=snapshot.chunk_version or generation.config_fingerprint!=cfg.fingerprint or generation.input_fingerprint!=snapshot.input_fingerprint:
        return False
    if (generation.provider,generation.model,generation.model_revision,generation.dimensions)!=(cfg.provider,cfg.model,cfg.model_revision,1024): return False
    count=session.scalar(select(func.count()).select_from(DocumentChunkEmbedding).where(
        DocumentChunkEmbedding.document_id==generation.document_id,
        DocumentChunkEmbedding.chunk_result_version==snapshot.chunk_version,
        DocumentChunkEmbedding.embedding_result_version==generation.embedding_result_version))
    return count==generation.embedding_count==generation.chunk_count==len(snapshot.chunks)

def _summary(document_id,generation,cfg,*,status,reused=None,current=False,chunk_version=None,chunk_count=None):
    values=dict(document_id=document_id,status=status,reused=reused,generation_enabled=bool(cfg and cfg.enabled),
        usable_for_configured_space=current,chunk_result_version=chunk_version,chunk_count=chunk_count)
    if generation is not None:
        values.update(chunk_result_version=generation.chunk_result_version,embedding_result_version=generation.embedding_result_version,
            provider=generation.provider,model=generation.model,dimensions=generation.dimensions,chunk_count=generation.chunk_count,
            embedding_count=generation.embedding_count,generated_at=generation.generated_at)
    return EmbeddingSummary(**values)

def generate_embeddings(subject,workspace_id,document_id):
    if not GENERATION_SLOTS.acquire(blocking=False): raise EmbeddingError("embedding_generation_busy",429)
    lease=GenerationLease(GENERATION_SLOTS)
    try:
        with workspace_write_session() as session:
            row=chunks._locked(session,subject,workspace_id,document_id,Permission.RESOURCE_UPDATE)
            cfg=get_embedding_settings()
            snapshot=_snapshot(session,row,cfg)
            generation=session.get(DocumentEmbeddingGeneration,document_id)
            expected=generation.embedding_result_version if generation else None
            cfg.require_enabled()
            if _valid(session,generation,snapshot,cfg):
                return _summary(document_id,generation,cfg,status="empty" if not snapshot.chunks else "current",reused=True,current=True)
        # No Session, transaction, database connection, or row lock is retained.
        from app.admission.providers import GuardedEmbedding
        vectors=run_provider([c[-1] for c in snapshot.chunks],cfg,GuardedEmbedding(subject,workspace_id,'document_embedding',get_provider(cfg),cfg),lease) if snapshot.chunks else []
        with workspace_write_session() as session:
            row=chunks._locked(session,subject,workspace_id,document_id,Permission.RESOURCE_UPDATE)
            current_cfg=get_embedding_settings()
            current_cfg.require_enabled()
            if current_cfg.fingerprint!=cfg.fingerprint: raise EmbeddingError("embedding_version_conflict")
            current=_snapshot(session,row,current_cfg)
            if current!=snapshot: raise EmbeddingError("embedding_source_expired")
            generation=session.get(DocumentEmbeddingGeneration,document_id)
            if _valid(session,generation,snapshot,current_cfg):
                return _summary(document_id,generation,current_cfg,status="empty" if not snapshot.chunks else "current",reused=True,current=True)
            if (generation.embedding_result_version if generation else None)!=expected:
                raise EmbeddingError("embedding_version_conflict")
            # Delete parent after preserving every candidate; FK cascades children.
            session.execute(delete(DocumentEmbeddingGeneration).where(DocumentEmbeddingGeneration.document_id==document_id))
            session.flush()
            generation=DocumentEmbeddingGeneration(document_id=document_id,chunk_result_version=snapshot.chunk_version,
                embedding_result_version=uuid4(),provider=cfg.provider,model=cfg.model,model_revision=cfg.model_revision,
                config_fingerprint=cfg.fingerprint,input_fingerprint=snapshot.input_fingerprint,dimensions=1024,
                chunk_count=len(snapshot.chunks),embedding_count=len(vectors),generated_at=datetime.now(timezone.utc))
            session.add(generation);session.flush()
            if vectors:
                session.execute(insert(DocumentChunkEmbedding),[dict(chunk_id=c[0],document_id=document_id,
                    chunk_result_version=snapshot.chunk_version,embedding_result_version=generation.embedding_result_version,
                    embedding=v) for c,v in zip(snapshot.chunks,vectors,strict=True)])
            session.flush()
            if not _valid(session,generation,snapshot,cfg): raise EmbeddingError("embedding_provider_invalid_response",502)
            response=_summary(document_id,generation,cfg,status="empty" if not vectors else "current",reused=False,current=True)
        return response
    except WorkspaceCommitUnknownError:
        raise EmbeddingError("embedding_commit_unknown",503) from None
    finally: lease.finish_foreground()

def read_embeddings(subject,workspace_id,document_id):
    try:
        with workspace_write_session() as session:
            row=chunks._locked(session,subject,workspace_id,document_id,Permission.RESOURCE_READ)
            generation=session.get(DocumentEmbeddingGeneration,document_id)
            try: cfg=get_embedding_settings()
            except EmbeddingError: cfg=None
            if cfg is None:
                return _summary(document_id,generation,None,status="configuration_unavailable")
            try: snapshot=_snapshot(session,row,cfg)
            except EmbeddingError as error:
                state=("stale" if generation else "chunk_missing" if error.code=="embedding_chunk_not_generated" else
                    "document_"+row.status if row.status!="ready" else "chunk_stale")
                return _summary(document_id,generation,cfg,status=state)
            if generation is None:
                return _summary(document_id,None,cfg,status="not_generated",chunk_version=snapshot.chunk_version,chunk_count=len(snapshot.chunks))
            current=_valid(session,generation,snapshot,cfg)
            return _summary(document_id,generation,cfg,status=("empty" if not snapshot.chunks else "current") if current else "stale",current=current)
    except WorkspaceCommitUnknownError:
        raise EmbeddingError("embedding_commit_unknown",503) from None
