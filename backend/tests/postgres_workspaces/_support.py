"""Owned business rows and bounded observation for the existing protected Engine."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from threading import Event, RLock, local
from time import monotonic
from uuid import UUID, uuid4
import asyncio
import hashlib
import json
import os

import httpx
from sqlalchemy import delete, event, func, select, text

from app.core.token import issue_access_token
from app.models import User, Workspace, WorkspaceMember
from app.services import workspaces, workspace_members
from tests.postgres import policy


def lock_kind(sql):
    lowered = sql.lower()
    if " for update" not in lowered and " for share" not in lowered:
        return None
    for name in ("workspace_members", "workspaces", "users"):
        if "from " + name in lowered:
            return name
    return None


class Case:
    def __init__(self, engine, factory, auth, request):
        self.engine, self.factory, self.auth = engine, factory, auth
        self.node = request.node.nodeid
        marker = request.node.get_closest_marker("pg_case")
        self.code, self.group = marker.args
        self.started = monotonic()
        self.mutex, self.thread = RLock(), local()
        self.users, self.spaces, self.members = {}, {}, set()
        self.sessions, self.pids, self.timeline = [], {}, []
        self.details, self.workers_done = {}, True
        self.before_lock = self.after_lock = None
        run = os.environ.get("PAPERPILOT_PG_RUN_ID", "")
        directory = Path(os.environ.get("PAPERPILOT_PG_RUN_DIR", ""))
        if not run or not run.replace("_", "").replace("-", "").isalnum():
            raise RuntimeError("A scoped business-test run ID is required")
        expected = Path(r"D:\PostgreSQL\paperpilot_concurrency_17_ops\records")
        if directory.parent != expected or not directory.name.startswith("4b-2-") or not directory.is_dir():
            raise RuntimeError("A new approved business-test evidence directory is required")
        key = run + "-" + hashlib.sha256(self.node.encode()).hexdigest()[:10]
        self.prefix = "pg_concurrency_" + key
        self.receipt = directory / (key + ".json")
        self.journal = directory / (key + "-owned.jsonl")
        self.receipt.touch(exist_ok=False)
        self.journal.touch(exist_ok=False)
        self.result = dict(code=self.code, group=self.group, node=self.node, run_id=run,
                           status="RUNNING", real_postgresql=True, cleanup="NOT RUN",
                           engine_disposed=False)

    def emit(self, kind, **values):
        with self.mutex:
            row = dict(sequence=len(self.timeline)+1, seconds=round(monotonic()-self.started, 6),
                       kind=kind, worker=getattr(self.thread, "role", "control"), **values)
            self.timeline.append(row)
            return row

    def intent(self, kind, **values):
        with self.mutex, self.journal.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(kind=kind, **values), ensure_ascii=True)+"\n")
            stream.flush()

    def user(self, label):
        uid = uuid4()
        email = self.prefix + "_" + label + "_" + uid.hex[:6] + "@example.test"
        with self.mutex:
            self.users[uid] = email
            self.intent("user", id=str(uid), email=email)
        return User(id=uid, email=email, password_hash="synthetic-postgres-business-only", is_active=True)

    def track(self, session, flush_context, instances):
        with self.mutex:
            for row in session.new:
                if isinstance(row, User):
                    if row.id not in self.users or self.users[row.id] != row.email:
                        raise RuntimeError("Unowned business-test User refused before INSERT")
                elif isinstance(row, Workspace):
                    if row.owner_id not in self.users:
                        raise RuntimeError("Unowned Workspace owner refused before INSERT")
                    if row.id is None:
                        row.id = uuid4()
                    self.spaces[row.id] = row.owner_id
                    self.intent("workspace", id=str(row.id), owner_id=str(row.owner_id))
                elif isinstance(row, WorkspaceMember):
                    if row.workspace_id not in self.spaces or row.user_id not in self.users:
                        raise RuntimeError("Unowned membership refused before INSERT")
                    self.members.add((row.workspace_id, row.user_id))
                    self.intent("member", workspace_id=str(row.workspace_id), user_id=str(row.user_id))

    def began(self, session, transaction, connection):
        # Observe through the already attested Connection; never share a Session.
        pid, isolation = connection.exec_driver_sql(
            "SELECT pg_backend_pid(), current_setting('transaction_isolation')").one()
        assert isolation == "read committed"
        with self.mutex:
            if session not in self.sessions:
                self.sessions.append(session)
            role = getattr(self.thread, "role", "control")
            if role in ("A", "B"):
                previous = self.pids.setdefault(role, pid)
                assert previous == pid
            self.emit("transaction_started", pid=pid, isolation=isolation,
                      session_id=id(session), connection_id=id(connection))

    def before(self, connection, cursor, sql, parameters, context, many):
        kind = lock_kind(sql)
        if kind is None:
            return
        values = context.compiled_parameters[0] if context.compiled_parameters else {}
        targets = [str(v) for v in values.values() if isinstance(v, UUID)]
        self.emit("lock_requested", table=kind, targets=targets)
        if self.before_lock:
            self.before_lock(kind)

    def after(self, connection, cursor, sql, parameters, context, many):
        kind = lock_kind(sql)
        if kind is None:
            return
        self.emit("lock_statement_returned", table=kind)
        if self.after_lock:
            self.after_lock(kind)

    def counts(self):
        with self.factory() as session:
            return {m.__tablename__: session.scalar(select(func.count()).select_from(m))
                    for m in (User, Workspace, WorkspaceMember)}

    def state(self):
        with self.factory() as session:
            return dict(users=sorted((str(x), active) for x, active in session.execute(select(User.id, User.is_active))),
                        workspaces=sorted((str(i), str(o), n) for i, o, n in session.execute(select(Workspace.id, Workspace.owner_id, Workspace.name))),
                        members=sorted((str(w), str(u), r) for w, u, r in session.execute(select(WorkspaceMember.workspace_id, WorkspaceMember.user_id, WorkspaceMember.role))))

    def seed(self):
        rows = {name: self.user(name) for name in ("oa", "ob", "admin", "editor", "viewer", "member", "candidate", "candidate2")}
        with self.factory.begin() as session:
            session.add_all(rows.values())
        self.ids = {name: row.id for name, row in rows.items()}
        self.a = workspaces.create_workspace(self.ids["oa"], self.prefix + "_A").id
        self.b = workspaces.create_workspace(self.ids["ob"], self.prefix + "_B").id
        for name, role in (("admin", "admin"), ("editor", "editor"), ("viewer", "viewer"), ("member", "viewer")):
            workspace_members.add_member(self.ids["oa"], self.a, self.ids[name], role)
        workspace_members.add_member(self.ids["ob"], self.b, self.ids["member"], "viewer")
        return self

    def api(self, method, path, actor=None, **kwargs):
        from app.main import app
        if actor is not None:
            kwargs["headers"] = {"Authorization": "Bearer " + issue_access_token(self.ids[actor], self.auth)}
        async def send():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://business-test") as client:
                return await client.request(method, path, **kwargs)
        return asyncio.run(send())

    def wait_for_blocker(self, blocked, blocker):
        deadline = monotonic() + 4
        with self.engine.connect() as connection:
            while monotonic() < deadline:
                row = connection.execute(text("""SELECT pid, wait_event_type, wait_event,
                    pg_blocking_pids(pid) AS blockers, state FROM pg_stat_activity WHERE pid=:pid"""),
                    {"pid": blocked}).mappings().one()
                observed = dict(row)
                connection.rollback()  # Refresh the statistics snapshot each bounded poll.
                if row["wait_event_type"] == "Lock" and blocker in row["blockers"]:
                    self.emit("postgres_lock_wait", **observed)
                    return observed
                Event().wait(0.02)
        raise AssertionError("Expected PostgreSQL lock wait was not observed")

    def race(self, operation_a, operation_b, *, expect_wait=True, timeout_b=False):
        locked, attempted, release = Event(), Event(), Event()
        captured = {"A": False}
        def before(kind):
            if getattr(self.thread, "role", None) == "B" and kind == "workspaces":
                attempted.set()
        def after(kind):
            if getattr(self.thread, "role", None) == "A" and kind == "workspaces" and not captured["A"]:
                captured["A"] = True
                locked.set()
                if not release.wait(20):
                    raise AssertionError("Bounded concurrency release deadline exceeded")
        def worker(role, operation):
            self.thread.role = role
            self.emit("worker_started")
            try:
                value = operation()
                result = {"outcome": "success", "value": value.model_dump(mode="json") if hasattr(value, "model_dump") else value}
            except Exception as error:
                sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
                result = {"outcome": type(error).__name__, "sqlstate": sqlstate if isinstance(sqlstate, str) and len(sqlstate)==5 else None}
                trace = error.__traceback__
                result["locations"] = []
                while trace:
                    result["locations"].append(dict(file=Path(trace.tb_frame.f_code.co_filename).name,
                                                    function=trace.tb_frame.f_code.co_name, line=trace.tb_lineno))
                    trace = trace.tb_next
            self.emit("worker_finished", result=result)
            return result
        executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="paperpilot-owned")
        futures = []
        self.before_lock, self.after_lock, self.workers_done = before, after, False
        try:
            futures.append(executor.submit(worker, "A", operation_a))
            assert locked.wait(8), "Transaction A did not obtain its workspace lock"
            futures.append(executor.submit(worker, "B", operation_b))
            if expect_wait:
                assert attempted.wait(8), "Transaction B did not request its workspace lock"
                assert self.pids["A"] != self.pids["B"]
                observed = self.wait_for_blocker(self.pids["B"], self.pids["A"])
                if timeout_b:
                    result_b = futures[1].result(timeout=8)
                else:
                    release.set()
                    result_b = futures[1].result(timeout=20)
            else:
                result_b = futures[1].result(timeout=8)
                observed = None
            release.set()
            result_a = futures[0].result(timeout=20)
            assert self.pids["A"] != self.pids["B"]
            self.details.update(transactions={"A": result_a, "B": result_b}, backend_pids=dict(self.pids),
                                real_concurrency=True, lock_wait=observed)
            return result_a, result_b
        finally:
            release.set()
            for future in futures:
                if not future.done():
                    try:
                        future.result(timeout=20)
                    except FutureTimeout:
                        pass
            self.workers_done = all(f.done() for f in futures)
            executor.shutdown(wait=self.workers_done, cancel_futures=True)
            self.before_lock = self.after_lock = None
            if not self.workers_done:
                raise RuntimeError("Workers remain active; cleanup is blocked")

    def cleanup(self):
        if not self.workers_done or self.engine.pool.checkedout():
            raise RuntimeError("Active workers or borrowed connections block cleanup")
        state = policy.state(self.engine)
        if state is None or state.failed or state.closed:
            raise RuntimeError("Stopped Engine cannot authorize cleanup")
        assert all(not s.in_transaction() for s in self.sessions)
        with self.factory.begin() as session:
            users = list(session.execute(select(User.id, User.email).where(User.id.in_(self.users))))
            spaces = list(session.execute(select(Workspace.id, Workspace.owner_id).where(Workspace.id.in_(self.spaces))))
            members = list(session.execute(select(WorkspaceMember.workspace_id, WorkspaceMember.user_id).where(WorkspaceMember.workspace_id.in_(self.spaces))))
            if any(self.users.get(i) != email for i, email in users) or any(self.spaces.get(i) != owner for i, owner in spaces) or not set(members) <= self.members:
                raise RuntimeError("Unowned rows block scoped cleanup")
            if self.spaces:
                session.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id.in_(self.spaces)))
                session.execute(delete(Workspace).where(Workspace.id.in_(self.spaces), Workspace.owner_id.in_(self.users)))
            if self.users:
                session.execute(delete(User).where(User.id.in_(self.users)))
        self.result["final_counts"] = self.counts()
        assert all(n == 0 for n in self.result["final_counts"].values())
        assert self.engine.pool.checkedout() == 0
        self.result["cleanup"] = "PASS"

    def dump(self):
        self.result.update(seconds=round(monotonic()-self.started, 6), workers_done=self.workers_done,
                           owned_users=[str(i) for i in self.users], owned_workspaces=[str(i) for i in self.spaces],
                           owned_members=[[str(w), str(u)] for w, u in sorted(self.members)],
                           evidence=self.details, timeline=self.timeline)
        self.receipt.write_text(json.dumps(self.result, ensure_ascii=True, indent=2)+"\n", encoding="utf-8")
