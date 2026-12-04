"""One published generation per document, including successful zero chunks."""
from datetime import datetime
from uuid import UUID
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Integer, JSON, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base, UUIDPrimaryKeyMixin


class DocumentChunkGeneration(Base):
    __tablename__ = "document_chunk_generations"
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    result_version: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_parse_version: Mapped[str] = mapped_column(String(64), nullable=False)
    source_parse_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    page_fingerprints: Mapped[list] = mapped_column(JSON, nullable=False)
    splitter_version: Mapped[str] = mapped_column(String(64), nullable=False)
    config_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (
        UniqueConstraint("document_id", "result_version", name="uq_document_chunk_generations_document_version"),
        CheckConstraint("chunk_count BETWEEN 0 AND 50000", name="chunk_count_bounded"),
        CheckConstraint("length(source_fingerprint) = 64 AND length(config_fingerprint) = 64", name="fingerprints_valid"),
        CheckConstraint("length(source_parse_version) BETWEEN 1 AND 64 AND length(splitter_version) BETWEEN 1 AND 64", name="versions_valid"),
    )


class DocumentChunk(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "document_chunks"
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    result_version: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    start_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    end_offset: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["document_id", "page_number"], ["document_pages.document_id", "document_pages.page_number"], ondelete="CASCADE"),
        ForeignKeyConstraint(["document_id", "result_version"], ["document_chunk_generations.document_id", "document_chunk_generations.result_version"], ondelete="CASCADE", name="fk_document_chunks_generation"),
        UniqueConstraint("id", "document_id", "result_version", name="uq_document_chunks_identity_version"),
        UniqueConstraint("document_id", "ordinal", name="uq_document_chunks_document_ordinal"),
        CheckConstraint("ordinal BETWEEN 0 AND 49999", name="ordinal_bounded"),
        CheckConstraint("page_number BETWEEN 1 AND 10000", name="page_number_bounded"),
        CheckConstraint("start_offset >= 0 AND end_offset > start_offset AND end_offset <= 1000000", name="offsets_valid"),
        CheckConstraint("length(text) = end_offset - start_offset AND length(text) <= 20000", name="text_range_valid"),
    )
