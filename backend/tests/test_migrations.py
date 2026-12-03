"""Migration structure and PostgreSQL SQL compilation, without database I/O."""

import ast
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
import runpy
import shutil

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from alembic.util import CommandError
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from app.db.base import Base
import app.models  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
REVISION = "20261120_0001"
DOCUMENT_REVISION = "20261201_0002"
CLEANUP_REVISION = "20261201_0003"
PARSE_REVISION = "20261203_0004"
CHUNK_REVISION = "20261203_0005"
INITIAL_TABLES = ("users", "workspaces", "workspace_members")
DIALECT = postgresql.dialect()


@pytest.fixture(autouse=True)
def forbid_real_connections(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Migration unit tests must never connect to a database")

    monkeypatch.setattr(sa.engine.Engine, "connect", forbidden)
    monkeypatch.setattr("psycopg.connect", forbidden)


@pytest.fixture
def config():
    return Config(str(BACKEND / "alembic.ini"), output_buffer=StringIO())


@pytest.fixture
def revision(config):
    return ScriptDirectory.from_config(config).get_revision(REVISION).module


@pytest.fixture
def document_revision(config):
    return ScriptDirectory.from_config(config).get_revision(DOCUMENT_REVISION).module


def record_upgrade(config, revision, monkeypatch):
    """Capture real Alembic operations while compiling them in offline mode."""
    ctx = MigrationContext.configure(dialect_name="postgresql", opts={
        "as_sql": True, "output_buffer": config.output_buffer,
        "target_metadata": Base.metadata, "literal_binds": True,
    })
    operations = Operations(ctx)
    tables, indexes, order = {}, {}, []
    create_table, create_index = operations.create_table, operations.create_index

    def record_table(name, *args, **kwargs):
        table = create_table(name, *args, **kwargs)
        tables[name] = table
        order.append(name)
        return table

    def record_index(name, table_name, columns, **kwargs):
        indexes[str(name)] = (table_name, columns, kwargs.get("unique", False))
        return create_index(name, table_name, columns, **kwargs)

    monkeypatch.setattr(operations, "create_table", record_table)
    monkeypatch.setattr(operations, "create_index", record_index)
    monkeypatch.setattr(revision, "op", operations)
    revision.upgrade()
    return tables, indexes, order


@pytest.fixture
def recorded_upgrade(config, revision, monkeypatch):
    return record_upgrade(config, revision, monkeypatch)


@pytest.fixture
def recorded_document_upgrade(config, document_revision, monkeypatch):
    return record_upgrade(config, document_revision, monkeypatch)


def compile_expression(expression):
    if isinstance(expression, str):
        return expression
    return str(expression.compile(dialect=DIALECT, compile_kwargs={
        "literal_binds": True, "include_table": False,
    }))


def constraint_signature(constraint):
    if isinstance(constraint, sa.CheckConstraint):
        details = compile_expression(constraint.sqltext)
    elif isinstance(constraint, sa.ForeignKeyConstraint):
        details = (tuple(constraint.column_keys),
                   tuple(element.target_fullname for element in constraint.elements),
                   constraint.ondelete, constraint.onupdate)
    else:
        details = tuple(constraint.columns.keys())
    return type(constraint).__name__, str(constraint.name), details


def test_config_and_linear_document_revision_chain(config):
    assert config.get_main_option("sqlalchemy.url") is None
    scripts = ScriptDirectory.from_config(config)
    assert Path(scripts.dir).resolve() == BACKEND / "alembic"
    assert scripts.get_heads() == [CHUNK_REVISION]
    assert scripts.get_bases() == [REVISION]
    revisions = list(scripts.walk_revisions())
    assert [item.revision for item in revisions] == [CHUNK_REVISION, PARSE_REVISION, CLEANUP_REVISION, DOCUMENT_REVISION, REVISION]
    assert revisions[0].down_revision == PARSE_REVISION
    assert revisions[1].down_revision == CLEANUP_REVISION
    assert revisions[2].down_revision == DOCUMENT_REVISION
    assert revisions[3].down_revision == REVISION
    assert revisions[4].down_revision is None
    for item in revisions:
        assert item.module.revision == item.revision
        assert callable(item.module.upgrade)
        assert callable(item.module.downgrade)


@pytest.mark.parametrize("revision_id", [REVISION, DOCUMENT_REVISION, CLEANUP_REVISION, PARSE_REVISION, CHUNK_REVISION])
def test_revision_is_independent_of_application_models(config, revision_id):
    path = ScriptDirectory.from_config(config).get_revision(revision_id).path
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app")
        elif isinstance(node, ast.Import):
            assert all(not alias.name.startswith("app") for alias in node.names)


def test_revision_template_generates_loadable_history(tmp_path):
    # Exercise the real template in a disposable directory, never project history.
    (tmp_path / "versions").mkdir()
    shutil.copyfile(BACKEND / "alembic" / "script.py.mako", tmp_path / "script.py.mako")
    scripts = ScriptDirectory(str(tmp_path))
    generated = scripts.generate_revision("template_test", "template smoke", refresh=True)
    assert generated.module.revision == "template_test"
    assert generated.module.down_revision is None
    assert callable(generated.module.upgrade)
    assert callable(generated.module.downgrade)


def test_tables_and_foreign_key_creation_order(recorded_upgrade):
    tables, _, order = recorded_upgrade
    assert order == ["users", "workspaces", "workspace_members"]
    # The initial revision remains the frozen three-table schema. New heads
    # are tested separately rather than rewriting that historical contract.
    assert set(tables) == set(INITIAL_TABLES)
    for table in tables.values():
        for fk in table.foreign_keys:
            assert order.index(fk.target_fullname.split(".")[0]) < order.index(table.name)


@pytest.mark.parametrize("name", ["users", "workspaces", "workspace_members"])
def test_migration_column_types_nullability_and_server_defaults_match_orm(recorded_upgrade, name):
    tables, _, _ = recorded_upgrade
    actual, expected = tables[name], Base.metadata.tables[name]
    assert set(actual.c.keys()) == set(expected.c.keys())
    for column in expected.c:
        migrated = actual.c[column.name]
        assert migrated.type.compile(dialect=DIALECT) == column.type.compile(dialect=DIALECT)
        assert migrated.nullable == column.nullable
        if isinstance(column.type, sa.DateTime):
            assert migrated.type.timezone == column.type.timezone
        if isinstance(column.type, sa.Uuid):
            assert migrated.type.as_uuid == column.type.as_uuid
        default = lambda c: None if c.server_default is None else compile_expression(c.server_default.arg)
        assert default(migrated) == default(column)
        # SQLAlchemy client defaults/onupdate must not become server defaults.
        if isinstance(column.type, sa.Uuid):
            assert migrated.server_default is None


@pytest.mark.parametrize("name", ["users", "workspaces", "workspace_members"])
def test_all_named_constraints_match_orm(recorded_upgrade, name):
    tables, _, _ = recorded_upgrade
    assert {constraint_signature(c) for c in tables[name].constraints} == {
        constraint_signature(c) for c in Base.metadata.tables[name].constraints
    }


def test_indexes_match_orm_including_unique_email_expression(recorded_upgrade):
    _, indexes, _ = recorded_upgrade
    expected = {}
    for name in INITIAL_TABLES:
        table = Base.metadata.tables[name]
        for index in table.indexes:
            expected[index.name] = (table.name,
                [compile_expression(e) for e in index.expressions], index.unique)
    actual = {name: (table, [compile_expression(c) for c in cols], unique)
              for name, (table, cols, unique) in indexes.items()}
    assert actual == expected
    assert actual["uq_users_email_lower"] == ("users", ["lower(email)"], True)


def test_offline_upgrade_without_settings_credentials_or_engine(config, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Offline SQL must not load settings or construct engines")

    monkeypatch.setenv("DB_PASSWORD", "offline-secret-sentinel")
    monkeypatch.setenv("DB_PORT", "deliberately-invalid")
    monkeypatch.setattr("app.core.config.Settings.__init__", forbidden)
    monkeypatch.setattr("app.db.session.get_engine", forbidden)
    monkeypatch.setattr(sa, "create_engine", forbidden)
    command.upgrade(config, "head", sql=True)
    sql = config.output_buffer.getvalue()
    assert "offline-secret-sentinel" not in sql
    assert "postgresql://" not in sql
    assert sql.startswith("BEGIN;")
    assert sql.rstrip().endswith("COMMIT;")
    for table in (*INITIAL_TABLES, "documents", "file_cleanup_tasks", "document_pages", "alembic_version"):
        assert f"CREATE TABLE {table}" in sql
    assert f"INSERT INTO alembic_version (version_num) VALUES ('{REVISION}')" in sql
    assert "CREATE UNIQUE INDEX uq_users_email_lower ON users (lower(email))" in sql
    assert "ON DELETE RESTRICT" in sql and sql.count("ON DELETE CASCADE") == 8
    assert sql.count("ON DELETE SET NULL") == 1
    assert "DEFAULT 'viewer'" in sql and "DEFAULT true" in sql and "DEFAULT 'pending'" in sql
    assert f"UPDATE alembic_version SET version_num='{DOCUMENT_REVISION}'" in sql
    assert sql.index("CREATE TABLE workspaces") < sql.index("CREATE TABLE documents")


def test_offline_downgrade_drops_in_reverse_dependency_order(config):
    # Offline rendering only; this never executes a DROP against any database.
    command.downgrade(config, f"{REVISION}:base", sql=True)
    sql = config.output_buffer.getvalue()
    order = [sql.index(f"DROP TABLE {name};") for name in
             ("workspace_members", "workspaces", "users")]
    assert order == sorted(order)


def test_document_migration_only_creates_its_table_and_indexes(recorded_document_upgrade):
    tables, indexes, order = recorded_document_upgrade
    assert order == ["documents"]
    assert set(tables) == {"documents"}
    assert set(indexes) == {
        "ix_documents_uploader_id", "ix_documents_workspace_id_created_at_id",
    }
    assert indexes["ix_documents_uploader_id"] == ("documents", ["uploader_id"], False)
    assert indexes["ix_documents_workspace_id_created_at_id"] == (
        "documents", ["workspace_id", "created_at", "id"], False,
    )


def test_document_migration_columns_and_defaults_match_orm(recorded_document_upgrade):
    tables, _, _ = recorded_document_upgrade
    actual, expected = tables["documents"], Base.metadata.tables["documents"]
    assert set(actual.c.keys()) == {
        "id", "workspace_id", "uploader_id", "original_filename", "storage_key",
        "file_size", "sha256", "status", "created_at", "updated_at",
    }
    assert set(actual.c.keys()) == {c.name for c in expected.c if not c.name.startswith("parse_")}
    for column in (c for c in expected.c if not c.name.startswith("parse_")):
        migrated = actual.c[column.name]
        assert migrated.type.compile(dialect=DIALECT) == column.type.compile(dialect=DIALECT)
        assert migrated.nullable == column.nullable
        if isinstance(column.type, sa.DateTime):
            assert migrated.type.timezone == column.type.timezone is True
        if isinstance(column.type, sa.Uuid):
            assert migrated.type.as_uuid == column.type.as_uuid is True
            assert migrated.server_default is None
        default = lambda c: None if c.server_default is None else compile_expression(c.server_default.arg)
        assert default(migrated) == default(column)
    assert actual.c.uploader_id.nullable is True
    assert all(not c.nullable for c in actual.c if c.name != "uploader_id")
    assert isinstance(actual.c.file_size.type, sa.BigInteger)
    assert str(actual.c.status.server_default.arg) == "'pending'"
    assert actual.c.updated_at.server_onupdate is None


def test_document_migration_constraints_and_indexes_match_orm(recorded_document_upgrade):
    tables, indexes, _ = recorded_document_upgrade
    actual, expected = tables["documents"], Base.metadata.tables["documents"]
    assert {constraint_signature(c) for c in actual.constraints} == {
        constraint_signature(c) for c in expected.constraints if not str(c.name).startswith("ck_documents_parse_")
    }
    migrated_uniques = {
        (str(c.name), tuple(c.columns.keys())) for c in actual.constraints
        if isinstance(c, sa.UniqueConstraint)
    }
    assert migrated_uniques == {
        ("uq_documents_workspace_id_sha256", ("workspace_id", "sha256")),
        ("uq_documents_storage_key", ("storage_key",)),
    }
    assert {
        (tuple(c.column_keys), tuple(e.target_fullname for e in c.elements), c.ondelete)
        for c in actual.constraints if isinstance(c, sa.ForeignKeyConstraint)
    } == {
        (("workspace_id",), ("workspaces.id",), "CASCADE"),
        (("uploader_id",), ("users.id",), "SET NULL"),
    }
    assert {name: (table, [compile_expression(c) for c in columns], unique)
            for name, (table, columns, unique) in indexes.items()} == {
        str(i.name): (expected.name, [compile_expression(e) for e in i.expressions], i.unique)
        for i in expected.indexes
    }


def test_incremental_document_upgrade_keeps_existing_tables(config):
    command.upgrade(config, f"{REVISION}:{DOCUMENT_REVISION}", sql=True)
    sql = config.output_buffer.getvalue()
    assert sql.count("CREATE TABLE ") == 1
    assert "CREATE TABLE documents" in sql
    assert "DROP TABLE" not in sql and "ALTER TABLE users" not in sql
    assert "ALTER TABLE workspaces" not in sql and "ALTER TABLE workspace_members" not in sql
    assert "UNIQUE (workspace_id, sha256)" in sql
    assert "UNIQUE (storage_key)" in sql
    assert "FOREIGN KEY(workspace_id) REFERENCES workspaces (id) ON DELETE CASCADE" in sql
    assert "FOREIGN KEY(uploader_id) REFERENCES users (id) ON DELETE SET NULL" in sql
    assert f"UPDATE alembic_version SET version_num='{DOCUMENT_REVISION}'" in sql


def test_document_downgrade_only_drops_document_indexes_and_table(config):
    command.downgrade(config, f"{DOCUMENT_REVISION}:{REVISION}", sql=True)
    sql = config.output_buffer.getvalue()
    assert sql.count("DROP TABLE ") == 1
    assert "DROP TABLE documents;" in sql
    for index in ("ix_documents_uploader_id", "ix_documents_workspace_id_created_at_id"):
        assert sql.index(f"DROP INDEX {index};") < sql.index("DROP TABLE documents;")
    for table in INITIAL_TABLES:
        assert f"DROP TABLE {table};" not in sql
    assert f"UPDATE alembic_version SET version_num='{REVISION}'" in sql
    assert "CREATE TABLE" not in sql


def test_full_downgrade_drops_documents_before_existing_tables(config):
    command.downgrade(config, f"{DOCUMENT_REVISION}:base", sql=True)
    sql = config.output_buffer.getvalue()
    order = [sql.index(f"DROP TABLE {name};") for name in
             ("documents", "workspace_members", "workspaces", "users")]
    assert order == sorted(order)
    assert "DELETE FROM alembic_version" in sql


@pytest.mark.parametrize("source", ["driver", "settings"])
def test_online_failure_reporting_suppresses_secrets(config, monkeypatch, source):
    from pydantic import ValidationError

    marker = "migration-private-sentinel"
    failure = (sa.exc.OperationalError(None, {"password": marker}, RuntimeError(marker))
               if source == "driver" else ValidationError.from_exception_data(
                   "Settings", [{"type": "int_parsing", "loc": ("db_port",), "input": marker}]))

    def unavailable():
        raise failure

    monkeypatch.setattr("app.db.session.get_engine", unavailable)
    # current reads version state; the mocked engine fails before any connection.
    with pytest.raises(CommandError) as caught:
        command.current(config)
    assert marker not in str(caught.value)
    assert type(failure).__name__ in str(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize("supplied_connection", [False, True])
def test_online_configuration_uses_shared_engine_or_supplied_connection(config, monkeypatch, supplied_connection):
    from alembic import context

    connection = object()
    configured, engine_calls, runs = [], [], []

    class FakeEngine:
        def connect(self):
            return nullcontext(connection)

    def engine():
        engine_calls.append(True)
        return FakeEngine()

    if supplied_connection:
        config.attributes["connection"] = connection
    monkeypatch.setattr("app.db.session.get_engine", engine)
    monkeypatch.setattr(context, "config", config, raising=False)
    monkeypatch.setattr(context, "is_offline_mode", lambda: False)
    monkeypatch.setattr(context, "configure", lambda **kw: configured.append(kw))
    monkeypatch.setattr(context, "begin_transaction", nullcontext)
    monkeypatch.setattr(context, "run_migrations", lambda: runs.append(True))
    runpy.run_path(str(BACKEND / "alembic" / "env.py"))
    assert configured == [{"connection": connection, "target_metadata": Base.metadata, "compare_type": True}]
    assert len(engine_calls) == (0 if supplied_connection else 1)
    assert runs == [True]
