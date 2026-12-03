"""Workspace-owned PDF metadata; this module performs no file storage or I/O."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import Boolean, Integer, BigInteger, CheckConstraint, ForeignKey, Index, String, UniqueConstraint, Uuid, and_, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, WHITESPACE_CHARACTERS

if TYPE_CHECKING:
    from app.models.user import User
    from app.models.workspace import Workspace


def _hex_remainder(column):
    # Portable to PostgreSQL and SQLite: only canonical lowercase SHA-256 text.
    for character in "0123456789abcdef":
        column = func.replace(column, character, "")
    return column


class Document(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One PDF reference per content fingerprint in a workspace.

    Each row owns a distinct opaque storage key, even across workspaces. FK
    cascades remove metadata only; no ORM event deletes external objects.
    """

    __tablename__ = "documents"

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False,
    )
    uploader_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'"),
    )

    parse_page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parse_has_text: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    parse_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parse_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    parse_run_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    pages = relationship("DocumentPage", back_populates="document", cascade="all, delete-orphan", passive_deletes=True)

    __table_args__ = (
        CheckConstraint("parse_page_count IS NULL OR parse_page_count >= 1", name="parse_page_count_positive"),
        CheckConstraint("parse_version IS NULL OR length(parse_version) BETWEEN 1 AND 64", name="parse_version_valid"),
        CheckConstraint("parse_error IS NULL OR parse_error IN ('invalid_pdf', 'page_limit', 'page_text_limit', 'total_text_limit', 'output_limit', 'timeout', 'resource_limit', 'storage_error', 'environment_error', 'internal_error')", name="parse_error_allowed"),
        UniqueConstraint("workspace_id", "sha256", name="uq_documents_workspace_id_sha256"),
        UniqueConstraint("storage_key"),
        CheckConstraint(and_(
            func.length(func.trim(original_filename, WHITESPACE_CHARACTERS)) > 0,
            func.length(original_filename) <= 255,
        ), name="original_filename_valid"),
        CheckConstraint(and_(
            func.length(func.trim(storage_key, WHITESPACE_CHARACTERS)) > 0,
            func.length(storage_key) <= 512,
        ), name="storage_key_valid"),
        CheckConstraint(file_size > 0, name="file_size_positive"),
        CheckConstraint(and_(func.length(sha256) == 64, _hex_remainder(sha256) == ""), name="sha256_format"),
        CheckConstraint("status IN ('pending', 'processing', 'ready', 'failed')", name="status_allowed"),
        Index("ix_documents_uploader_id", "uploader_id"),
        Index("ix_documents_workspace_id_created_at_id", "workspace_id", "created_at", "id"),
    )

    workspace: Mapped[Workspace] = relationship(back_populates="documents")
    uploader: Mapped[User | None] = relationship(back_populates="uploaded_documents")
