"""Real PostgreSQL multi-connection admission tests in a dedicated container DB."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from types import SimpleNamespace
import os
import pytest
from sqlalchemy import select,delete,func
from app.admission import service as a
from app.admission.config import policy,AdmissionError
from app.admission.models import Control,Counter,ModelCall,RateWindow,Invite,AccountGrant
from app.models import User

pytestmark=pytest.mark.skipif(os.getenv('PAPERPILOT_ADMISSION_PG_TEST')!='1',reason='Explicit isolated PostgreSQL required')
@pytest.fixture
def pg(monkeypatch):
    from deploy.entrypoint import load_secrets
    if not os.getenv("DB_PASSWORD"):load_secrets()
    from app.core.config import get_settings
    from app.db.session import get_engine,get_session_factory
    assert get_settings().db_name.startswith('paperpilot_c1_') and get_settings().db_host=='postgres'
    monkeypatch.setenv('PAPERPILOT_RUNTIME','acceptance');policy.cache_clear();factory=get_session_factory()
    with factory.begin() as s:
        for m in (ModelCall,Counter,RateWindow,AccountGrant,Invite):s.execute(delete(m))
        for row in s.scalars(select(Control)):row.enabled=True
        users=[]
        for i in range(8):
            u=User(email=str(uuid4())+'@example.com',password_hash='synthetic-only');s.add(u);s.flush();users.append(u.id)
    yield factory,users
    with factory.begin() as s:
        for m in (ModelCall,Counter,RateWindow,AccountGrant,Invite):s.execute(delete(m))
        for row in s.scalars(select(Control)):row.enabled=False
        s.execute(delete(User).where(User.id.in_(users)))
    policy.cache_clear()

def compete(work,n=8):
    barrier=Barrier(n)
    def task(i):
        barrier.wait()
        try:return work(i)
        except AdmissionError:return False
    with ThreadPoolExecutor(max_workers=n) as pool:return list(pool.map(task,range(n)))

def test_concurrent_invite_single_use(pg):
    factory,users=pg
    with factory.begin() as s:identifier,code=a.create_invite(s)
    def use(i):
        with factory.begin() as s:
            a.redeem(s,SimpleNamespace(get_secret_value=lambda:code))
            user=User(email=str(uuid4())+'@example.com',password_hash='synthetic');s.add(user);s.flush();s.delete(user)
        return True
    results=compete(use);assert results.count(True)==1
    with factory() as s:assert s.get(Invite,identifier).uses==1

@pytest.mark.parametrize('global_limit',[False,True])
def test_concurrent_last_budget(pg,monkeypatch,global_limit):
    factory,users=pg
    monkeypatch.setenv('PAPERPILOT_ADMISSION_GLOBAL_EMBEDDING' if global_limit else 'PAPERPILOT_ADMISSION_USER_EMBEDDING','1');policy.cache_clear()
    def consume(i):
        identifier=a.reserve(users[i] if global_limit else users[0],None,'race','embedding','fake','fake',3);a.mark_sent(identifier);a.settle(identifier,success=True);return True
    results=compete(consume);assert results.count(True)==1
    with factory() as s:
        assert s.get(Counter,('global','lifetime')).embedding==1
        assert s.scalar(select(func.count()).select_from(ModelCall))==1
        assert sum(s.scalars(select(Counter.embedding).where(Counter.scope!='global')))==1

def test_reservation_rollback_does_not_increment(pg,monkeypatch):
    factory,users=pg
    original=a.locked_counters
    def broken(*args,**kw):original(*args,**kw);raise RuntimeError('synthetic transaction fault')
    monkeypatch.setattr(a,'locked_counters',broken)
    with pytest.raises(AdmissionError):a.reserve(users[0],None,'test','embedding','fake','fake',3)
    with factory() as s:assert s.scalar(select(func.count()).select_from(Counter))==0 and s.scalar(select(func.count()).select_from(ModelCall))==0

def test_unconfirmed_survives_engine_restart(pg):
    factory,users=pg;identifier=a.reserve(users[0],None,'crash','embedding','fake','fake',3);a.mark_sent(identifier)
    from app.db.session import get_engine
    get_engine().dispose()
    with factory() as s:assert s.get(ModelCall,identifier).status=='possibly_sent' and s.get(Counter,('global','lifetime')).embedding==1

def test_rate_shared_connections(pg):
    factory,users=pg
    def consume(i):a.rate_limit('f'*64,1);return True
    assert compete(consume).count(True)==1
    with factory() as s:assert s.get(RateWindow,('f'*64,int(a.now().timestamp())//policy().rate_window_seconds)).count==1
