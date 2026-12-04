"""Actual SQLite migration/constraints + PostgreSQL SQL compilation only."""
from io import StringIO
from pathlib import Path
from uuid import uuid4
import hashlib
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from app.models import Document, DocumentPage, DocumentChunk, DocumentChunkGeneration, FileCleanupTask, User, Workspace
from tests.test_document_chunks import chunks
from tests.test_migrations import constraint_signature, record_upgrade, DIALECT

BACKEND=Path(__file__).resolve().parents[1]
NEW="20261203_0005"
OLD="20261203_0004"


def test_chunk_orm_and_migration_match(monkeypatch):
    config=Config(str(BACKEND/"alembic.ini"),output_buffer=StringIO())
    scripts=ScriptDirectory.from_config(config)
    tables,_,order=record_upgrade(config,scripts.get_revision(NEW).module,monkeypatch)
    assert order==["document_chunk_generations","document_chunks"]
    for name,table in tables.items():
        orm=DocumentChunk.__table__ if name=="document_chunks" else DocumentChunkGeneration.__table__
        assert set(table.c.keys())==set(orm.c.keys())
        for col in orm.c:
            actual=table.c[col.name]
            assert actual.type.compile(dialect=DIALECT)==col.type.compile(dialect=DIALECT)
            assert actual.nullable==col.nullable
        # The additional identity/version key is introduced by 0006, never by rewriting 0005.
        assert {constraint_signature(c) for c in table.constraints}=={constraint_signature(c) for c in orm.constraints if str(c.name)!="uq_document_chunks_identity_version"}


def test_offline_upgrade_and_downgrade_are_self_contained(monkeypatch):
    def forbidden(*a,**kw):raise AssertionError("No network or settings allowed")
    monkeypatch.setattr("psycopg.connect",forbidden)
    monkeypatch.setattr("app.db.session.get_engine",forbidden)
    config=Config(str(BACKEND/"alembic.ini"),output_buffer=StringIO())
    command.upgrade(config,f"{OLD}:{NEW}",sql=True)
    sql=config.output_buffer.getvalue()
    assert sql.count("CREATE TABLE ")==2 and sql.count("ON DELETE CASCADE")==4
    assert "FOREIGN KEY(document_id, page_number) REFERENCES document_pages" in sql
    config.output_buffer=StringIO();command.downgrade(config,f"{NEW}:{OLD}",sql=True)
    sql=config.output_buffer.getvalue()
    assert sql.index("DROP TABLE document_chunks;")<sql.index("DROP TABLE document_chunk_generations;")
    assert "DROP TABLE documents;" not in sql and "UPDATE documents" not in sql


def test_actual_sqlite_old_data_upgrade_downgrade_reupgrade(monkeypatch):
    scripts=ScriptDirectory.from_config(Config(str(BACKEND/"alembic.ini")))
    engine=sa.create_engine("sqlite+pysqlite:///:memory:")
    @sa.event.listens_for(engine,"connect")
    def fk(conn,_):conn.execute("PRAGMA foreign_keys=ON")
    try:
        with engine.begin() as conn:
            ops=Operations(MigrationContext.configure(conn))
            for revision in reversed(list(scripts.walk_revisions(base="base", head=OLD))):
                monkeypatch.setattr(revision.module,"op",ops);revision.module.upgrade()
            uid,wid,did,version,run=(uuid4() for _ in range(5))
            conn.execute(User.__table__.insert().values(id=uid,email="chunk-migration@example.test",password_hash="synthetic"))
            conn.execute(Workspace.__table__.insert().values(id=wid,owner_id=uid,name="migration"))
            conn.execute(Document.__table__.insert().values(id=did,workspace_id=wid,original_filename="a.pdf",storage_key="a",file_size=1,sha256="a"*64,status="ready",parse_page_count=1,parse_has_text=True,parse_version="v1",parse_run_id=run))
            conn.execute(DocumentPage.__table__.insert().values(document_id=did,page_number=1,text="page"))
            conn.execute(FileCleanupTask.__table__.insert().values(storage_key="cleanup"))
            old_tables=(Document.__table__,DocumentPage.__table__,FileCleanupTask.__table__)
            def state():return [conn.execute(sa.select(t)).all() for t in old_tables]
            before=state();revision=scripts.get_revision(NEW).module;monkeypatch.setattr(revision,"op",ops)
            revision.upgrade();assert state()==before
            assert conn.scalar(sa.select(sa.func.count()).select_from(DocumentChunkGeneration))==0
            conn.execute(DocumentChunkGeneration.__table__.insert().values(document_id=did,result_version=version,source_parse_version="v1",source_parse_run_id=run,source_fingerprint="a"*64,page_fingerprints=[],splitter_version="v1",config_fingerprint="b"*64,chunk_count=1))
            conn.execute(DocumentChunk.__table__.insert().values(id=uuid4(),document_id=did,result_version=version,ordinal=0,page_number=1,start_offset=0,end_offset=4,text="page"))
            revision.downgrade();assert state()==before
            assert "document_chunks" not in sa.inspect(conn).get_table_names()
            revision.upgrade();assert state()==before
            assert conn.scalar(sa.select(sa.func.count()).select_from(DocumentChunk))==0
            assert conn.scalar(sa.select(sa.func.count()).select_from(DocumentChunkGeneration))==0
    finally:engine.dispose()


@pytest.mark.parametrize("change",[dict(document_id=uuid4()),dict(page_number=99),dict(page_number=0),dict(start_offset=-1),dict(end_offset=0),dict(text="wrong length"),dict(ordinal=0),dict(ordinal=-1),dict(result_version=uuid4())])
def test_actual_constraints_reject_invalid_rows(chunks,change):
    did=chunks.create(("text",));chunks.call(did)
    with chunks.factory() as session:
        gen=session.get(DocumentChunkGeneration,did)
        values=dict(id=uuid4(),document_id=did,result_version=gen.result_version,ordinal=1,page_number=1,start_offset=0,end_offset=4,text="text")
    values.update(change)
    with pytest.raises(sa.exc.IntegrityError),chunks.factory.begin() as session:
        session.execute(sa.insert(DocumentChunk).values(**values))


def test_composite_page_source_cannot_cross_documents(chunks):
    first=chunks.create(("text",));second=chunks.create(("text","only second page"))
    chunks.call(first)
    with chunks.factory() as session:version=session.get(DocumentChunkGeneration,first).result_version
    with pytest.raises(sa.exc.IntegrityError),chunks.factory.begin() as session:
        session.execute(sa.insert(DocumentChunk).values(id=uuid4(),document_id=first,result_version=version,ordinal=1,page_number=2,start_offset=0,end_offset=4,text="only"))


@pytest.mark.parametrize("kind",["document","workspace","page"])
def test_actual_fk_cascades(chunks,kind):
    did=chunks.create();chunks.call(did)
    with chunks.factory.begin() as s:
        if kind=="document":s.delete(s.get(Document,did))
        elif kind=="workspace":s.execute(sa.delete(Workspace).where(Workspace.id==chunks.tenants.spaces["A"]))
        else:s.execute(sa.delete(DocumentPage).where(DocumentPage.document_id==did))
    metadata,rows=chunks.state(did)
    assert rows==[]
    assert (metadata is not None)==(kind=="page")
    if kind=="page":assert chunks.call(did,"get").json()=={"detail":"chunk_result_stale"}
