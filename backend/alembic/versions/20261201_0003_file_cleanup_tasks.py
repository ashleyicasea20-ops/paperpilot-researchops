"""Add durable file cleanup candidates, without Workspace foreign keys.
Revision ID: 20261201_0003
Revises: 20261201_0002
Downgrade loses pending cleanup intent; drain/reconcile before downgrade.
"""
from alembic import op
import sqlalchemy as sa
revision = "20261201_0003"
down_revision = "20261201_0002"
branch_labels = depends_on = None

WHITESPACE_CHARACTERS = (
    " \t\n\r\v\f\u0085\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)

def upgrade():
    op.create_table("file_cleanup_tasks",
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.String(32), nullable=True),
        sa.PrimaryKeyConstraint("storage_key", name=op.f("pk_file_cleanup_tasks")),
        sa.CheckConstraint(sa.and_(sa.func.length(sa.func.trim(sa.column("storage_key"), WHITESPACE_CHARACTERS)) > 0, sa.func.length(sa.column("storage_key")) <= 512), name=op.f("ck_file_cleanup_tasks_storage_key_valid")),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_file_cleanup_tasks_attempts_nonnegative")),
        sa.CheckConstraint("last_error IS NULL OR last_error IN ('storage_error', 'invalid_key', 'referenced_missing')", name=op.f("ck_file_cleanup_tasks_last_error_allowed")),
    )

def downgrade():
    op.drop_table("file_cleanup_tasks")
