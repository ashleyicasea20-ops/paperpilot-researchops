"""Group C: deterministic overlaps in production services, separate real sessions."""
import pytest
from sqlalchemy import select
from app.models import Workspace, WorkspaceMember
from app.services import workspaces as ws, workspace_members as mm

pytestmark = pytest.mark.postgres_concurrency


def success(result):
    assert result["outcome"] == "success", result


def member(c, workspace, user):
    with c.factory() as session:
        row = session.get(WorkspaceMember, (workspace, user))
        return None if row is None else row.role


def name(c):
    with c.factory() as session:
        row = session.get(Workspace, c.a)
        return None if row is None else row.name


@pytest.mark.pg_case("PG-CONC-01", "concurrency")
def test_same_workspace_updates_follow_lock_order(tenants):
    c = tenants
    a, b = c.race(lambda: ws.update_workspace(c.ids["admin"], c.a, c.prefix+"_first"),
                  lambda: ws.update_workspace(c.ids["oa"], c.a, c.prefix+"_second"))
    success(a); success(b)
    assert name(c) == c.prefix+"_second"


@pytest.mark.pg_case("PG-CONC-02", "concurrency")
def test_duplicate_member_add_has_one_winner(tenants):
    c = tenants
    action = lambda: mm.add_member(c.ids["oa"], c.a, c.ids["candidate"], "viewer")
    a, b = c.race(action, action)
    success(a); assert b["outcome"] == "MemberAlreadyExists", b
    with c.factory() as s:
        rows = s.execute(select(WorkspaceMember).where(WorkspaceMember.workspace_id == c.a,
                                                     WorkspaceMember.user_id == c.ids["candidate"])).all()
        assert len(rows) == 1 and rows[0][0].role == "viewer"


@pytest.mark.pg_case("PG-CONC-03", "concurrency")
def test_distinct_member_adds_both_survive(tenants):
    c = tenants
    a, b = c.race(lambda: mm.add_member(c.ids["oa"], c.a, c.ids["candidate"], "viewer"),
                  lambda: mm.add_member(c.ids["admin"], c.a, c.ids["candidate2"], "editor"))
    success(a); success(b)
    assert member(c, c.a, c.ids["candidate"]) == "viewer"
    assert member(c, c.a, c.ids["candidate2"]) == "editor"


@pytest.mark.pg_case("PG-CONC-04", "concurrency")
def test_same_member_removals_have_defined_missing_result(tenants):
    c = tenants
    action = lambda: mm.remove_member(c.ids["oa"], c.a, c.ids["member"])
    a, b = c.race(action, action)
    success(a); assert b["outcome"] == "MemberNotFound", b
    assert member(c, c.a, c.ids["member"]) is None
    assert member(c, c.b, c.ids["member"]) == "viewer"


@pytest.mark.pg_case("PG-CONC-05", "concurrency")
def test_competing_role_updates_remain_legal(tenants):
    c = tenants
    a, b = c.race(lambda: mm.update_member(c.ids["oa"], c.a, c.ids["member"], "editor"),
                  lambda: mm.update_member(c.ids["oa"], c.a, c.ids["member"], "viewer"))
    success(a); success(b)
    assert member(c, c.a, c.ids["member"]) == "viewer"
    assert member(c, c.b, c.ids["member"]) == "viewer"


@pytest.mark.pg_case("PG-CONC-06", "concurrency")
@pytest.mark.parametrize("ordering", ["revoke-first", "member-revoke-first", "write-first"])
def test_permission_is_rechecked_after_competing_commit(tenants, ordering):
    c = tenants; initial = name(c)
    revoke = lambda: mm.update_member(c.ids["oa"], c.a, c.ids["admin"], "viewer")
    write = lambda: ws.update_workspace(c.ids["admin"], c.a, c.prefix+"_authorized_before_revoke")
    if ordering == "write-first":
        a, b = c.race(write, revoke)
        success(a); success(b)
        assert name(c) == c.prefix+"_authorized_before_revoke"
    else:
        operation = write if ordering == "revoke-first" else (
            lambda: mm.add_member(c.ids["admin"], c.a, c.ids["candidate"], "viewer"))
        a, b = c.race(revoke, operation)
        success(a); assert b["outcome"] == "InsufficientWorkspacePermissions", b
        assert name(c) == initial
        assert member(c, c.a, c.ids["candidate"]) is None
    assert member(c, c.a, c.ids["admin"]) == "viewer"
    c.details["ordering"] = ordering


