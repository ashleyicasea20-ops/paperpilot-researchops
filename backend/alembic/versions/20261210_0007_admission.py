"""Production admission, immutable audit identities and durable circuit state."""
from alembic import op
import sqlalchemy as sa
revision='20261210_0007'
down_revision='20261203_0006'
branch_labels=depends_on=None

def upgrade():
    op.create_table('admission_invites',sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('digest',sa.String(64),nullable=False,unique=True),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('expires_at',sa.DateTime(timezone=True),nullable=False),sa.Column('max_uses',sa.Integer(),nullable=False),sa.Column('uses',sa.Integer(),nullable=False),sa.Column('revoked',sa.Boolean(),nullable=False),sa.Column('purpose',sa.String(16),nullable=False),sa.Column('demo_days',sa.Integer(),nullable=False),sa.Column('embedding_limit',sa.Integer(),nullable=False),sa.Column('chat_limit',sa.Integer(),nullable=False),sa.CheckConstraint('uses >= 0 AND uses <= max_uses AND max_uses > 0',name='invite_uses_valid'),sa.CheckConstraint("purpose IN ('member','demo') AND demo_days BETWEEN 1 AND 30 AND embedding_limit > 0 AND chat_limit > 0",name='invite_policy_valid'))
    op.create_table('admission_accounts',sa.Column('user_id',sa.Uuid(),sa.ForeignKey('users.id',ondelete='CASCADE'),primary_key=True),sa.Column('expires_at',sa.DateTime(timezone=True),nullable=False),sa.Column('revoked',sa.Boolean(),nullable=False),sa.Column('embedding_limit',sa.Integer(),nullable=False),sa.Column('chat_limit',sa.Integer(),nullable=False),sa.CheckConstraint('embedding_limit > 0 AND chat_limit > 0',name='demo_limits_positive'))
    op.create_table('admission_controls',sa.Column('scope',sa.String(16),primary_key=True),sa.Column('enabled',sa.Boolean(),nullable=False))
    op.bulk_insert(sa.table('admission_controls',sa.column('scope',sa.String()),sa.column('enabled',sa.Boolean())),[dict(scope=n,enabled=False) for n in ('all','embedding','chat','rate')])
    op.create_table('admission_counters',sa.Column('scope',sa.String(80),primary_key=True),sa.Column('window',sa.String(16),primary_key=True),*[sa.Column(n,sa.BigInteger(),nullable=False) for n in ('embedding','chat','input_bytes','output_tokens')],sa.CheckConstraint('embedding >= 0 AND chat >= 0 AND input_bytes >= 0 AND output_tokens >= 0',name='counter_nonnegative'))
    op.create_table('model_calls',sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('user_id',sa.Uuid(),nullable=False),sa.Column('workspace_id',sa.Uuid(),nullable=True),sa.Column('operation',sa.String(32),nullable=False),sa.Column('provider',sa.String(32),nullable=False),sa.Column('model',sa.String(64),nullable=False),sa.Column('kind',sa.String(16),nullable=False),sa.Column('day',sa.String(16),nullable=False),sa.Column('input_bytes',sa.BigInteger(),nullable=False),sa.Column('output_tokens',sa.Integer(),nullable=False),sa.Column('items',sa.Integer(),nullable=False),sa.Column('status',sa.String(24),nullable=False),sa.Column('failure',sa.String(32),nullable=True),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('completed_at',sa.DateTime(timezone=True),nullable=True),sa.Column('usage',sa.String(256),nullable=True),sa.CheckConstraint("kind IN ('embedding','chat') AND status IN ('reserved','possibly_sent','succeeded','released_unsent','failed_may_bill','reconcile') AND input_bytes >= 0 AND output_tokens >= 0 AND items > 0",name='call_valid'))
    op.create_index('ix_model_calls_user_day','model_calls',['user_id','day']);op.create_index('ix_model_calls_status','model_calls',['status','created_at'])
    op.create_table('admission_rates',sa.Column('key',sa.String(64),primary_key=True),sa.Column('bucket',sa.BigInteger(),primary_key=True),sa.Column('count',sa.Integer(),nullable=False),sa.CheckConstraint('count >= 0',name='rate_nonnegative'))
    op.create_index('ix_admission_rates_bucket','admission_rates',['bucket'])

def downgrade():
    # Explicit operator downgrade loses new admission data; never used to reset budgets.
    for name in ('admission_rates','model_calls','admission_counters','admission_controls','admission_accounts','admission_invites'):op.drop_table(name)
