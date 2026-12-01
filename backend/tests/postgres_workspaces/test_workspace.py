"""Group B: production routes/services/JWT/RBAC with real app transactions."""
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.db.workspace_session import workspace_write_session
from app.models import Workspace, WorkspaceMember
from app.services import workspaces, workspace_members as members
from app.services.workspace_access import InsufficientWorkspacePermissions

pytestmark = pytest.mark.postgres_integration


def path(c, tail=""):
    return "/api/v1/workspaces/"+str(c.a)+tail


@pytest.mark.pg_case("PG-WS-01", "workspace")
def test_create_workspace_owner_is_implicit(tenants):
    c = tenants
    response = c.api("POST", "/api/v1/workspaces", "oa", json={"name": c.prefix+"_api"})
    assert response.status_code == 201
    from uuid import UUID
    wid = UUID(response.json()["id"])
    with c.factory() as s:
        assert s.get(Workspace, wid).owner_id == c.ids["oa"]
        assert s.get(WorkspaceMember, (wid, c.ids["oa"])) is None
    listed = c.api("GET", "/api/v1/workspaces/"+str(wid)+"/members", "oa").json()
    assert listed["total"] == 1 and listed["items"][0]["role"] == "owner"


@pytest.mark.pg_case("PG-WS-02", "workspace")
def test_authorized_update_is_persisted(tenants):
    c = tenants
    response = c.api("PATCH", path(c), "admin", json={"name": c.prefix+"_updated"})
    assert response.status_code == 200
    with c.factory() as s:
        assert s.get(Workspace, c.a).name == c.prefix+"_updated"


@pytest.mark.pg_case("PG-WS-03", "workspace")
def test_owner_delete_cascades_members_but_preserves_users(tenants):
    c = tenants; users = c.state()["users"]
    assert c.api("DELETE", path(c), "oa").status_code == 204
    with c.factory() as s:
        assert s.get(Workspace, c.a) is None
        assert not s.execute(select(WorkspaceMember).where(WorkspaceMember.workspace_id == c.a)).all()
    assert c.state()["users"] == users
    assert len(c.state()["workspaces"]) == 1


@pytest.mark.pg_case("PG-MEMBER-01", "members")
def test_add_specified_role_and_duplicate_conflict(tenants):
    c = tenants; body = {"user_id": str(c.ids["candidate"]), "role": "viewer"}
    response = c.api("POST", path(c, "/members"), "admin", json=body)
    assert response.status_code == 201 and response.json()["role"] == "viewer"
    before = c.state()
    assert c.api("POST", path(c, "/members"), "admin", json=body).status_code == 409
    assert c.state() == before


@pytest.mark.pg_case("PG-MEMBER-02", "members")
def test_remove_member_preserves_others_and_owner(tenants):
    c = tenants; before = c.state()["members"]
    assert c.api("DELETE", path(c, "/members/"+str(c.ids["member"])), "admin").status_code == 204
    after = c.state()["members"]
    assert after == [x for x in before if x[:2] != (str(c.a), str(c.ids["member"]))]
    unchanged = c.state()
    assert c.api("DELETE", path(c, "/members/"+str(c.ids["oa"])), "oa").status_code == 403
    assert c.state() == unchanged


@pytest.mark.pg_case("PG-MEMBER-03", "members")
def test_role_update_is_workspace_scoped(tenants):
    c = tenants; endpoint = path(c, "/members/"+str(c.ids["member"]))
    assert c.api("PATCH", endpoint, "admin", json={"role": "editor"}).status_code == 200
    with c.factory() as s:
        assert s.get(WorkspaceMember, (c.a, c.ids["member"])).role == "editor"
        assert s.get(WorkspaceMember, (c.b, c.ids["member"])).role == "viewer"
    before = c.state()
    assert c.api("PATCH", endpoint, "admin", json={"role": "admin"}).status_code == 403
    assert c.api("PATCH", endpoint, "oa", json={"role": "owner"}).status_code == 422
    assert c.state() == before


@pytest.mark.pg_case("PG-RBAC-01", "rbac")
@pytest.mark.parametrize("actor", ["editor", "viewer"])
def test_low_roles_read_but_cannot_mutate(tenants, actor):
    c = tenants; before = c.state()
    assert c.api("GET", path(c), actor).status_code == 200
    assert c.api("PATCH", path(c), actor, json={"name": c.prefix+"_denied"}).status_code == 403
    assert c.api("DELETE", path(c), actor).status_code == 403
    assert c.api("POST", path(c, "/members"), actor,
                 json={"user_id": str(c.ids["candidate"]), "role": "viewer"}).status_code == 403
    assert c.state() == before


@pytest.mark.pg_case("PG-RBAC-02", "rbac")
def test_cross_workspace_and_missing_resources_do_not_leak_or_write(tenants):
    c = tenants; before = c.state()
    b = "/api/v1/workspaces/"+str(c.b)
    for method, endpoint, kwargs in [
        ("GET", b, {}), ("PATCH", b, {"json": {"name": c.prefix+"_denied"}}),
        ("DELETE", b, {}), ("GET", b+"/members", {}),
        ("POST", b+"/members", {"json": {"user_id": str(c.ids["candidate"]), "role": "viewer"}}),
    ]:
        assert c.api(method, endpoint, "admin", **kwargs).status_code == 404
    assert c.api("GET", path(c)).status_code == 401
    from uuid import uuid4
    assert c.api("GET", "/api/v1/workspaces/"+str(uuid4()), "oa").status_code == 404
    assert c.state() == before


@pytest.mark.pg_case("PG-RBAC-03", "rbac")
def test_committed_role_revocation_rejects_next_write(tenants):
    c = tenants
    members.update_member(c.ids["oa"], c.a, c.ids["admin"], "viewer")
    before = c.state()
    assert c.api("PATCH", path(c), "admin", json={"name": c.prefix+"_denied"}).status_code == 403
    assert c.state() == before


@pytest.mark.pg_case("PG-WS-TX-01", "workspace")
def test_production_transaction_manager_rolls_back_multiple_writes(tenants):
    c = tenants; wid = None
    with pytest.raises(IntegrityError) as caught:
        with workspace_write_session() as s:
            workspace = Workspace(owner_id=c.ids["oa"], name=c.prefix+"_atomic")
            s.add(workspace); s.flush(); wid = workspace.id
            s.add(WorkspaceMember(workspace_id=wid, user_id=c.ids["member"], role="viewer")); s.flush()
            s.add(WorkspaceMember(workspace_id=wid, user_id=c.ids["candidate"], role="owner")); s.flush()
    assert caught.value.orig.sqlstate == "23514"
    with c.factory() as s:
        assert s.get(Workspace, wid) is None
        assert not s.execute(select(WorkspaceMember).where(WorkspaceMember.workspace_id == wid)).all()
    c.details["coverage_boundary"] = "Actual production transaction manager, multiple real ORM writes; current services each write one row or use database CASCADE, so no invented multi-write service is claimed."


@pytest.mark.pg_case("PG-WS-TX-01-NATURAL", "workspace")
def test_natural_service_failure_has_no_partial_state(tenants):
    c = tenants; missing = c.user("not_inserted").id; before = c.state()
    with pytest.raises(members.MemberNotFound):
        members.add_member(c.ids["oa"], c.a, missing, "viewer")
    assert c.state() == before
