"""Published document chunks and source lineage; no PDF or parse-state changes.

Revision ID: 20261203_0005
Revises: 20261203_0004
Downgrade discards only chunk generations and chunks. POST regenerates them
from still-persisted DocumentPage records after a later upgrade.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261203_0005"
down_revision = "20261203_0004"
branch_labels = depends_on = None


def upgrade():
    op.create_table("document_chunk_generations",
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("result_version", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_parse_version", sa.String(64), nullable=False),
        sa.Column("source_parse_run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_fingerprint", sa.String(64), nullable=False),
        sa.Column("page_fingerprints", sa.JSON(), nullable=False),
        sa.Column("splitter_version", sa.String(64), nullable=False),
        sa.Column("config_fingerprint", sa.String(64), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_document_chunk_generations")),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE", name=op.f("fk_document_chunk_generations_document_id_documents")),
        sa.UniqueConstraint("document_id", "result_version", name="uq_document_chunk_generations_document_version"),
        sa.CheckConstraint("chunk_count BETWEEN 0 AND 50000", name=op.f("ck_document_chunk_generations_chunk_count_bounded")),
        sa.CheckConstraint("length(source_fingerprint) = 64 AND length(config_fingerprint) = 64", name=op.f("ck_document_chunk_generations_fingerprints_valid")),
        sa.CheckConstraint("length(source_parse_version) BETWEEN 1 AND 64 AND length(splitter_version) BETWEEN 1 AND 64", name=op.f("ck_document_chunk_generations_versions_valid")),
    )
    op.create_table("document_chunks",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("result_version", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_chunks")),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE", name=op.f("fk_document_chunks_document_id_documents")),
        sa.ForeignKeyConstraint(["document_id", "page_number"], ["document_pages.document_id", "document_pages.page_number"], ondelete="CASCADE", name=op.f("fk_document_chunks_document_id_document_pages")),
        sa.ForeignKeyConstraint(["document_id", "result_version"], ["document_chunk_generations.document_id", "document_chunk_generations.result_version"], ondelete="CASCADE", name="fk_document_chunks_generation"),
        sa.UniqueConstraint("document_id", "ordinal", name="uq_document_chunks_document_ordinal"),
        sa.CheckConstraint("ordinal BETWEEN 0 AND 49999", name=op.f("ck_document_chunks_ordinal_bounded")),
        sa.CheckConstraint("page_number BETWEEN 1 AND 10000", name=op.f("ck_document_chunks_page_number_bounded")),
        sa.CheckConstraint("start_offset >= 0 AND end_offset > start_offset AND end_offset <= 1000000", name=op.f("ck_document_chunks_offsets_valid")),
        sa.CheckConstraint("length(text) = end_offset - start_offset AND length(text) <= 20000", name=op.f("ck_document_chunks_text_range_valid")),
    )


def downgrade():
    op.drop_table("document_chunks")
    op.drop_table("document_chunk_generations")
