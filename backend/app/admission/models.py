"""Account policy is separate from RBAC; audit identities deliberately have no cascade FK."""
from datetime import datetime
from uuid import UUID,uuid4
from sqlalchemy import String,Integer,BigInteger,Boolean,DateTime,Uuid,ForeignKey,CheckConstraint,Index
from sqlalchemy.orm import Mapped,mapped_column
from app.db.base import Base

class Invite(Base):
    __tablename__='admission_invites'
    id:Mapped[UUID]=mapped_column(Uuid,primary_key=True,default=uuid4)
    digest:Mapped[str]=mapped_column(String(64),unique=True)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True))
    expires_at:Mapped[datetime]=mapped_column(DateTime(timezone=True))
    max_uses:Mapped[int]=mapped_column(Integer)
    uses:Mapped[int]=mapped_column(Integer,default=0)
    revoked:Mapped[bool]=mapped_column(Boolean,default=False)
    purpose:Mapped[str]=mapped_column(String(16),default='member')
    demo_days:Mapped[int]=mapped_column(Integer,default=7)
    embedding_limit:Mapped[int]=mapped_column(Integer,default=5)
    chat_limit:Mapped[int]=mapped_column(Integer,default=2)
    __table_args__=(CheckConstraint('uses >= 0 AND uses <= max_uses AND max_uses > 0',name='invite_uses_valid'),CheckConstraint("purpose IN ('member','demo') AND demo_days BETWEEN 1 AND 30 AND embedding_limit > 0 AND chat_limit > 0",name='invite_policy_valid'),)
class AccountGrant(Base):
    __tablename__='admission_accounts'
    user_id:Mapped[UUID]=mapped_column(Uuid,ForeignKey('users.id',ondelete='CASCADE'),primary_key=True)
    expires_at:Mapped[datetime]=mapped_column(DateTime(timezone=True))
    revoked:Mapped[bool]=mapped_column(Boolean,default=False)
    embedding_limit:Mapped[int]=mapped_column(Integer)
    chat_limit:Mapped[int]=mapped_column(Integer)
    __table_args__=(CheckConstraint('embedding_limit > 0 AND chat_limit > 0',name='demo_limits_positive'),)
class Counter(Base):
    __tablename__='admission_counters'
    scope:Mapped[str]=mapped_column(String(80),primary_key=True)
    window:Mapped[str]=mapped_column(String(16),primary_key=True)
    embedding:Mapped[int]=mapped_column(BigInteger,default=0)
    chat:Mapped[int]=mapped_column(BigInteger,default=0)
    input_bytes:Mapped[int]=mapped_column(BigInteger,default=0)
    output_tokens:Mapped[int]=mapped_column(BigInteger,default=0)
    __table_args__=(CheckConstraint('embedding >= 0 AND chat >= 0 AND input_bytes >= 0 AND output_tokens >= 0',name='counter_nonnegative'),)
class Control(Base):
    __tablename__='admission_controls'
    scope:Mapped[str]=mapped_column(String(16),primary_key=True)
    enabled:Mapped[bool]=mapped_column(Boolean,default=False)
class ModelCall(Base):
    __tablename__='model_calls'
    id:Mapped[UUID]=mapped_column(Uuid,primary_key=True,default=uuid4)
    user_id:Mapped[UUID]=mapped_column(Uuid)
    workspace_id:Mapped[UUID|None]=mapped_column(Uuid,nullable=True)
    operation:Mapped[str]=mapped_column(String(32))
    provider:Mapped[str]=mapped_column(String(32))
    model:Mapped[str]=mapped_column(String(64))
    kind:Mapped[str]=mapped_column(String(16))
    day:Mapped[str]=mapped_column(String(16))
    input_bytes:Mapped[int]=mapped_column(BigInteger)
    output_tokens:Mapped[int]=mapped_column(Integer)
    items:Mapped[int]=mapped_column(Integer)
    status:Mapped[str]=mapped_column(String(24))
    failure:Mapped[str|None]=mapped_column(String(32),nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True))
    completed_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    usage:Mapped[str|None]=mapped_column(String(256),nullable=True)
    __table_args__=(Index('ix_model_calls_user_day','user_id','day'),Index('ix_model_calls_status','status','created_at'),CheckConstraint("kind IN ('embedding','chat') AND status IN ('reserved','possibly_sent','succeeded','released_unsent','failed_may_bill','reconcile') AND input_bytes >= 0 AND output_tokens >= 0 AND items > 0",name='call_valid'),)
class RateWindow(Base):
    __tablename__='admission_rates'
    key:Mapped[str]=mapped_column(String(64),primary_key=True)
    bucket:Mapped[int]=mapped_column(BigInteger,primary_key=True)
    count:Mapped[int]=mapped_column(Integer,default=0)
    __table_args__=(CheckConstraint('count >= 0',name='rate_nonnegative'),Index('ix_admission_rates_bucket','bucket'),)
