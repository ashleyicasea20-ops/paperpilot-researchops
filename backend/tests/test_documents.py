"""Stage 04A metadata and deletion contracts using isolated memory SQLite.

These tests validate database records only. Storage keys are inert synthetic
identifiers; no object storage, file creation/removal, or PostgreSQL is used.
"""

from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import BigInteger, DateTime, String, UniqueConstraint, delete, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.dialects import postgresql

from app.db.base import Base
from app.models import Document, User, Workspace, WorkspaceMember


@pytest.fixture
def document_session(workspace_database, workspace_tenants):
    with workspace_database() as session:
        yield session


def values(tenants, *, workspace="A", uploader="C", **overrides):
    data = {
        "workspace_id": tenants.spaces[workspace],
        "uploader_id": tenants.users[uploader] if uploader is not None else None,
        "original_filename": "synthetic-paper.pdf",
        "storage_key": "synthetic-documents/" + uuid4().hex,
        "file_size": 1024,
        "sha256": "a" * 64,
    }
    data.update(overrides)
    return data


def seed_documents(factory, tenants):
    """Two records in A, one in B; no shared external-object identifier."""
    old = datetime(2001, 1, 1, tzinfo=timezone.utc)
    ids = {name: uuid4() for name in ("A", "A-other", "B")}
    with factory.begin() as session:
        session.add_all([
            Document(**values(tenants, id=ids["A"], created_at=old, updated_at=old)),
            Document(**values(tenants, uploader="D", id=ids["A-other"], sha256="b" * 64,
                              created_at=old, updated_at=old)),
            Document(**values(tenants, workspace="B", id=ids["B"], created_at=old, updated_at=old)),
        ])
    return ids


def rows(factory):
    with factory() as session:
        return {row.id: tuple(row) for row in session.execute(select(
            Document.id, Document.workspace_id, Document.uploader_id,
            Document.original_filename, Document.storage_key, Document.file_size,
            Document.sha256, Document.status, Document.created_at, Document.updated_at,
        ))}


def test_document_metadata_has_named_constraints_types_and_defaults():
    table = Document.__table__
    assert table.metadata is Base.metadata
    assert set(table.c.keys()) == {
        "id", "workspace_id", "uploader_id", "original_filename", "storage_key",
        "file_size", "sha256", "status", "created_at", "updated_at",
        "parse_page_count", "parse_has_text", "parse_version", "parse_error", "parse_run_id",
    }
    assert all(c.name for c in table.constraints)
    assert {c.name for c in table.c if c.nullable} == {"uploader_id", "parse_page_count", "parse_has_text", "parse_version", "parse_error", "parse_run_id"}
    for name, size in (("original_filename", 255), ("storage_key", 512), ("sha256", 64), ("status", 16)):
        assert isinstance(table.c[name].type, String)
        assert table.c[name].type.length == size
    assert isinstance(table.c.file_size.type, BigInteger)
    for name in ("created_at", "updated_at"):
        assert isinstance(table.c[name].type, DateTime)
        assert table.c[name].type.timezone is True
        assert table.c[name].server_default is not None
    assert table.c.updated_at.onupdate is not None
    assert table.c.id.default is not None and table.c.id.server_default is None
    assert table.c.status.default.arg == "pending"
    assert str(table.c.status.server_default.arg) == "'pending'"
    assert {tuple(c.columns.keys()) for c in table.constraints if isinstance(c, UniqueConstraint)} == {
        ("storage_key",), ("workspace_id", "sha256"),
    }
    assert {i.name: tuple(i.columns.keys()) for i in table.indexes} == {
        "ix_documents_uploader_id": ("uploader_id",),
        "ix_documents_workspace_id_created_at_id": ("workspace_id", "created_at", "id"),
    }
    uploader = inspect(User).relationships.uploaded_documents
    assert "delete" not in uploader.cascade and "delete-orphan" not in uploader.cascade
    assert uploader.passive_deletes == "all"


def test_document_postgresql_ddl_uses_workspace_local_hash_uniqueness():
    dialect = postgresql.dialect()
    sql = str(CreateTable(Document.__table__).compile(dialect=dialect))
    assert "file_size BIGINT NOT NULL" in sql
    assert "UNIQUE (workspace_id, sha256)" in sql
    assert "UNIQUE (storage_key)" in sql
    assert "UNIQUE (sha256)" not in sql
    assert "ON DELETE CASCADE" in sql and "ON DELETE SET NULL" in sql
    assert "DEFAULT 'pending'" in sql
    indexes = {str(CreateIndex(i).compile(dialect=dialect)) for i in Document.__table__.indexes}
    assert any("(workspace_id, created_at, id)" in i for i in indexes)
    assert any("(uploader_id)" in i for i in indexes)


