"""Offline PostgreSQL reflection shapes; no server or migration is executed."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
from sqlalchemy import CheckConstraint
from sqlalchemy.dialects import postgresql

from app.db.base import Base
import app.models  # noqa: F401
from tests.postgres import safety


@pytest.fixture
def inspector(monkeypatch):
    expected = safety.expected_schema()
    inspector = Mock()
    inspector.get_table_names.return_value = ["users", "workspaces", "workspace_members", "alembic_version"]
    inspector.get_columns.side_effect = lambda name, **kw: [
        dict(name=key, type=Base.metadata.tables[name].c[key].type,
             nullable=value[1], default=value[2]) for key, value in expected[name]["columns"].items()
    ]
    inspector.get_pk_constraint.side_effect = lambda name, **kw: dict(
        name=expected[name]["pk"][0], constrained_columns=expected[name]["pk"][1])
    inspector.get_foreign_keys.side_effect = lambda name, **kw: [
        dict(name=key, constrained_columns=value[0], referred_schema=value[1],
             referred_table=value[2], referred_columns=value[3],
             options=dict(ondelete=value[4], onupdate=value[5]))
        for key, value in expected[name]["fks"].items()
    ]
    inspector.get_check_constraints.side_effect = lambda name, **kw: [
        dict(name=str(c.name), sqltext=str(c.sqltext.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True, "include_table": False})))
        for c in Base.metadata.tables[name].constraints if isinstance(c, CheckConstraint)
    ]
    indexes = {}
    for name, table in expected.items():
        indexes[name] = [dict(name=key, unique=value[0], column_names=list(value[1]),
                              expressions=["lower(email::text)"] if key == "uq_users_email_lower" else list(value[1]),
                              dialect_options={"postgresql_include": []})
                         for key, value in table["indexes"].items()]
    inspector.get_indexes.side_effect = lambda name, **kw: deepcopy(indexes[name])
    inspector.synthetic_indexes = indexes
    monkeypatch.setattr(safety, "inspect", Mock(return_value=inspector))
    return inspector


def test_reflected_schema_matches_reviewed_definitions(inspector, mock_connection):
    assert safety.read_schema(mock_connection) == safety.expected_schema()


@pytest.mark.parametrize("kind", ["partial", "include", "missing-index"])
def test_reflected_unique_index_cannot_be_weakened(inspector, mock_connection, kind):
    index = inspector.synthetic_indexes["users"][0]
    if kind == "partial":
        index["dialect_options"]["postgresql_where"] = "is_active"
    elif kind == "include":
        index["dialect_options"]["postgresql_include"] = ["password_hash"]
    else:
        inspector.synthetic_indexes["users"].clear()
    assert safety.read_schema(mock_connection) != safety.expected_schema()


@pytest.mark.parametrize("extra_table", ["unapproved_table", "documents", "file_cleanup_tasks", "document_pages", "document_chunks", "document_chunk_generations", "document_chunk_embeddings", "document_embedding_generations"])
def test_extra_public_tables_are_rejected(inspector, mock_connection, extra_table):
    inspector.get_table_names.return_value += [extra_table]
    with pytest.raises(safety.PgSafetyError, match="Unexpected test schema"):
        safety.read_schema(mock_connection)


def test_native_test_contract_remains_pinned_to_the_reviewed_three_table_revision():
    # Application metadata advances in Stage 04A, while this existing native
    # environment and its archived evidence still describe Stage 03C only.
    assert "documents" in Base.metadata.tables
    assert safety.REVISION == "20261120_0001"
    assert set(safety.expected_schema()) == {"users", "workspaces", "workspace_members"}


def test_document_checks_do_not_expand_the_native_attestation_allowlist():
    checks = [c for c in Base.metadata.tables["documents"].constraints
              if isinstance(c, CheckConstraint)]
    assert checks
    for check in checks:
        expression = str(check.sqltext.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True, "include_table": False}))
        with pytest.raises(safety.PgSafetyError, match="Unreviewed PostgreSQL CHECK identity"):
            safety.canonical_check("documents", str(check.name), expression)


def test_snapshot_with_document_table_is_not_the_reviewed_native_schema(settings, snapshot):
    identity, marker, revisions, catalog, schema = deepcopy(snapshot)
    schema["documents"] = {}
    with pytest.raises(safety.PgSafetyError, match="schema does not match"):
        safety.validate_snapshot((identity, marker, revisions, catalog, schema), settings)


@pytest.mark.parametrize("revisions", [
    ("20261201_0002",), ("20261201_0003",), ("20261203_0004",), ("20261120_0001", "20261201_0002"),
])
def test_document_revision_is_not_authorized_by_the_native_test_environment(
    settings, snapshot, revisions,
):
    identity, marker, _, catalog, schema = deepcopy(snapshot)
    with pytest.raises(safety.PgSafetyError, match="Unexpected PostgreSQL test revision"):
        safety.validate_snapshot((identity, marker, revisions, catalog, schema), settings)


def test_snapshot_reader_only_issues_read_queries(snapshot, mock_connection, monkeypatch):
    identity, marker, revisions, catalog, schema = snapshot
    results = [Mock() for _ in range(4)]
    for result, value in zip((results[0], results[1], results[3]), (identity, marker, catalog)):
        result.mappings.return_value.one.return_value = value
    results[2].scalars.return_value = revisions
    mock_connection.exec_driver_sql.side_effect = results
    monkeypatch.setattr(safety, "read_schema", Mock(return_value=schema))
    assert safety.read_snapshot(mock_connection) == snapshot
    assert all(call.args[0].lstrip().upper().startswith("SELECT")
               for call in mock_connection.exec_driver_sql.call_args_list)


def test_generated_columns_are_not_the_reviewed_schema(inspector, mock_connection):
    columns = inspector.get_columns("users")
    columns[0]["computed"] = {"sqltext": "unapproved_expression"}
    inspector.get_columns.side_effect = None
    inspector.get_columns.return_value = columns
    with pytest.raises(Exception, match="Unexpected generated test column"):
        safety.read_schema(mock_connection)


# Code points are specified independently from the ORM and safety implementation.
# Their order and UTF-8 bytes must match the archived diagnostic exactly.
_CHECK_SPACES = "".join(map(chr, (
    0x20, 0x09, 0x0A, 0x0D, 0x0B, 0x0C, 0x85, 0xA0, 0x1680,
    *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000,
)))
_NONBLANK_CASES = (
    ("users", "ck_users_email_not_blank", "email"),
    ("users", "ck_users_password_hash_not_blank", "password_hash"),
    ("workspaces", "ck_workspaces_name_not_blank", "name"),
)


def _compiled_check(column, spaces=_CHECK_SPACES):
    return f"length(trim({column}, '{spaces}')) > 0"


def _reflected_check(column, spaces=_CHECK_SPACES):
    return f"length(TRIM(BOTH '{spaces}'::text FROM {column})) > 0"


@pytest.fixture
def schema_diagnostic():
    import json
    from pathlib import Path
    path = Path(__file__).parent / "fixtures" / "1d_schema_diagnostic.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("table,name,column", _NONBLANK_CASES)
def test_actual_sqlalchemy_compilation_has_literals_and_no_table(table, name, column):
    constraint = next(c for c in Base.metadata.tables[table].constraints
                      if isinstance(c, CheckConstraint) and str(c.name) == name)
    compiled = str(constraint.sqltext.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True, "include_table": False}))
    assert compiled == _compiled_check(column)
    assert f"{table}." not in compiled and ":trim_1" not in compiled
    assert safety.expected_schema()[table]["checks"][name] == safety.canonical_check(
        table, name, compiled)
    assert safety.canonical_check(table, name, compiled) == safety.canonical_check(
        table, name, _reflected_check(column))


@pytest.mark.parametrize("table,name,column", _NONBLANK_CASES)
@pytest.mark.parametrize("form", ["compiled", "both", "both-text"])
@pytest.mark.parametrize("outer", [False, True])
def test_only_reviewed_nonblank_check_forms_are_equivalent(table, name, column, form, outer):
    sql = {"compiled": _compiled_check(column),
           "both": _reflected_check(column).replace("::text", ""),
           "both-text": _reflected_check(column)}[form]
    if outer:
        sql = f"({sql})"
    assert safety.canonical_check(table, name, sql) == safety.expected_schema()[table]["checks"][name]


def test_full_archived_schema_matches_with_strict_check_normalization(
    schema_diagnostic, inspector, mock_connection, settings, snapshot,
):
    import json
    archived = deepcopy(schema_diagnostic["actual_schema"])
    expected = safety.expected_schema()
    raw_checks = {}
    for table, name, column in _NONBLANK_CASES:
        raw = _reflected_check(column)
        # The source retained canonicalized SQL only. Prove the raw specimen's
        # literal and legacy representation match it; do not accept lossy SQL
        # through the live CHECK reader.
        assert len(_CHECK_SPACES) == len(set(_CHECK_SPACES)) == 25
        legacy = safety.canonical_sql(raw)
        assert legacy == archived[table]["checks"][name]
        assert legacy.encode("utf-8") == archived[table]["checks"][name].encode("utf-8")
        archived[table]["checks"][name] = safety.canonical_check(table, name, raw)
        raw_checks.setdefault(table, {})[name] = raw
    assert archived == json.loads(json.dumps(expected))

    # Replay every recorded schema field through the reflection reader too.
    recorded = schema_diagnostic["actual_schema"]
    def columns(table, **kw):
        rows = []
        for name, (kind, nullable, default) in recorded[table]["columns"].items():
            type_ = Mock()
            type_.compile.return_value = kind
            rows.append(dict(name=name, type=type_, nullable=nullable, default=default))
        return rows
    inspector.get_columns.side_effect = columns
    inspector.get_pk_constraint.side_effect = lambda table, **kw: dict(
        name=recorded[table]["pk"][0], constrained_columns=recorded[table]["pk"][1])
    inspector.get_foreign_keys.side_effect = lambda table, **kw: [
        dict(name=name, constrained_columns=v[0], referred_schema=v[1],
             referred_table=v[2], referred_columns=v[3], options=dict(ondelete=v[4], onupdate=v[5]))
        for name, v in recorded[table]["fks"].items()]
    inspector.get_check_constraints.side_effect = lambda table, **kw: [
        dict(name=name, sqltext=raw_checks.get(table, {}).get(name, "role IN ('admin','editor','viewer')"))
        for name in recorded[table]["checks"]]
    inspector.get_indexes.side_effect = lambda table, **kw: [
        dict(name=name, unique=v[0], column_names=v[1], expressions=v[1],
             dialect_options=dict(postgresql_where=v[2], postgresql_include=v[3]))
        for name, v in recorded[table]["indexes"].items()]
    actual = safety.read_schema(mock_connection)
    assert actual == expected
    safety.validate_snapshot((*snapshot[:4], actual), settings)


def _assert_reflected_check_rejected(inspector, mock_connection, settings, snapshot,
                                     table, name, expression):
    with pytest.raises(safety.PgSafetyError):
        safety.canonical_check(table, name, expression)
    original = inspector.get_check_constraints.side_effect
    def checks(target, **kw):
        rows = original(target, **kw)
        if target == table:
            for row in rows:
                if row["name"] == name:
                    row["sqltext"] = expression
        return rows
    inspector.get_check_constraints.side_effect = checks
    with pytest.raises(safety.PgSafetyError):
        actual = safety.read_schema(mock_connection)
        safety.validate_snapshot((*snapshot[:4], actual), settings)


@pytest.mark.parametrize("table,name,column", _NONBLANK_CASES)
@pytest.mark.parametrize("index", range(25))
def test_each_required_unicode_space_is_enforced(
    inspector, mock_connection, settings, snapshot, table, name, column, index,
):
    spaces = _CHECK_SPACES[:index] + _CHECK_SPACES[index+1:]
    _assert_reflected_check_rejected(inspector, mock_connection, settings, snapshot,
                                     table, name, _reflected_check(column, spaces))


@pytest.mark.parametrize("table,name,column", _NONBLANK_CASES)
@pytest.mark.parametrize("index", range(25))
def test_each_unicode_space_cannot_be_substituted(
    inspector, mock_connection, settings, snapshot, table, name, column, index,
):
    spaces = _CHECK_SPACES[:index] + "x" + _CHECK_SPACES[index+1:]
    _assert_reflected_check_rejected(inspector, mock_connection, settings, snapshot,
                                     table, name, _reflected_check(column, spaces))


@pytest.mark.parametrize("table,name,column", _NONBLANK_CASES)
@pytest.mark.parametrize("fault", [
    "column", "leading", "trailing", "ge-zero", "gt-one", "eq-zero", "length",
    "extra-logic", "extra-and", "extra-argument", "extra-character", "duplicate-space",
    "backslash-escapes", "e-literal", "u-literal", "unbalanced", "unknown", "lossy",
    "cast", "parameter", "length-cast", "column-expression",
])
def test_wrong_or_unrecognized_check_semantics_fail_closed(
    inspector, mock_connection, settings, snapshot, table, name, column, fault,
):
    raw = _reflected_check(column)
    bad = {
        "column": _reflected_check("id"),
        "leading": raw.replace("BOTH", "LEADING"),
        "trailing": raw.replace("BOTH", "TRAILING"),
        "ge-zero": raw.replace("> 0", ">= 0"),
        "gt-one": raw.replace("> 0", "> 1"),
        "eq-zero": raw.replace("> 0", "= 0"),
        "length": raw.replace("length", "octet_length"),
        "extra-logic": raw + " OR true",
        "extra-and": raw + " AND false",
        "extra-argument": raw.replace("> 0", "> 0 > 0"),
        "extra-character": _reflected_check(column, _CHECK_SPACES + "x"),
        "duplicate-space": _reflected_check(column, _CHECK_SPACES + " "),
        "backslash-escapes": _reflected_check(column, _CHECK_SPACES.replace(chr(9), r"\t")),
        "e-literal": raw.replace("BOTH '", "BOTH E'"),
        "u-literal": raw.replace("BOTH '", "BOTH U&'"),
        "unbalanced": raw.replace("))", ")"),
        "unknown": "true",
        "lossy": safety.canonical_sql(raw),
        "cast": raw.replace("::text", "::integer"),
        "parameter": f"length(trim({column}, :trim_1)) > :length_1",
        "length-cast": raw.replace(" > 0", "::text > 0"),
        "column-expression": raw.replace(f"FROM {column}", f"FROM lower({column})"),
    }[fault]
    _assert_reflected_check_rejected(inspector, mock_connection, settings, snapshot,
                                     table, name, bad)


@pytest.mark.parametrize("table,name,column", _NONBLANK_CASES)
@pytest.mark.parametrize("fault", ["constraint-name", "table", "unknown-check"])
def test_check_identity_is_enforced(
    inspector, mock_connection, settings, snapshot, table, name, column, fault,
):
    wrong_table = "workspace_members" if fault == "table" else table
    wrong_name = name + "_wrong" if fault != "table" else name
    with pytest.raises(safety.PgSafetyError):
        safety.canonical_check(wrong_table, wrong_name, _reflected_check(column))
    original = inspector.get_check_constraints.side_effect
    def checks(target, **kw):
        rows = original(target, **kw)
        if fault == "table":
            if target == table:
                rows = [r for r in rows if r["name"] != name]
            if target == wrong_table:
                rows.append(dict(name=name, sqltext=_reflected_check(column)))
        elif target == table:
            if fault == "constraint-name":
                for row in rows:
                    if row["name"] == name:
                        row["name"] = wrong_name
            else:
                rows.append(dict(name=wrong_name, sqltext="true"))
        return rows
    inspector.get_check_constraints.side_effect = checks
    with pytest.raises(safety.PgSafetyError):
        actual = safety.read_schema(mock_connection)
        safety.validate_snapshot((*snapshot[:4], actual), settings)
