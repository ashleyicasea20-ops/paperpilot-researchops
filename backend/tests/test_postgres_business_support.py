"""Offline checks of ownership intent and real dialect lock observation; no server."""
import json
from threading import RLock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.orm import Session
from app.models import User, Workspace, WorkspaceMember
from tests.postgres_workspaces._support import Case, lock_kind


@pytest.fixture
def ledger(tmp_path):
    c = object.__new__(Case)
    c.mutex = RLock(); c.users = {}; c.spaces = {}; c.members = set()
    c.journal = tmp_path / "owned.jsonl"
    c.journal.touch()
    return c


@pytest.mark.parametrize("kind", ["unknown-id", "wrong-email"])
def test_business_ledger_rejects_unowned_user_before_flush(ledger, kind):
    uid = uuid4()
    if kind == "wrong-email": ledger.users[uid] = "owned@example.test"
    with Session() as session:
        session.add(User(id=uid, email="unowned@example.test", password_hash="synthetic"))
        with pytest.raises(RuntimeError, match="Unowned"):
            ledger.track(session, None, None)
    assert ledger.journal.read_text() == ""


def test_business_ledger_persists_workspace_id_before_first_insert(ledger):
    uid = uuid4(); ledger.users[uid] = "owned@example.test"
    row = Workspace(owner_id=uid, name="synthetic-owned")
    with Session() as session:
        session.add(row)
        assert row.id is None
        ledger.track(session, None, None)
        assert ledger.spaces[row.id] == uid
        intent = json.loads(ledger.journal.read_text())
        assert intent == {"kind": "workspace", "id": str(row.id), "owner_id": str(uid)}
    assert "password" not in ledger.journal.read_text()


@pytest.mark.parametrize("kind", ["workspace", "member"])
def test_business_ledger_refuses_unowned_relationships(ledger, kind):
    row = Workspace(owner_id=uuid4(), name="unowned") if kind == "workspace" else WorkspaceMember(
        workspace_id=uuid4(), user_id=uuid4(), role="viewer")
    with Session() as session:
        session.add(row)
        with pytest.raises(RuntimeError, match="Unowned"):
            ledger.track(session, None, None)
    assert ledger.spaces == {} and ledger.members == set()
    assert ledger.journal.read_text() == ""


@pytest.mark.parametrize("table,expected", [(User, "users"), (Workspace, "workspaces"),
                                           (WorkspaceMember, "workspace_members")])
def test_lock_observer_recognizes_real_postgresql_compilation(table, expected):
    query = select(table).with_for_update(read=table is User, of=table)
    assert lock_kind(str(query.compile(dialect=dialect()))) == expected


def test_lock_observer_does_not_claim_nonlocking_read_waits():
    assert lock_kind(str(select(Workspace).compile(dialect=dialect()))) is None


def test_business_collection_uses_trusted_startup_without_credentials():
    from tests.postgres._process import run_pytest
    result = run_pytest(["--pg-test", "--collect-only", "-q", "-p", "tests.postgres._startup_probe",
                         "tests/postgres_workspaces"],
                        extra_environment={"PAPERPILOT_PG_TEST_ENABLE": "1"}, forbid_settings=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STARTUP_GUARD_ACTIVE; SESSION_PERMISSION_ENDED" in result.stdout
    assert "SETTINGS_LOADS=0" in result.stdout
    assert "UNAUTHORIZED_DRIVER_CALLS=0" in result.stdout
    assert "test_same_workspace_updates_follow_lock_order" in result.stdout



def test_business_exception_metadata_never_contains_exception_arguments():
    from tests.postgres_workspaces._diagnostics import describe_exception
    private = "synthetic-private-dsn-and-password-value"
    try:
        raise RuntimeError(private)
    except RuntimeError as error:
        record = describe_exception(error, error.__traceback__)
    assert record["exception_type"] == "RuntimeError"
    assert record["locations"][-1]["function"] == "test_business_exception_metadata_never_contains_exception_arguments"
    assert private not in json.dumps(record)
