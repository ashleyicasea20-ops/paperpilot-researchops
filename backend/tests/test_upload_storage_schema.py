"""New outbox schema contracts; PostgreSQL is compilation-only."""
from io import StringIO
from pathlib import Path
from uuid import uuid4
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, event, inspect, select
from app.models import FileCleanupTask, User, Workspace, Document
from tests.test_migrations import record_upgrade, constraint_signature, compile_expression, DIALECT

BACKEND=Path(__file__).resolve().parents[1]

def test_cleanup_revision_is_exactly_the_independent_outbox_schema(monkeypatch):
    monkeypatch.setattr('sqlalchemy.engine.Engine.connect',lambda *a,**k:pytest.fail('No real engine'))
    config=Config(str(BACKEND/'alembic.ini'),output_buffer=StringIO())
    revision=ScriptDirectory.from_config(config).get_revision('20261201_0003').module
    tables,indexes,order=record_upgrade(config,revision,monkeypatch)
    assert order==['file_cleanup_tasks'] and indexes=={}
    actual=tables['file_cleanup_tasks'];expected=FileCleanupTask.__table__
    assert not actual.foreign_keys and not expected.foreign_keys
    assert set(actual.c.keys())==set(expected.c.keys())=={'storage_key','created_at','attempts','last_error'}
    for column in expected.c:
        migrated=actual.c[column.name]
        assert migrated.type.compile(dialect=DIALECT)==column.type.compile(dialect=DIALECT)
        assert migrated.nullable==column.nullable
        default=lambda c:None if c.server_default is None else compile_expression(c.server_default.arg)
        assert default(migrated)==default(column)
    assert {constraint_signature(c) for c in actual.constraints}=={constraint_signature(c) for c in expected.constraints}
    reverse=Config(str(BACKEND/'alembic.ini'),output_buffer=StringIO())
    command.downgrade(reverse,'20261201_0003:20261201_0002',sql=True)
    sql=reverse.output_buffer.getvalue()
    assert sql.count('DROP TABLE ')==1 and 'DROP TABLE file_cleanup_tasks;' in sql
    assert 'DROP TABLE documents' not in sql


def test_cleanup_revision_memory_roundtrip_retains_documents_and_has_no_workspace_fk(monkeypatch):
    monkeypatch.setattr('psycopg.connect',lambda *a,**k:pytest.fail('No PostgreSQL'))
    config=Config(str(BACKEND/'alembic.ini'))
    scripts=ScriptDirectory.from_config(config)
    engine=create_engine('sqlite+pysqlite:///:memory:')
    @event.listens_for(engine,'connect')
    def foreign_keys(db,_):db.execute('PRAGMA foreign_keys=ON')
    try:
        with engine.begin() as connection:
            ops=Operations(MigrationContext.configure(connection))
            modules=[scripts.get_revision(r).module for r in ('20261120_0001','20261201_0002','20261201_0003')]
            for module in modules:
                monkeypatch.setattr(module,'op',ops);module.upgrade()
            owner,space,doc=(uuid4() for _ in range(3))
            connection.execute(User.__table__.insert().values(id=owner,email='outbox@example.test',password_hash='synthetic'))
            connection.execute(Workspace.__table__.insert().values(id=space,owner_id=owner,name='Outbox'))
            connection.execute(Document.__table__.insert().values(id=doc,workspace_id=space,uploader_id=owner,original_filename='a.pdf',storage_key='a'*32,file_size=1,sha256='b'*64))
            connection.execute(FileCleanupTask.__table__.insert().values(storage_key='a'*32))
            task=connection.execute(select(FileCleanupTask.__table__)).mappings().one()
            assert task['attempts']==0 and task['last_error'] is None and task['created_at'] is not None
            assert inspect(connection).get_foreign_keys('file_cleanup_tasks')==[]
            modules[-1].downgrade()
            assert 'file_cleanup_tasks' not in inspect(connection).get_table_names()
            assert connection.scalar(select(Document.id))==doc
            modules[-1].upgrade()
            assert list(connection.scalars(select(FileCleanupTask.storage_key)))==[]
            assert connection.scalar(select(Document.id))==doc
    finally:engine.dispose()