def test_document_python_defaults_timestamps_and_relationships(document_session, workspace_tenants):
    session = document_session
    item = Document(**values(workspace_tenants))
    session.add(item)
    session.flush()
    assert isinstance(item.id, UUID)
    assert item.status == "pending"
    assert item.created_at is not None and item.updated_at is not None
    assert item in item.workspace.documents
    assert item in item.uploader.uploaded_documents
    assert item.workspace.id == workspace_tenants.spaces["A"]
    assert item.uploader.id == workspace_tenants.users["C"]
    assert item.storage_key not in repr(item) and item.original_filename not in repr(item)
    created = item.created_at
    old = datetime(2001, 1, 1, tzinfo=timezone.utc)
    item.updated_at = old
    session.flush()
    item.status = "processing"
    session.flush()
    session.refresh(item)
    assert item.updated_at.replace(tzinfo=timezone.utc) > old
    assert item.created_at == created


def test_document_server_defaults_without_python_column_defaults(document_session, workspace_tenants):
    session = document_session
    document_id = uuid4()
    session.execute(text(
        "INSERT INTO documents (id, workspace_id, original_filename, storage_key, file_size, sha256) "
        "VALUES (:id, :workspace, 'synthetic-server.pdf', 'synthetic-server-key', 17, :sha)"
    ), {"id": document_id.hex, "workspace": workspace_tenants.spaces["A"].hex, "sha": "a" * 64})
    item = session.get(Document, document_id)
    assert item.status == "pending"
    assert item.created_at is not None and item.updated_at is not None
    assert item.uploader_id is None and item.uploader is None


@pytest.mark.parametrize("field", [
    "workspace_id", "original_filename", "storage_key", "file_size", "sha256", "status", "created_at", "updated_at",
])
def test_required_document_columns_reject_null(document_session, workspace_tenants, field):
    data = values(workspace_tenants)
    data[field] = None
    with pytest.raises(IntegrityError):
        document_session.execute(Document.__table__.insert().values(**data))


@pytest.mark.parametrize("field,limit", [("original_filename", 255), ("storage_key", 512)])
@pytest.mark.parametrize("kind", ["empty", "ascii-blank", "unicode-blank", "overlong"])
def test_document_names_and_keys_reject_invalid_values(document_session, workspace_tenants, field, limit, kind):
    value = {"empty": "", "ascii-blank": " \t\r\n", "unicode-blank": "\u00a0\u3000", "overlong": "x" * (limit + 1)}[kind]
    with pytest.raises(IntegrityError):
        document_session.execute(Document.__table__.insert().values(**values(workspace_tenants, **{field: value})))


@pytest.mark.parametrize("field,limit", [("original_filename", 255), ("storage_key", 512)])
def test_document_names_and_keys_accept_length_boundary(document_session, workspace_tenants, field, limit):
    item = Document(**values(workspace_tenants, **{field: "x" * limit}))
    document_session.add(item)
    document_session.flush()
    assert getattr(item, field) == "x" * limit


@pytest.mark.parametrize("invalid", ["a" * 63, "a" * 65, "A" * 64, "g" * 64, "a" * 63 + " ", "a" * 63 + "\u00e9", "a" * 63 + "\n"])
def test_sha256_is_exactly_64_lowercase_hex_characters(document_session, workspace_tenants, invalid):
    with pytest.raises(IntegrityError):
        document_session.execute(Document.__table__.insert().values(**values(workspace_tenants, sha256=invalid)))


@pytest.mark.parametrize("size", [0, -1])
def test_file_size_must_be_positive(document_session, workspace_tenants, size):
    with pytest.raises(IntegrityError):
        document_session.execute(Document.__table__.insert().values(**values(workspace_tenants, file_size=size)))


def test_file_size_supports_bigint_values(document_session, workspace_tenants):
    item = Document(**values(workspace_tenants, file_size=2**32))
    document_session.add(item)
    document_session.flush()
    document_session.refresh(item)
    assert item.file_size == 2**32


@pytest.mark.parametrize("status", ["pending", "processing", "ready", "failed"])
def test_declared_processing_statuses_are_allowed(document_session, workspace_tenants, status):
    item = Document(**values(workspace_tenants, status=status))
    document_session.add(item)
    document_session.flush()
    assert item.status == status


@pytest.mark.parametrize("status", ["", "READY", "queued", "ready "])
def test_unknown_processing_status_is_rejected(document_session, workspace_tenants, status):
    with pytest.raises(IntegrityError):
        document_session.execute(Document.__table__.insert().values(**values(workspace_tenants, status=status)))


@pytest.mark.parametrize("missing", ["workspace_id", "uploader_id"])
def test_document_foreign_keys_require_existing_records(document_session, workspace_tenants, missing):
    with pytest.raises(IntegrityError):
        document_session.execute(Document.__table__.insert().values(**values(workspace_tenants, **{missing: uuid4()})))


def test_same_workspace_duplicate_fingerprint_is_rejected(document_session, workspace_tenants):
    session = document_session
    session.add(Document(**values(workspace_tenants)))
    session.flush()
    with pytest.raises(IntegrityError):
        session.execute(Document.__table__.insert().values(**values(workspace_tenants)))


def test_different_workspaces_can_store_same_fingerprint(document_session, workspace_tenants):
    first = Document(**values(workspace_tenants))
    second = Document(**values(workspace_tenants, workspace="B"))
    document_session.add_all([first, second])
    document_session.flush()
    assert first.id != second.id
    assert first.sha256 == second.sha256
    assert first.storage_key != second.storage_key


