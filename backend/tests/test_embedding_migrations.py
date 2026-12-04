"""SQLite actual migrations/constraints; PostgreSQL is compilation only."""
from io import StringIO
from pathlib import Path
from uuid import uuid4
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from app.models import Document,DocumentPage,DocumentChunk,DocumentChunkGeneration,DocumentChunkEmbedding as E,DocumentEmbeddingGeneration as G,FileCleanupTask,User,Workspace
from tests.test_document_chunks import chunks
from tests.test_document_embeddings import embeddings

BACKEND=Path(__file__).resolve().parents[1]
OLD='20261203_0005';NEW='20261203_0006'

def scripts():return ScriptDirectory.from_config(Config(str(BACKEND/'alembic.ini')))

def test_revision_native_vector_and_no_approximate_indexes():
    chain=scripts();assert chain.get_heads()==[NEW] and chain.get_revision(NEW).down_revision==OLD
    ddl=str(sa.schema.CreateTable(E.__table__).compile(dialect=postgresql.dialect()))
    assert 'public.VECTOR(1024)' in ddl and 'public.vector_norm' in ddl
    assert 'fk_chunk_embedding_source' in ddl and 'fk_chunk_embedding_generation' in ddl
    assert not any('hnsw' in str(i).lower() or 'ivfflat' in str(i).lower() for t in (E.__table__,G.__table__) for i in t.indexes)

def test_postgresql_offline_upgrade_downgrade_and_preconditions(monkeypatch):
    monkeypatch.setattr('psycopg.connect',lambda *a,**k:pytest.fail('no PG'))
    monkeypatch.setattr('app.db.session.get_engine',lambda:pytest.fail('no engine'))
    monkeypatch.setattr('app.embeddings.config.get_embedding_settings',lambda:pytest.fail('no provider config'))
    cfg=Config(str(BACKEND/'alembic.ini'),output_buffer=StringIO());command.upgrade(cfg,OLD+':'+NEW,sql=True)
    sql=cfg.output_buffer.getvalue()
    for text in ['public.VECTOR(1024)','DO $paperpilot$','END;\n$paperpilot$;','pg_catalog.pg_extension','pg_catalog.aclexplode','SET LOCAL search_path = public, pg_catalog','ADD CONSTRAINT uq_document_chunks_identity_version','ON DELETE CASCADE']:
        assert text in sql
    assert 'CREATE EXTENSION' not in sql and 'HNSW' not in sql and 'IVFFlat' not in sql
    cfg.output_buffer=StringIO();command.downgrade(cfg,NEW+':'+OLD,sql=True);down=cfg.output_buffer.getvalue()
    assert down.index('DROP TABLE document_chunk_embeddings')<down.index('DROP TABLE document_embedding_generations')
    assert 'DROP CONSTRAINT uq_document_chunks_identity_version' in down
    assert 'DROP EXTENSION' not in down and 'DROP TABLE document_chunks;' not in down

def test_sqlite_real_roundtrip_preserves_all_old_rows_and_fks(monkeypatch):
    engine=sa.create_engine('sqlite+pysqlite:///:memory:')
    @sa.event.listens_for(engine,'connect')
    def foreign_keys(dbapi,_):dbapi.execute('PRAGMA foreign_keys=ON')
    try:
        with engine.begin() as conn:
            ops=Operations(MigrationContext.configure(conn));chain=scripts()
            for rev in reversed(list(chain.walk_revisions())):
                if rev.revision==NEW:break
                monkeypatch.setattr(rev.module,'op',ops);rev.module.upgrade()
            uid,wid,did,version,run,cid=(uuid4() for _ in range(6))
            conn.execute(User.__table__.insert().values(id=uid,email='embedding-migration@example.test',password_hash='synthetic'))
            conn.execute(Workspace.__table__.insert().values(id=wid,owner_id=uid,name='migration'))
            conn.execute(Document.__table__.insert().values(id=did,workspace_id=wid,original_filename='a.pdf',storage_key='synthetic',file_size=1,sha256='a'*64,status='ready',parse_page_count=1,parse_has_text=True,parse_version='v1',parse_run_id=run))
            conn.execute(DocumentPage.__table__.insert().values(document_id=did,page_number=1,text='text'))
            conn.execute(DocumentChunkGeneration.__table__.insert().values(document_id=did,result_version=version,source_parse_version='v1',source_parse_run_id=run,source_fingerprint='a'*64,page_fingerprints=[],splitter_version='v1',config_fingerprint='b'*64,chunk_count=1))
            conn.execute(DocumentChunk.__table__.insert().values(id=cid,document_id=did,result_version=version,ordinal=0,page_number=1,start_offset=0,end_offset=4,text='text'))
            conn.execute(FileCleanupTask.__table__.insert().values(storage_key='cleanup'))
            tables=(User.__table__,Workspace.__table__,Document.__table__,DocumentPage.__table__,DocumentChunkGeneration.__table__,DocumentChunk.__table__,FileCleanupTask.__table__)
            def state():return [conn.execute(sa.select(t)).all() for t in tables]
            before=state();rev=chain.get_revision(NEW).module;monkeypatch.setattr(rev,'op',ops);rev.upgrade()
            assert state()==before and conn.exec_driver_sql('PRAGMA foreign_keys').scalar()==1
            ev=uuid4()
            conn.execute(G.__table__.insert().values(document_id=did,chunk_result_version=version,embedding_result_version=ev,provider='dashscope',model='text-embedding-v4',model_revision='app-v1',config_fingerprint='c'*64,input_fingerprint='d'*64,dimensions=1024,chunk_count=1,embedding_count=1))
            conn.execute(E.__table__.insert().values(chunk_id=cid,document_id=did,chunk_result_version=version,embedding_result_version=ev,embedding=[0.5]*1024))
            assert len(conn.execute(sa.select(E)).all())==1
            assert conn.exec_driver_sql('PRAGMA foreign_key_check').all()==[]
            rev.downgrade();assert state()==before
            assert 'document_chunk_embeddings' not in sa.inspect(conn).get_table_names()
            rev.upgrade();assert state()==before and conn.scalar(sa.select(sa.func.count()).select_from(E))==0
            assert conn.exec_driver_sql('PRAGMA foreign_key_check').all()==[]
    finally:engine.dispose()

