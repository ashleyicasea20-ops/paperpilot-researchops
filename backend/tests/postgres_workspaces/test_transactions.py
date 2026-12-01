"""Group A: actual PostgreSQL transactions through the protected app Engine."""
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from app.models import User, Workspace, WorkspaceMember

pytestmark = pytest.mark.postgres_integration


def pid(connection):
    value = connection.scalar(text("SELECT pg_backend_pid()"))
    connection.rollback()
    return value


@pytest.mark.pg_case("PG-BASE-01", "foundation")
def test_owned_rows_and_foreign_keys(pg_case):
    c = pg_case
    owner, member = c.user("owner"), c.user("member")
    with c.factory.begin() as s:
        s.add_all([owner, member]); s.flush()
        workspace = Workspace(owner_id=owner.id, name=c.prefix+"_created")
        s.add(workspace); s.flush()
        s.add(WorkspaceMember(workspace_id=workspace.id, user_id=member.id)); s.flush()
    with c.factory() as s:
        row = s.get(Workspace, workspace.id)
        membership = s.get(WorkspaceMember, (workspace.id, member.id))
        assert row.owner_id == owner.id and row.name == c.prefix+"_created"
        assert membership.role == "viewer" and membership.joined_at is not None
        assert s.get(User, member.id).is_active is True


@pytest.mark.pg_case("PG-BASE-02", "foundation")
def test_commit_is_visible_on_independent_connection(pg_case):
    c = pg_case; user = c.user("commit")
    with c.engine.connect() as a, c.engine.connect() as b:
        pa, pb = pid(a), pid(b)
        assert pa != pb
        with c.factory(bind=a) as sa:
            sa.add(user); sa.commit()
        with c.factory(bind=b) as sb:
            assert sb.get(User, user.id).email == user.email
        c.details["backend_pids"] = {"A": pa, "B": pb}


@pytest.mark.pg_case("PG-BASE-03", "foundation")
def test_rollback_leaves_no_committed_row(pg_case):
    c = pg_case; user = c.user("rollback")
    with c.engine.connect() as a, c.engine.connect() as b:
        pa, pb = pid(a), pid(b); assert pa != pb
        with c.factory(bind=a) as sa:
            sa.add(user); sa.flush(); sa.rollback()
        with c.factory(bind=b) as sb:
            assert sb.get(User, user.id) is None
        c.details["backend_pids"] = {"A": pa, "B": pb}


@pytest.mark.pg_case("PG-BASE-04", "foundation")
def test_read_committed_visibility_changes_after_commit(pg_case):
    c = pg_case; user = c.user("visibility")
    with c.engine.connect() as a, c.engine.connect() as b:
        pa, pb = pid(a), pid(b); assert pa != pb
        with c.factory(bind=a) as sa, c.factory(bind=b) as sb:
            sa.add(user); sa.flush()
            query = select(func.count()).select_from(User).where(User.id == user.id)
            assert sb.scalar(query) == 0
            sa.commit()
            assert sb.in_transaction()
            assert sb.scalar(query) == 1
        c.details.update(backend_pids={"A": pa, "B": pb}, isolation="read committed")


@pytest.mark.pg_case("PG-BASE-05", "foundation")
@pytest.mark.parametrize("constraint,sqlstate", [("email", "23505"), ("member", "23505"),
    ("foreign-key", "23503"), ("check", "23514"), ("not-null", "23502")])
def test_constraints_rollback_and_connection_reuse(pg_case, constraint, sqlstate):
    c = pg_case; owner, target = c.user("owner"), c.user("target")
    with c.factory.begin() as s:
        s.add(owner)
        if constraint != "foreign-key": s.add(target)
        s.flush()
        workspace = Workspace(owner_id=owner.id, name=c.prefix+"_constraint")
        s.add(workspace); s.flush()
        if constraint == "member":
            s.add(WorkspaceMember(workspace_id=workspace.id, user_id=target.id))
    if constraint == "email":
        bad = c.user("duplicate"); bad.email = owner.email
        c.users[bad.id] = owner.email
        c.intent("user", id=str(bad.id), email=owner.email)
    elif constraint in ("member", "foreign-key"):
        bad = WorkspaceMember(workspace_id=workspace.id, user_id=target.id)
    else:
        bad = Workspace(owner_id=owner.id, name=None if constraint == "not-null" else " \t")
    with c.factory() as s:
        with pytest.raises(IntegrityError) as caught:
            with s.begin():
                s.add(bad); s.flush()
        assert caught.value.orig.sqlstate == sqlstate
        assert not s.in_transaction()
        assert s.scalar(text("SELECT 1")) == 1
    c.details["expected_sqlstate"] = sqlstate


@pytest.mark.pg_case("PG-BASE-05-SAVEPOINT", "foundation")
def test_savepoint_failure_preserves_outer_transaction(pg_case):
    c = pg_case; owner, duplicate = c.user("savepoint"), c.user("duplicate")
    duplicate.email = owner.email; c.users[duplicate.id] = owner.email
    c.intent("user", id=str(duplicate.id), email=owner.email)
    with c.factory.begin() as s:
        s.add(owner); s.flush()
        with pytest.raises(IntegrityError) as caught:
            with s.begin_nested():
                s.add(duplicate); s.flush()
        assert caught.value.orig.sqlstate == "23505"
        workspace = Workspace(owner_id=owner.id, name=c.prefix+"_outer_survived")
        s.add(workspace); s.flush()
    with c.factory() as check:
        assert check.get(User, duplicate.id) is None
        assert check.get(Workspace, workspace.id).owner_id == owner.id


@pytest.mark.pg_case("PG-BASE-06", "foundation")
def test_exact_owned_cleanup_returns_business_tables_to_zero(pg_case):
    c = pg_case.seed()
    assert c.counts() == {"users": 8, "workspaces": 2, "workspace_members": 5}
    c.cleanup()
    assert c.counts() == {"users": 0, "workspaces": 0, "workspace_members": 0}