def test_storage_identifier_cannot_be_shared_between_documents(document_session, workspace_tenants):
    session = document_session
    first = Document(**values(workspace_tenants))
    session.add(first)
    session.flush()
    with pytest.raises(IntegrityError):
        session.execute(Document.__table__.insert().values(**values(
            workspace_tenants, workspace="B", sha256="b" * 64, storage_key=first.storage_key,
        )))


@pytest.mark.parametrize("mode", ["orm-unloaded", "orm-loaded", "bulk"])
def test_workspace_deletion_removes_only_its_document_records(workspace_database, workspace_tenants, mode):
    ids = seed_documents(workspace_database, workspace_tenants)
    before = rows(workspace_database)
    with workspace_database.begin() as session:
        workspace = session.get(Workspace, workspace_tenants.spaces["A"])
        if mode == "orm-loaded":
            assert {item.id for item in workspace.documents} == {ids["A"], ids["A-other"]}
        elif mode == "orm-unloaded":
            assert "documents" in inspect(workspace).unloaded
        if mode == "bulk":
            session.execute(delete(Workspace).where(Workspace.id == workspace.id))
        else:
            session.delete(workspace)
    assert rows(workspace_database) == {ids["B"]: before[ids["B"]]}
    with workspace_database() as session:
        assert session.get(Workspace, workspace_tenants.spaces["B"]) is not None
        assert len(session.scalars(select(User)).all()) == 6
        assert session.scalars(select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_tenants.spaces["A"],
        )).all() == []


@pytest.mark.parametrize("mode", ["orm-unloaded", "orm-loaded", "bulk"])
def test_uploader_deletion_sets_null_without_deleting_or_retimestamping_documents(workspace_database, workspace_tenants, mode):
    ids = seed_documents(workspace_database, workspace_tenants)
    before = rows(workspace_database)
    with workspace_database.begin() as session:
        uploader = session.get(User, workspace_tenants.users["C"])
        if mode == "orm-loaded":
            assert {item.id for item in uploader.uploaded_documents} == {ids["A"], ids["B"]}
        elif mode == "orm-unloaded":
            assert "uploaded_documents" in inspect(uploader).unloaded
        if mode == "bulk":
            session.execute(delete(User).where(User.id == uploader.id))
        else:
            session.delete(uploader)
    after = rows(workspace_database)
    assert set(after) == set(before)
    for key in (ids["A"], ids["B"]):
        expected = list(before[key])
        expected[2] = None
        assert after[key] == tuple(expected)
    assert after[ids["A-other"]] == before[ids["A-other"]]
    with workspace_database() as session:
        assert len(session.scalars(select(Workspace)).all()) == 2


def test_removing_document_from_workspace_collection_deletes_only_record(workspace_database, workspace_tenants):
    ids = seed_documents(workspace_database, workspace_tenants)
    before = rows(workspace_database)
    with workspace_database.begin() as session:
        workspace = session.get(Workspace, workspace_tenants.spaces["A"])
        item = next(item for item in workspace.documents if item.id == ids["A"])
        workspace.documents.remove(item)
    assert rows(workspace_database) == {key: row for key, row in before.items() if key != ids["A"]}
    with workspace_database() as session:
        assert len(session.scalars(select(Workspace)).all()) == 2
        assert len(session.scalars(select(User)).all()) == 6


@pytest.mark.parametrize("user,status", [("A", 204), ("C", 403), ("F", 404), ("B", 404)])
def test_existing_workspace_delete_api_preserves_other_tenant_documents(
    workspace_api, workspace_database, workspace_tenants, user, status,
):
    ids = seed_documents(workspace_database, workspace_tenants)
    before = rows(workspace_database)
    response = workspace_api("DELETE", user=user, workspace="A")
    assert response.status_code == status
    expected = {ids["B"]: before[ids["B"]]} if status == 204 else before
    assert rows(workspace_database) == expected
    with workspace_database() as session:
        assert session.get(Workspace, workspace_tenants.spaces["B"]) is not None
        assert len(session.scalars(select(User)).all()) == 6


def test_workspace_delete_rolls_back_if_cascaded_document_delete_is_rejected(
    workspace_api, workspace_database, workspace_tenants, caplog,
):
    seed_documents(workspace_database, workspace_tenants)
    before = rows(workspace_database)
    engine = workspace_database.kw["bind"]
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER reject_document_delete BEFORE DELETE ON documents "
            "BEGIN SELECT RAISE(ABORT, 'synthetic-document-delete-blocked'); END"
        )
    response = workspace_api("DELETE", workspace="A")
    assert response.status_code == 500
    assert response.json() == {"detail": "Workspace request failed"}
    assert "synthetic-document-delete-blocked" not in response.text + caplog.text
    assert rows(workspace_database) == before
    with workspace_database() as session:
        assert len(session.scalars(select(Workspace)).all()) == 2
        assert len(session.scalars(select(WorkspaceMember)).all()) == 4
