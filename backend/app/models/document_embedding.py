"""One source-bound published embedding generation; PostgreSQL uses pgvector."""
from datetime import datetime
from uuid import UUID
from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Integer, JSON, Index, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator
from app.db.base import Base
from app.embeddings.validation import vector

class PublicVector(VECTOR):
    cache_ok=True
    def get_col_spec(self,**kw): return "public.VECTOR(1024)"

class EmbeddingVector(TypeDecorator):
    """SQLite JSON is an explicit test adapter, never a PostgreSQL fallback."""
    impl=JSON
    cache_ok=True
    def load_dialect_impl(self,dialect):
        if dialect.name=="postgresql": return dialect.type_descriptor(PublicVector(1024))
        if dialect.name=="sqlite": return dialect.type_descriptor(JSON())
        raise ValueError("Unsupported embedding dialect")
    def process_bind_param(self,value,dialect): return vector(value)
    def process_result_value(self,value,dialect):
        return vector(value.tolist() if hasattr(value,"tolist") else value)

class DocumentEmbeddingGeneration(Base):
    __tablename__="document_embedding_generations"
    document_id: Mapped[UUID]=mapped_column(Uuid(as_uuid=True),primary_key=True)
    chunk_result_version: Mapped[UUID]=mapped_column(Uuid(as_uuid=True),nullable=False)
    embedding_result_version: Mapped[UUID]=mapped_column(Uuid(as_uuid=True),nullable=False)
    provider: Mapped[str]=mapped_column(String(32),nullable=False)
    model: Mapped[str]=mapped_column(String(64),nullable=False)
    model_revision: Mapped[str]=mapped_column(String(64),nullable=False)
    config_fingerprint: Mapped[str]=mapped_column(String(64),nullable=False)
    input_fingerprint: Mapped[str]=mapped_column(String(64),nullable=False)
    dimensions: Mapped[int]=mapped_column(Integer,nullable=False)
    chunk_count: Mapped[int]=mapped_column(Integer,nullable=False)
    embedding_count: Mapped[int]=mapped_column(Integer,nullable=False)
    generated_at: Mapped[datetime]=mapped_column(DateTime(timezone=True),nullable=False,server_default=func.now())
    __table_args__=(
        ForeignKeyConstraint(["document_id","chunk_result_version"],["document_chunk_generations.document_id","document_chunk_generations.result_version"],ondelete="CASCADE",name="fk_embedding_generation_chunk_generation"),
        UniqueConstraint("document_id","chunk_result_version","embedding_result_version",name="uq_embedding_generation_versions"),
        CheckConstraint("dimensions = 1024",name="dimensions_fixed"),
        CheckConstraint("embedding_count = chunk_count AND chunk_count BETWEEN 0 AND 512",name="counts_valid"),
        CheckConstraint("length(config_fingerprint) = 64 AND length(input_fingerprint) = 64",name="fingerprints_valid"),
        CheckConstraint("provider = 'dashscope' AND model = 'text-embedding-v4' AND length(model_revision) BETWEEN 1 AND 64",name="identity_valid"),
    )

class DocumentChunkEmbedding(Base):
    __tablename__="document_chunk_embeddings"
    chunk_id: Mapped[UUID]=mapped_column(Uuid(as_uuid=True),primary_key=True)
    document_id: Mapped[UUID]=mapped_column(Uuid(as_uuid=True),nullable=False)
    chunk_result_version: Mapped[UUID]=mapped_column(Uuid(as_uuid=True),nullable=False)
    embedding_result_version: Mapped[UUID]=mapped_column(Uuid(as_uuid=True),nullable=False)
    embedding: Mapped[list]=mapped_column(EmbeddingVector(),nullable=False)
    __table_args__=(
        Index("ix_document_chunk_embeddings_document_id","document_id"),
        ForeignKeyConstraint(["chunk_id","document_id","chunk_result_version"],["document_chunks.id","document_chunks.document_id","document_chunks.result_version"],ondelete="CASCADE",name="fk_chunk_embedding_source"),
        ForeignKeyConstraint(["document_id","chunk_result_version","embedding_result_version"],["document_embedding_generations.document_id","document_embedding_generations.chunk_result_version","document_embedding_generations.embedding_result_version"],ondelete="CASCADE",name="fk_chunk_embedding_generation"),
        CheckConstraint("public.vector_dims(embedding) = 1024 AND public.vector_norm(embedding) > 0",name="vector_valid").ddl_if(dialect="postgresql"),
        CheckConstraint("json_array_length(embedding) = 1024",name="sqlite_vector_dimensions").ddl_if(dialect="sqlite"),
    )