@pytest.mark.pg_case("PG-CONC-07", "concurrency")
@pytest.mark.parametrize("ordering", ["delete-first", "add-first"])
def test_workspace_delete_and_member_write_leave_no_orphan(tenants, ordering):
    c = tenants
    delete = lambda: ws.delete_workspace(c.ids["oa"], c.a)
    add = lambda: mm.add_member(c.ids["oa"], c.a, c.ids["candidate"], "viewer")
    if ordering == "delete-first":
        a, b = c.race(delete, add)
        success(a); assert b["outcome"] == "WorkspaceNotFound", b
    else:
        a, b = c.race(add, delete)
        success(a); success(b)
    assert name(c) is None
    with c.factory() as s:
        assert not s.execute(select(WorkspaceMember).where(WorkspaceMember.workspace_id == c.a)).all()
    assert member(c, c.b, c.ids["member"]) == "viewer"
    c.details["ordering"] = ordering


@pytest.mark.pg_case("PG-CONC-08", "concurrency")
@pytest.mark.parametrize("attempt", ["remove-owner", "demote-owner"])
def test_owner_protection_during_concurrent_member_update(tenants, attempt):
    c = tenants
    denied = (lambda: mm.remove_member(c.ids["admin"], c.a, c.ids["oa"])) if attempt == "remove-owner" else (
        lambda: mm.update_member(c.ids["admin"], c.a, c.ids["oa"], "viewer"))
    a, b = c.race(lambda: mm.update_member(c.ids["oa"], c.a, c.ids["member"], "editor"), denied,
                  expect_wait=False)
    success(a); assert b["outcome"] == "InsufficientWorkspacePermissions", b
    with c.factory() as s:
        assert s.get(Workspace, c.a).owner_id == c.ids["oa"]
        assert s.get(WorkspaceMember, (c.a, c.ids["oa"])) is None
    assert member(c, c.a, c.ids["member"]) == "editor"
    c.details["not_applicable"] = "No last-admin invariant exists: owner_id is the single ownership authority; only defined owner protection is asserted. Rejection occurs at the preliminary privacy gate, not a fabricated lock wait."


@pytest.mark.pg_case("PG-CONC-09", "concurrency")
def test_shared_users_are_locked_in_identical_sorted_order(tenants):
    c = tenants
    a, b = c.race(lambda: mm.add_member(c.ids["oa"], c.a, c.ids["ob"], "viewer"),
                  lambda: mm.add_member(c.ids["ob"], c.b, c.ids["oa"], "viewer"), expect_wait=False)
    success(a); success(b)
    expected = sorted([str(c.ids["oa"]), str(c.ids["ob"])], key=lambda x: int(x.replace("-", ""), 16))
    for worker in ("A", "B"):
        for table in ("users", "workspace_members"):
            requested = [r for r in c.timeline if r["kind"] == "lock_requested" and r["worker"] == worker and r["table"] == table]
            ids = [next(v for v in r["targets"] if v in expected) for r in requested]
            assert ids == expected
        kinds = [r["table"] for r in c.timeline if r["kind"] == "lock_requested" and r["worker"] == worker]
        assert kinds == ["users", "users", "workspaces", "workspace_members", "workspace_members"]
    assert member(c, c.a, c.ids["ob"]) == member(c, c.b, c.ids["oa"]) == "viewer"
    c.details["coverage_boundary"] = "Shared User SHARE locks are compatible; both transactions overlap on separate workspaces. Observed request order and covered outcomes do not prove global deadlock freedom."


@pytest.mark.pg_case("PG-CONC-10", "concurrency")
def test_lock_timeout_rolls_back_and_next_transaction_works(tenants):
    c = tenants
    a, b = c.race(lambda: ws.update_workspace(c.ids["oa"], c.a, c.prefix+"_winner"),
                  lambda: ws.update_workspace(c.ids["admin"], c.a, c.prefix+"_must_rollback"), timeout_b=True)
    success(a)
    assert b["outcome"] == "OperationalError" and b["sqlstate"] == "55P03", b
    assert name(c) == c.prefix+"_winner"
    ws.update_workspace(c.ids["oa"], c.a, c.prefix+"_recovered")
    assert name(c) == c.prefix+"_recovered"
