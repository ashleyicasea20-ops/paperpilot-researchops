"""Physical page text and fenced parsing attempts.

Revision ID: 20261203_0004
Revises: 20261201_0003
Downgrade removes all extracted text/attempt diagnostics and resets parsed
documents to pending. Original PDF objects and upload metadata remain.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261203_0004"
down_revision = "20261201_0003"
branch_labels = depends_on = None

ERROR_CHECK = "parse_error IS NULL OR parse_error IN ('invalid_pdf', 'page_limit', 'page_text_limit', 'total_text_limit', 'output_limit', 'timeout', 'resource_limit', 'storage_error', 'environment_error', 'internal_error')"


def upgrade():
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("parse_page_count", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("parse_has_text", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("parse_version", sa.String(64), nullable=True))
        batch.add_column(sa.Column("parse_error", sa.String(32), nullable=True))
        batch.add_column(sa.Column("parse_run_id", sa.Uuid(as_uuid=True), nullable=True))
        batch.create_check_constraint(op.f("ck_documents_parse_page_count_positive"), "parse_page_count IS NULL OR parse_page_count >= 1")
        batch.create_check_constraint(op.f("ck_documents_parse_version_valid"), "parse_version IS NULL OR length(parse_version) BETWEEN 1 AND 64")
        batch.create_check_constraint(op.f("ck_documents_parse_error_allowed"), ERROR_CHECK)
    op.create_table("document_pages",
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE", name=op.f("fk_document_pages_document_id_documents")),
        sa.PrimaryKeyConstraint("document_id", "page_number", name=op.f("pk_document_pages")),
        sa.CheckConstraint("page_number >= 1", name=op.f("ck_document_pages_page_number_positive")),
        sa.CheckConstraint("length(text) <= 1000000", name=op.f("ck_document_pages_text_bounded")),
    )


def downgrade():
    op.drop_table("document_pages")
    op.execute("UPDATE documents SET status = 'pending' WHERE parse_run_id IS NOT NULL")
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint(op.f("ck_documents_parse_error_allowed"), type_="check")
        batch.drop_constraint(op.f("ck_documents_parse_version_valid"), type_="check")
        batch.drop_constraint(op.f("ck_documents_parse_page_count_positive"), type_="check")
        for column in ("parse_run_id", "parse_error", "parse_version", "parse_has_text", "parse_page_count"):
            batch.drop_column(column)
