"""0004 SQL is compiled offline; actual DDL uses memory SQLite only."""
from io import StringIO
from pathlib import Path
from uuid import uuid4
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from app.models import Document, DocumentPage, FileCleanupTask, User, Workspace
from app.parsing.protocol import PARSER_VERSION

BACKEND = Path(__file__).resolve().parents[1]
REVISION = "20261203_0004"


def test_parse_revision_is_self_contained_and_offline_postgres_sql_is_bounded(monkeypatch):
    import ast
    config = Config(str(BACKEND/"alembic.ini"),output_buffer=StringIO())
    module = ScriptDirectory.from_config(config).get_revision(REVISION)
    tree = ast.parse(Path(module.path).read_text(encoding="utf-8"))
    assert not any(isinstance(node,ast.ImportFrom) and (node.module or "").startswith("app") for node in ast.walk(tree))
    monkeypatch.setattr("psycopg.connect",lambda *a,**k:pytest.fail("No PostgreSQL"))
    monkeypatch.setattr("sqlalchemy.create_engine",lambda *a,**k:pytest.fail("No engine"))
    monkeypatch.setattr("app.core.config.Settings.__init__",lambda *a,**k:pytest.fail("No settings"))
    command.upgrade(config,"20261201_0003:"+REVISION,sql=True)
    sql = config.output_buffer.getvalue()
    assert "ALTER TABLE documents ADD COLUMN parse_run_id UUID" in sql
    assert "CREATE TABLE document_pages" in sql and "PRIMARY KEY (document_id, page_number)" in sql
    assert "ON DELETE CASCADE" in sql and "TEXT NOT NULL" in sql
    assert "ck_documents_parse_error_allowed" in sql
    assert sql.count("CREATE TABLE ") == 1 and "DROP TABLE" not in sql
    reverse = Config(str(BACKEND/"alembic.ini"),output_buffer=StringIO())
    command.downgrade(reverse,REVISION+":20261201_0003",sql=True)
    down = reverse.output_buffer.getvalue()
    assert "DROP TABLE document_pages" in down
    assert "UPDATE documents SET status = 'pending' WHERE parse_run_id IS NOT NULL" in down
    assert "DROP COLUMN parse_run_id" in down
    assert "DROP TABLE documents" not in down and "DROP TABLE file_cleanup_tasks" not in down


def test_parse_revision_memory_upgrade_downgrade_reupgrade_and_cascade(monkeypatch):
    monkeypatch.setattr("psycopg.connect",lambda *a,**k:pytest.fail("No PostgreSQL"))
    engine = sa.create_engine("sqlite+pysqlite:///:memory:",hide_parameters=True)
    @sa.event.listens_for(engine,"connect")
    def foreign_keys(db,_): db.execute("PRAGMA foreign_keys=ON")
    scripts = ScriptDirectory.from_config(Config(str(BACKEND/"alembic.ini")))
    modules = [scripts.get_revision(value).module for value in ("20261120_0001","20261201_0002","20261201_0003",REVISION)]
    owner,space,doc,run = (uuid4() for _ in range(4))
    try:
        with engine.begin() as connection:
            ops = Operations(MigrationContext.configure(connection))
            for module in modules:
                monkeypatch.setattr(module,"op",ops)
            for module in modules[:3]: module.upgrade()
            connection.execute(User.__table__.insert().values(id=owner,email="parse@example.test",password_hash="synthetic"))
            connection.execute(Workspace.__table__.insert().values(id=space,owner_id=owner,name="Parse"))
            connection.execute(Document.__table__.insert().values(id=doc,workspace_id=space,original_filename="text.pdf",storage_key="a"*32,file_size=17,sha256="b"*64))
            connection.execute(FileCleanupTask.__table__.insert().values(storage_key="a"*32))
            modules[-1].upgrade()
            inspector = sa.inspect(connection)
            assert set(c["name"] for c in inspector.get_columns("documents")) == set(Document.__table__.c.keys())
            assert set(c["name"] for c in inspector.get_columns("document_pages")) == set(DocumentPage.__table__.c.keys())
            assert inspector.get_pk_constraint("document_pages")["constrained_columns"] == ["document_id","page_number"]
            assert {c["name"] for c in inspector.get_check_constraints("document_pages")} == {str(c.name) for c in DocumentPage.__table__.constraints if isinstance(c,sa.CheckConstraint)}
            assert {c["name"] for c in inspector.get_check_constraints("documents") if c["name"].startswith("ck_documents_parse_")} == {str(c.name) for c in Document.__table__.constraints if isinstance(c,sa.CheckConstraint) and str(c.name).startswith("ck_documents_parse_")}
            assert inspector.get_foreign_keys("document_pages")[0]["options"]["ondelete"] == "CASCADE"
            connection.execute(sa.update(Document).values(status="ready",parse_page_count=2,parse_has_text=True,parse_version=PARSER_VERSION,parse_run_id=run))
            connection.execute(DocumentPage.__table__.insert(),[dict(document_id=doc,page_number=1,text="hello"),dict(document_id=doc,page_number=2,text="")])
            for change in (dict(document_id=doc,page_number=1,text="duplicate"),
                           dict(document_id=doc,page_number=0,text="invalid"),
                           dict(document_id=uuid4(),page_number=3,text="missing")):
                with pytest.raises(IntegrityError),connection.begin_nested():
                    connection.execute(DocumentPage.__table__.insert().values(**change))
            assert connection.scalar(sa.select(sa.func.count()).select_from(DocumentPage)) == 2
            modules[-1].downgrade()
            assert "document_pages" not in sa.inspect(connection).get_table_names()
            assert not any(c["name"].startswith("parse_") for c in sa.inspect(connection).get_columns("documents"))
            assert connection.scalar(sa.select(Document.status)) == "pending"
            assert connection.scalar(sa.select(FileCleanupTask.storage_key)) == "a"*32
            modules[-1].upgrade()
            row = connection.execute(sa.select(Document.__table__)).mappings().one()
            assert row["id"] == doc and row["parse_run_id"] is None
            assert list(connection.scalars(sa.select(DocumentPage.page_number))) == []
            connection.execute(DocumentPage.__table__.insert().values(document_id=doc,page_number=1,text="restored"))
            connection.execute(sa.delete(Workspace).where(Workspace.id==space))
            assert list(connection.scalars(sa.select(Document.id))) == []
            assert list(connection.scalars(sa.select(DocumentPage.page_number))) == []
            assert connection.scalar(sa.select(FileCleanupTask.storage_key)) == "a"*32
    finally:
        engine.dispose()
