"""Durable unreferenced-object candidates, independent of Workspace lifetime."""
from datetime import datetime
from sqlalchemy import CheckConstraint, DateTime, Integer, String, and_, func, text
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base, WHITESPACE_CHARACTERS

class FileCleanupTask(Base):
    __tablename__ = "file_cleanup_tasks"
    storage_key: Mapped[str] = mapped_column(String(512), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    __table_args__ = (
        CheckConstraint(and_(func.length(func.trim(storage_key, WHITESPACE_CHARACTERS)) > 0, func.length(storage_key) <= 512), name="storage_key_valid"),
        CheckConstraint(attempts >= 0, name="attempts_nonnegative"),
        CheckConstraint("last_error IS NULL OR last_error IN ('storage_error', 'invalid_key', 'referenced_missing')", name="last_error_allowed"),
    )
