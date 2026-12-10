"""Only the new QA/ordinary mixed admission boundary; real isolated PostgreSQL."""
import os
from types import SimpleNamespace
import pytest
from sqlalchemy import select,func
from tests.test_admission_pg import pg,compete
from app.admission import service as admission
from app.admission.config import policy
from app.admission.models import ModelCall,Counter

pytestmark=pytest.mark.skipif(os.getenv('PAPERPILOT_ADMISSION_PG_TEST')!='1',reason='Explicit isolated PostgreSQL required')


def test_concurrent_qa_and_ordinary_embedding_chat_share_last_execution_slot(pg,monkeypatch):
    factory,users=pg
    monkeypatch.setenv('PAPERPILOT_ADMISSION_CONCURRENT_CALLS','1');policy.cache_clear()
    cfg=SimpleNamespace(model='fake',max_output_tokens=5)
    def work(i):
        if i%3==0:return admission.reserve_pair(users[i],None,3,10,cfg,cfg)
        return admission.reserve(users[i],None,'ordinary','embedding' if i%3==1 else 'chat','fake','fake',3)
    results=compete(work)
    winners=[v for v in results if v is not False];assert len(winners)==1
    expected=2 if isinstance(winners[0],tuple) else 1
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(ModelCall))==expected
        life=s.get(Counter,('global','lifetime'));assert life.embedding+life.chat==expected
