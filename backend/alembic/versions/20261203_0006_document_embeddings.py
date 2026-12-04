"""Source-bound embedding generations. Requires an operator-managed pgvector.

Revision ID: 20261203_0006
Revises: 20261203_0005
No extension installation, external request, or application import is performed.
SQLite uses JSON and a unique index explicitly for offline semantic testing.
"""
from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import VECTOR

revision="20261203_0006"
down_revision="20261203_0005"
branch_labels=depends_on=None
UNIQUE="uq_document_chunks_identity_version"

class PublicVector(VECTOR):
    cache_ok=True
    def get_col_spec(self,**kw): return "public.VECTOR(1024)"

PRECHECK = """
DO $paperpilot$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON n.oid=e.extnamespace
        JOIN pg_catalog.pg_type t ON t.typnamespace=n.oid AND t.typname='vector'
        JOIN pg_catalog.pg_depend d ON d.objid=t.oid
            AND d.classid='pg_catalog.pg_type'::pg_catalog.regclass
            AND d.refclassid='pg_catalog.pg_extension'::pg_catalog.regclass
            AND d.refobjid=e.oid AND d.deptype='e'
        WHERE e.extname='vector' AND n.nspname='public'
    ) THEN
        RAISE EXCEPTION 'PaperPilot requires operator-enabled vector extension in trusted public schema';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace n,
        LATERAL pg_catalog.aclexplode(COALESCE(n.nspacl,pg_catalog.acldefault('n',n.nspowner))) a
        WHERE n.nspname='public' AND a.grantee=0 AND a.privilege_type='CREATE'
    ) OR NOT pg_catalog.has_schema_privilege(current_user,'public','USAGE')
      OR NOT pg_catalog.has_schema_privilege(current_user,'public','CREATE') THEN
        RAISE EXCEPTION 'PaperPilot requires trusted public schema and migration role USAGE/CREATE';
    END IF;
END;
$paperpilot$;
"""

def upgrade():
    pg=op.get_context().dialect.name=="postgresql"
    if pg:
        op.execute(PRECHECK)
        op.execute("SET LOCAL search_path = public, pg_catalog")
        op.create_unique_constraint(UNIQUE,"document_chunks",["id","document_id","result_version"])
    else:
        if op.get_context().dialect.name!="sqlite": raise RuntimeError("Unsupported migration dialect")
        # An indexed unique key is a valid SQLite composite FK parent. This
        # avoids recreating a live parent table and cascading away source rows.
        op.create_index(UNIQUE,"document_chunks",["id","document_id","result_version"],unique=True)
    op.create_table("document_embedding_generations",
        sa.Column("document_id",sa.Uuid(),nullable=False),
        sa.Column("chunk_result_version",sa.Uuid(),nullable=False),
        sa.Column("embedding_result_version",sa.Uuid(),nullable=False),
        sa.Column("provider",sa.String(32),nullable=False),
        sa.Column("model",sa.String(64),nullable=False),
        sa.Column("model_revision",sa.String(64),nullable=False),
        sa.Column("config_fingerprint",sa.String(64),nullable=False),
        sa.Column("input_fingerprint",sa.String(64),nullable=False),
        sa.Column("dimensions",sa.Integer(),nullable=False),
        sa.Column("chunk_count",sa.Integer(),nullable=False),
        sa.Column("embedding_count",sa.Integer(),nullable=False),
        sa.Column("generated_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.PrimaryKeyConstraint("document_id",name=op.f("pk_document_embedding_generations")),
        sa.ForeignKeyConstraint(["document_id","chunk_result_version"],["document_chunk_generations.document_id","document_chunk_generations.result_version"],ondelete="CASCADE",name="fk_embedding_generation_chunk_generation"),
        sa.UniqueConstraint("document_id","chunk_result_version","embedding_result_version",name="uq_embedding_generation_versions"),
        sa.CheckConstraint("dimensions = 1024",name=op.f("ck_document_embedding_generations_dimensions_fixed")),
        sa.CheckConstraint("embedding_count = chunk_count AND chunk_count BETWEEN 0 AND 512",name=op.f("ck_document_embedding_generations_counts_valid")),
        sa.CheckConstraint("length(config_fingerprint) = 64 AND length(input_fingerprint) = 64",name=op.f("ck_document_embedding_generations_fingerprints_valid")),
        sa.CheckConstraint("provider = 'dashscope' AND model = 'text-embedding-v4' AND length(model_revision) BETWEEN 1 AND 64",name=op.f("ck_document_embedding_generations_identity_valid")),
    )
    op.create_table("document_chunk_embeddings",
        sa.Column("chunk_id",sa.Uuid(),nullable=False),
        sa.Column("document_id",sa.Uuid(),nullable=False),
        sa.Column("chunk_result_version",sa.Uuid(),nullable=False),
        sa.Column("embedding_result_version",sa.Uuid(),nullable=False),
        sa.Column("embedding",PublicVector(1024) if pg else sa.JSON(),nullable=False),
        sa.PrimaryKeyConstraint("chunk_id",name=op.f("pk_document_chunk_embeddings")),
        sa.ForeignKeyConstraint(["chunk_id","document_id","chunk_result_version"],["document_chunks.id","document_chunks.document_id","document_chunks.result_version"],ondelete="CASCADE",name="fk_chunk_embedding_source"),
        sa.ForeignKeyConstraint(["document_id","chunk_result_version","embedding_result_version"],["document_embedding_generations.document_id","document_embedding_generations.chunk_result_version","document_embedding_generations.embedding_result_version"],ondelete="CASCADE",name="fk_chunk_embedding_generation"),
        sa.CheckConstraint("public.vector_dims(embedding) = 1024 AND public.vector_norm(embedding) > 0" if pg else "json_array_length(embedding) = 1024",name=op.f("ck_document_chunk_embeddings_vector_valid" if pg else "ck_document_chunk_embeddings_sqlite_vector_dimensions")),
    )
    op.create_index("ix_document_chunk_embeddings_document_id","document_chunk_embeddings",["document_id"])

def downgrade():
    pg=op.get_context().dialect.name=="postgresql"
    if pg: op.execute("SET LOCAL search_path = public, pg_catalog")
    op.drop_index("ix_document_chunk_embeddings_document_id",table_name="document_chunk_embeddings")
    op.drop_table("document_chunk_embeddings")
    op.drop_table("document_embedding_generations")
    if pg: op.drop_constraint(UNIQUE,"document_chunks",type_="unique")
    else: op.drop_index(UNIQUE,table_name="document_chunks")