@pytest.mark.parametrize('fault',['document','chunk_version','embedding_version','cross_document','duplicate'])
def test_source_and_generation_composite_fks(embeddings,fault):
    e=embeddings;first=e.create(('text',));second=e.create(('text',));e.call(first);e.call(second)
    with e.factory() as session:
        original=session.scalars(sa.select(E).where(E.document_id==first)).first()
        other=session.scalars(sa.select(E).where(E.document_id==second)).first()
        values=dict(chunk_id=original.chunk_id,document_id=original.document_id,chunk_result_version=original.chunk_result_version,embedding_result_version=original.embedding_result_version,embedding=[0.5]*1024)
    with pytest.raises(sa.exc.IntegrityError),e.factory.begin() as session:
        if fault!='duplicate':session.execute(sa.delete(E).where(E.chunk_id==original.chunk_id))
        if fault=='document':values['document_id']=uuid4()
        elif fault=='chunk_version':values['chunk_result_version']=uuid4()
        elif fault=='embedding_version':values['embedding_result_version']=uuid4()
        elif fault=='cross_document':values['chunk_id']=other.chunk_id
        session.execute(sa.insert(E).values(**values))

@pytest.mark.parametrize('values',[{'dimensions':512},{'embedding_count':0},{'chunk_count':513,'embedding_count':513},{'provider':'fake'},{'config_fingerprint':'bad'}])
def test_generation_checks(embeddings,values):
    e=embeddings;did=e.create(('text',));e.call(did)
    with pytest.raises(sa.exc.IntegrityError),e.factory.begin() as session:
        session.execute(sa.update(G).where(G.document_id==did).values(**values))

@pytest.mark.parametrize('value',[[0.0]*1024,[float('nan')]*1024,[1.0]*1023,[1e-100]*1024,[True]*1024])
def test_sqlite_adapter_preserves_vector_validation(embeddings,value):
    e=embeddings;did=e.create(('text',));e.call(did)
    with pytest.raises(sa.exc.StatementError),e.factory.begin() as session:
        session.execute(sa.update(E).where(E.document_id==did).values(embedding=value))


def test_new_migration_columns_constraints_and_indexes_match_orm(monkeypatch):
    from tests.test_migrations import record_upgrade,constraint_signature,DIALECT
    cfg=Config(str(BACKEND/'alembic.ini'),output_buffer=StringIO())
    tables,indexes,order=record_upgrade(cfg,scripts().get_revision(NEW).module,monkeypatch)
    assert order==['document_embedding_generations','document_chunk_embeddings']
    for model in (G,E):
        actual=tables[model.__tablename__];expected=model.__table__
        assert set(actual.c.keys())==set(expected.c.keys())
        for name in actual.c.keys():
            assert actual.c[name].nullable==expected.c[name].nullable
            assert actual.c[name].type.compile(dialect=DIALECT)==expected.c[name].type.compile(dialect=DIALECT)
        assert {constraint_signature(c) for c in actual.constraints}=={constraint_signature(c) for c in expected.constraints if c.name!='ck_document_chunk_embeddings_sqlite_vector_dimensions'}
    assert set(indexes)=={'ix_document_chunk_embeddings_document_id'}
