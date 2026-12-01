"""Add workspace-owned PDF document metadata.

Revision ID: 20261201_0002
Revises: 20261120_0001

Frozen schema: no application imports or storage operations. Downgrade removes
all document metadata; it does not delete externally stored files.
"""

from alembic import op
import sqlalchemy as sa

revision: str = "20261201_0002"
down_revision: str = "20261120_0001"
branch_labels = None
depends_on = None

WHITESPACE_CHARACTERS = (
    " \t\n\r\v\f\u0085\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


def _hex_remainder(column):
    for character in "0123456789abcdef":
        column = sa.func.replace(column, character, "")
    return column


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("uploader_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE",
                                name=op.f("fk_documents_workspace_id_workspaces")),
        sa.ForeignKeyConstraint(["uploader_id"], ["users.id"], ondelete="SET NULL",
                                name=op.f("fk_documents_uploader_id_users")),
        sa.UniqueConstraint("workspace_id", "sha256", name=op.f("uq_documents_workspace_id_sha256")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_documents_storage_key")),
        sa.CheckConstraint(sa.and_(
            sa.func.length(sa.func.trim(sa.column("original_filename"), WHITESPACE_CHARACTERS)) > 0,
            sa.func.length(sa.column("original_filename")) <= 255,
        ), name=op.f("ck_documents_original_filename_valid")),
        sa.CheckConstraint(sa.and_(
            sa.func.length(sa.func.trim(sa.column("storage_key"), WHITESPACE_CHARACTERS)) > 0,
            sa.func.length(sa.column("storage_key")) <= 512,
        ), name=op.f("ck_documents_storage_key_valid")),
        sa.CheckConstraint(sa.column("file_size") > 0, name=op.f("ck_documents_file_size_positive")),
        sa.CheckConstraint(sa.and_(
            sa.func.length(sa.column("sha256")) == 64,
            _hex_remainder(sa.column("sha256")) == "",
        ), name=op.f("ck_documents_sha256_format")),
        sa.CheckConstraint("status IN ('pending', 'processing', 'ready', 'failed')",
                           name=op.f("ck_documents_status_allowed")),
    )
    op.create_index(op.f("ix_documents_uploader_id"), "documents", ["uploader_id"])
    op.create_index(op.f("ix_documents_workspace_id_created_at_id"), "documents", ["workspace_id", "created_at", "id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_documents_workspace_id_created_at_id"), table_name="documents")
    op.drop_index(op.f("ix_documents_uploader_id"), table_name="documents")
    op.drop_table("documents")
