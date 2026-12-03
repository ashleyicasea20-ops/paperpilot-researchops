"""Execute both revisions only against an explicit ephemeral SQLite database."""

from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import Table, MetaData, create_engine, delete, event, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.models import Document, User, Workspace, WorkspaceMember


def test_document_revision_roundtrip_preserves_existing_data_and_enforces_new_contract(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Migration roundtrip permits memory SQLite only")

    monkeypatch.setattr("psycopg.connect", forbidden)
    monkeypatch.setattr("app.db.session.get_engine", forbidden)
    backend = Path(__file__).resolve().parents[1]
    scripts = ScriptDirectory.from_config(Config(str(backend / "alembic.ini")))
    initial = scripts.get_revision("20261120_0001").module
    documents = scripts.get_revision("20261201_0002").module
    engine = create_engine("sqlite+pysqlite:///:memory:", hide_parameters=True)

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    try:
        with engine.begin() as connection:
            assert connection.scalar(text("PRAGMA foreign_keys")) == 1
            operations = Operations(MigrationContext.configure(connection))
            monkeypatch.setattr(initial, "op", operations)
            monkeypatch.setattr(documents, "op", operations)
            initial.upgrade()
            owner, uploader, space_a, space_b = (uuid4() for _ in range(4))
            connection.execute(User.__table__.insert(), [
                dict(id=owner, email="migration-owner@example.test", password_hash="synthetic"),
                dict(id=uploader, email="migration-uploader@example.test", password_hash="synthetic"),
            ])
            connection.execute(Workspace.__table__.insert(), [
                dict(id=space_a, owner_id=owner, name="A"), dict(id=space_b, owner_id=owner, name="B"),
            ])
            connection.execute(WorkspaceMember.__table__.insert().values(workspace_id=space_a, user_id=uploader))
            documents.upgrade()
            assert set(inspect(connection).get_table_names()) == {"users", "workspaces", "workspace_members", "documents"}
            rows = [(uuid4(), space_a, "independent-a"), (uuid4(), space_b, "independent-b")]
            for doc_id, space_id, key in rows:
                # Raw SQL exercises the migration's server defaults, without
                # metadata.create_all or SQLAlchemy's client-side defaults.
                connection.execute(text(
                    "INSERT INTO documents (id, workspace_id, uploader_id, original_filename, storage_key, file_size, sha256) "
                    "VALUES (:id, :workspace, :uploader, :filename, :key, :size, :sha)"
                ), dict(id=doc_id.hex, workspace=space_id.hex, uploader=uploader.hex,
                        filename="paper.pdf", key=key, size=17, sha="a" * 64))
            frozen_documents = Table("documents", MetaData(), autoload_with=connection)
            state = connection.execute(select(frozen_documents)).mappings().all()
            assert len(state) == 2 and all(row["status"] == "pending" for row in state)
            assert all(row["created_at"] is not None and row["updated_at"] is not None for row in state)
            assert {i["name"] for i in inspect(connection).get_indexes("documents")} == {
                "ix_documents_uploader_id", "ix_documents_workspace_id_created_at_id",
            }
            for change in (dict(sha256="a" * 64), dict(sha256="b" * 64, storage_key="independent-a"),
                           dict(sha256="z" * 64), dict(sha256="b" * 64, file_size=0),
                           dict(sha256="b" * 64, status="unapproved")):
                values = dict(id=uuid4(), workspace_id=space_a, uploader_id=uploader,
                              original_filename="other.pdf", storage_key="other", file_size=18, sha256="b" * 64)
                values.update(change)
                with pytest.raises(IntegrityError), connection.begin_nested():
                    connection.execute(Document.__table__.insert().values(**values))
            connection.execute(delete(User).where(User.id == uploader))
            assert all(value is None for value in connection.scalars(select(Document.uploader_id)))
            assert len(connection.execute(select(Document.id)).all()) == 2
            connection.execute(delete(Workspace).where(Workspace.id == space_a))
            assert list(connection.scalars(select(Document.workspace_id))) == [space_b]
            documents.downgrade()
            assert set(inspect(connection).get_table_names()) == {"users", "workspaces", "workspace_members"}
            assert list(connection.scalars(select(Workspace.id))) == [space_b]
            assert list(connection.scalars(select(User.id))) == [owner]
            documents.upgrade()
            assert list(connection.scalars(select(Document.id))) == []
            assert list(connection.scalars(select(Workspace.id))) == [space_b]
    finally:
        engine.dispose()
