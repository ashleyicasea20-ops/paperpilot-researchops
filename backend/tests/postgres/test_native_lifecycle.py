"""Real PostgreSQL dialect initialization and library logging, entirely offline."""
import logging
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import registry
from sqlalchemy.dialects.postgresql.base import PGDialect
from tests.postgres import engine as engines,safety
from tests.postgres._synthetic import Lab,DBAPI
from tests.postgres.settings import PgOptIn,PgSafetyError
from tests.postgres._process import BACKEND,run_pytest

class ReviewDialect(PGDialect):
    driver="synthetic"
    supports_statement_cache=True

def test_real_postgresql_dialect_initializes_before_business_lease(settings,opt_in,snapshot,monkeypatch):
    registry.register("postgresql.reviewsynthetic",__name__,"ReviewDialect")
    lab=Lab()
    values={"select pg_catalog.version()":"PostgreSQL 17.12 on synthetic",
            "select current_schema()":"public",
            "show transaction isolation level":"read committed",
            "show standard_conforming_strings":"on"}
    from tests.postgres._synthetic import Cursor
    original=Cursor.execute
    def execute(cursor,statement,parameters=None):
        original(cursor,statement,parameters)
        cursor.value=values.get(statement.strip().lower(),1)
        cursor.description=[("value",None,None,None,None,None,None)]
    monkeypatch.setattr(Cursor,"execute",execute)
    monkeypatch.setattr(Cursor,"fetchone",lambda c:(c.value,))
    monkeypatch.setattr(safety,"read_snapshot",lambda c:snapshot)
    engine=create_engine("postgresql+reviewsynthetic://",creator=lab.connect,
                         module=SimpleNamespace(paramstyle="named",Error=RuntimeError))
    engines._attach(engine,settings,opt_in,mode="synthetic")
    try:
        with engine.connect() as connection:
            safety.require_verified(connection)
            assert engine.dialect.server_version_info==(17,12)
            assert engine.dialect.default_schema_name=="public"
            assert engine.dialect.default_isolation_level=="READ COMMITTED"
    finally:engine.dispose()
    assert lab.created==1

def test_pool_cleanup_logs_do_not_expose_diagnostics(settings,opt_in,snapshot,monkeypatch,caplog):
    marker="synthetic-pool-cleanup-private-marker"
    monkeypatch.setattr(safety,"read_snapshot",lambda c:snapshot)
    engine=engines.create_offline_test_engine(settings,opt_in)
    connection=engine.connect()
    def fail(*a,**k):raise RuntimeError(marker)
    with monkeypatch.context() as patch:
        patch.setattr(DBAPI,"rollback",fail)
        patch.setattr(DBAPI,"close",fail)
        with pytest.raises(PgSafetyError):
            safety.verify_connection(connection,settings,PgOptIn())
    try:
        assert marker not in caplog.text
        assert caplog.records
    finally:
        connection.close()
        engine.dispose()

def test_psycopg_debug_logs_do_not_expose_native_errors():
    marker="synthetic-native-private-marker"
    env=dict(PAPERPILOT_PG_TEST_ENABLE="1",PAPERPILOT_PG_TEST_HOST="127.0.0.1",
             PAPERPILOT_PG_TEST_PORT="55432",PAPERPILOT_PG_TEST_DB_NAME="paperpilot_concurrency_test",
             PAPERPILOT_PG_TEST_USER="paperpilot_test_app",PAPERPILOT_PG_TEST_PASSWORD=marker,
             PAPERPILOT_PG_TEST_ENVIRONMENT_ID="d36d4edc-fbb5-4c6c-880b-a9bbb433c617")
    prelude=("import logging,psycopg\nlogging.basicConfig(level=logging.DEBUG)\n"
             "from tests.postgres import _physical_fence\n"
             "_physical_fence.failure=psycopg.OperationalError("+repr(marker)+")\n")
    result=run_pytest(["--pg-test","-q",str(BACKEND/"tests/postgres/_runtime_probe.py")+"::test_actual_runtime_permission"],
                      extra_environment=env,controlled=True,prelude=prelude)
    output=result.stdout+result.stderr
    assert result.returncode==0,output
    assert "DRIVER_SUBSTITUTES=1" in output
    assert marker not in output

@pytest.mark.parametrize("statement",[
    "UPDATE workspaces SET name='synthetic'",
    "SELECT 1",
    "select pg_catalog.version(); UPDATE workspaces SET name='synthetic'",
    "select pg_catalog.version() -- unexpected",
])
def test_dialect_initialization_cannot_issue_business_sql(statement,settings,opt_in):
    registry.register("postgresql.reviewreject",__name__,"RejectingDialect")
    lab=Lab()
    engine=create_engine("postgresql+reviewreject://",creator=lab.connect,
                         module=SimpleNamespace(paramstyle="named",Error=RuntimeError))
    engine.dialect.review_statement=statement
    engines._attach(engine,settings,opt_in,mode="synthetic")
    try:
        with pytest.raises(Exception):
            engine.connect()
        from tests.postgres import policy
        assert policy.state(engine).failed
        assert lab.statements==[]
        created=lab.created
        with pytest.raises(PgSafetyError):engine.connect()
        assert lab.created==created
    finally:engine.dispose()

class RejectingDialect(ReviewDialect):
    def initialize(self,connection):
        connection.exec_driver_sql(self.review_statement)

def test_initialization_permission_expires_before_business_use(settings,opt_in,snapshot,monkeypatch):
    registry.register("postgresql.reviewexpired",__name__,"RetainingDialect")
    lab=Lab()
    monkeypatch.setattr(safety,"read_snapshot",lambda c:snapshot)
    engine=create_engine("postgresql+reviewexpired://",creator=lab.connect,
                         module=SimpleNamespace(paramstyle="named",Error=RuntimeError))
    engines._attach(engine,settings,opt_in,mode="synthetic")
    try:
        with engine.connect() as business:
            safety.require_verified(business)
            before=len(lab.statements)
            with pytest.raises(PgSafetyError):
                engine.dialect.retained.exec_driver_sql("select pg_catalog.version()")
            assert len(lab.statements)==before
    finally:engine.dispose()

class RetainingDialect(ReviewDialect):
    def initialize(self,connection):
        self.retained=connection
        # No dialect query is needed for this lifecycle-only negative test.

def test_initialization_callback_rejects_invalidated_connection_without_reconnect(settings,opt_in,snapshot,monkeypatch):
    monkeypatch.setattr(safety,"read_snapshot",lambda c:snapshot)
    engine=engines.create_offline_test_engine(settings,opt_in)
    connection=engine.connect()
    connection.invalidate()
    before=engine._review_lab.created
    try:
        with pytest.raises(PgSafetyError):engine.dialect.initialize(connection)
        assert engine._review_lab.created==before
    finally:connection.close();engine.dispose()


# R4: use real SQLAlchemy scalar dispatch/events and the pinned PostgreSQL
# dialect. Only the existing non-network transport and catalog rows are synthetic.
@pytest.mark.parametrize("entry", ["dialect", "positional", "keyword"])
def test_scalar_btree_reflection_has_attestation_scope(
    guard_lab, monkeypatch, snapshot, entry,
):
    import hashlib
    from sqlalchemy import event
    from sqlalchemy.dialects.postgresql import pg_catalog
    from tests.postgres import dbapi
    from tests.postgres._guard_cases import Cursor

    scopes, native_queries = [], []
    original = Cursor.execute
    def execute(cursor, sql, parameters=None):
        if "pg_catalog.pg_am" in sql:
            scope = dbapi._executing.get()
            assert scope is scopes[-1] and scope.active and scope.used
            assert scope.wire == sql
            assert parameters == {"amname_1": "btree"}
            native_queries.append(sql)
        return original(cursor, sql, parameters)
    monkeypatch.setattr(Cursor, "execute", execute)
    with guard_lab(psycopg_dialect=True) as case:
        def observe(connection, cursor, sql, parameters, context, many):
            if "pg_catalog.pg_am" in sql:
                scope = dbapi._executing.get()
                assert type(scope) is dbapi._Statement and scope in dbapi._statements
                assert scope.active and not scope.used
                assert scope.connection is context.root_connection is connection
                assert scope.driver is connection.connection.driver_connection
                assert scope.wire == context.unicode_statement == sql
                assert context.compiled.statement.is_select
                assert safety._verifying.get() == id(connection)
                assert connection not in safety._leases
                scopes.append(scope)
        # The existing engine listener runs first and must approve this scope.
        event.listen(case.engine, "before_cursor_execute", observe)
        def read_snapshot(connection):
            dialect = connection.dialect
            statement = dialect._pg_am_query.where(pg_catalog.pg_am.c.amname == "btree")
            if entry == "dialect":
                value = dialect._load_pg_am_btree_oid(connection)
            elif entry == "positional":
                value = connection.scalar(statement)
            else:
                value = connection.scalar(statement=statement)
            assert value == 1
            assert dbapi._executing.get() is None
            return snapshot
        monkeypatch.setattr(safety, "read_snapshot", read_snapshot)
        with case.engine.connect() as connection:
            safety.require_verified(connection)
        assert len(scopes) == len(native_queries) == 1
        assert hashlib.sha256(native_queries[0].encode()).hexdigest() == (
            "2b96dcd82d7039c7f9d94e5785000cee462a37b8feb724e9000321990feaddb2")
        assert not scopes[0].active and scopes[0] not in dbapi._statements
        assert dbapi._executing.get() is None


@pytest.mark.parametrize("entry", ["scalar", "scalar-keyword", "execute", "driver-sql", "scalars"])
def test_scalar_execution_entry_compatibility(guard_lab, entry):
    from sqlalchemy import text
    from tests.postgres import dbapi
    with guard_lab(psycopg_dialect=True) as case, case.engine.connect() as connection:
        safety.require_verified(connection)
        before = len(case.lab.sql)
        statement = text("SELECT 1")
        if entry == "scalar":
            value = connection.scalar(statement)
        elif entry == "scalar-keyword":
            value = connection.scalar(statement=statement)
        elif entry == "execute":
            value = connection.execute(statement).scalar()
        elif entry == "driver-sql":
            value = connection.exec_driver_sql("SELECT 1").scalar()
        else:
            value = connection.scalars(statement).first()
        assert value == 1 and len(case.lab.sql) == before + 1
        assert dbapi._executing.get() is None


@pytest.mark.parametrize("ending", ["revoked", "ticket-mismatch", "fused"])
@pytest.mark.parametrize("keyword", [False, True])
def test_scalar_rejects_invalid_lease_before_native_execution(guard_lab, ending, keyword):
    from sqlalchemy import text
    from tests.postgres import dbapi, policy
    with guard_lab() as case, case.engine.connect() as connection:
        if ending == "revoked":
            safety.revoke(connection)
        elif ending == "ticket-mismatch":
            connection.info[safety._TICKET] = object()
        else:
            policy.trip(case.engine)
        before = len(case.lab.sql), case.lab.created
        with pytest.raises(PgSafetyError):
            if keyword:
                connection.scalar(statement=text("SELECT 1"))
            else:
                connection.scalar(text("SELECT 1"))
        assert (len(case.lab.sql), case.lab.created) == before
        assert dbapi._executing.get() is None


def test_scalar_unverified_initialization_connection_cannot_execute(
    guard_lab, settings, opt_in,
):
    from sqlalchemy import text
    from tests.postgres import dbapi
    registry.register("postgresql.r4retained", __name__, "RetainingDialect")
    with guard_lab() as case:
        engine = create_engine("postgresql+r4retained://", creator=case.lab.connect,
                               module=SimpleNamespace(paramstyle="named", Error=RuntimeError))
        engines._attach(engine, settings, opt_in, mode="synthetic")
        try:
            with engine.connect() as connection:
                safety.require_verified(connection)
                retained = engine.dialect.retained
                assert retained is not connection and retained not in safety._leases
                before = len(case.lab.sql)
                with pytest.raises(PgSafetyError):
                    retained.scalar(text("SELECT 1"))
                assert len(case.lab.sql) == before
                assert dbapi._executing.get() is None
        finally:
            engine.dispose()


@pytest.mark.parametrize("kind", ["text-select", "text-write", "compiled-write"])
@pytest.mark.parametrize("keyword", [False, True])
def test_scalar_attestation_rejects_unapproved_statements_before_native_execution(
    guard_lab, monkeypatch, kind, keyword,
):
    from sqlalchemy import column, table, text, update
    from tests.postgres import dbapi, policy
    statement = {
        "text-select": text("SELECT 1"),
        "text-write": text("UPDATE workspaces SET name='synthetic'"),
        "compiled-write": update(table("workspaces", column("name"))).values(name="synthetic"),
    }[kind]
    before = []
    with guard_lab(psycopg_dialect=True) as case:
        def read_snapshot(connection):
            before.append(len(case.lab.sql))
            if keyword:
                return connection.scalar(statement=statement)
            return connection.scalar(statement)
        monkeypatch.setattr(safety, "read_snapshot", read_snapshot)
        with pytest.raises(PgSafetyError):
            case.engine.connect()
        assert before and len(case.lab.sql) == before[0]
        assert dbapi._executing.get() is None
        assert policy.state(case.engine).failed


@pytest.mark.parametrize("kind", ["not-execution-context", "wrong-root", "wrong-wire"])
def test_scalar_wrong_execution_context_is_rejected_before_native_execution(
    guard_lab, monkeypatch, snapshot, kind,
):
    from copy import copy
    from sqlalchemy import event
    from tests.postgres import dbapi, policy
    before = []
    with guard_lab(psycopg_dialect=True) as case:
        def corrupt_context(connection, cursor, sql, parameters, context, many):
            if "pg_catalog.pg_am" not in sql:
                return
            before.append(len(case.lab.sql))
            if kind == "not-execution-context":
                wrong = object()
            else:
                wrong = copy(context)
                if kind == "wrong-root":
                    wrong.root_connection = object()
                else:
                    wrong.unicode_statement = "SELECT 999"
            try:
                dbapi.approve_verification_statement(connection, sql, wrong)
            except PgSafetyError as error:
                assert str(error) == "Unapproved PostgreSQL attestation query"
                raise
            pytest.fail("A forged execution context was accepted")
        event.listen(case.engine, "before_cursor_execute", corrupt_context)
        def read_snapshot(connection):
            connection.dialect._load_pg_am_btree_oid(connection)
            return snapshot
        monkeypatch.setattr(safety, "read_snapshot", read_snapshot)
        with pytest.raises(PgSafetyError):
            case.engine.connect()
        assert before and len(case.lab.sql) == before[0]
        assert dbapi._executing.get() is None
        assert policy.state(case.engine).failed


@pytest.mark.parametrize("phase", ["attestation", "leased"])
def test_scalar_native_exception_always_clears_execution_scope(
    guard_lab, monkeypatch, snapshot, phase,
):
    from sqlalchemy import text
    from tests.postgres import dbapi, policy
    from tests.postgres._guard_cases import Cursor
    scopes = []
    original = Cursor.execute
    def execute(cursor, sql, parameters=None):
        if (phase == "attestation" and "pg_catalog.pg_am" in sql) or (
                phase == "leased" and sql == "SELECT 1"):
            scope = dbapi._executing.get()
            assert type(scope) is dbapi._Statement and scope.active
            assert scope in dbapi._statements
            if phase == "attestation":
                assert scope.used and scope.wire == sql
            scopes.append(scope)
            raise RuntimeError("synthetic scalar transport failure")
        return original(cursor, sql, parameters)
    monkeypatch.setattr(Cursor, "execute", execute)
    with guard_lab(psycopg_dialect=True) as case:
        if phase == "attestation":
            def read_snapshot(connection):
                connection.dialect._load_pg_am_btree_oid(connection)
                return snapshot
            monkeypatch.setattr(safety, "read_snapshot", read_snapshot)
            with pytest.raises(PgSafetyError):
                case.engine.connect()
            assert policy.state(case.engine).failed
        else:
            with case.engine.connect() as connection:
                with pytest.raises(RuntimeError, match="synthetic scalar transport failure"):
                    connection.scalar(text("SELECT 1"))
                assert dbapi._executing.get() is None
        assert len(scopes) == 1
        assert not scopes[0].active and scopes[0] not in dbapi._statements
        assert dbapi._executing.get() is None


@pytest.fixture
def return_lab(guard_lab, monkeypatch):
    """Real Psycopg dialect/SQLAlchemy pool, existing non-network DBAPI only."""
    from contextlib import contextmanager
    import psycopg
    from tests.postgres._synthetic import DBAPI
    original = DBAPI.__init__
    def initialize(native, lab):
        original(native, lab)
        native.autocommit = False
        native.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
    monkeypatch.setattr(DBAPI, "__init__", initialize)
    @contextmanager
    def build():
        with guard_lab(psycopg_dialect=True) as case:
            # This is the value PostgreSQL's SHOW returns in this fixed cluster.
            case.engine.dialect.default_isolation_level = "READ COMMITTED"
            yield case
    return build


@pytest.mark.parametrize("ending", ["commit", "rollback", "implicit-rollback"])
def test_return_real_dialect_isolation_reset_and_fresh_checkout(return_lab, ending):
    from sqlalchemy import event
    from tests.postgres import safety
    with return_lab() as case:
        verified = []
        event.listen(case.engine, "engine_connect", lambda c: verified.append(c))
        connection = case.engine.connect()
        driver = connection.connection.driver_connection
        native = driver._native
        connection.execution_options(isolation_level="READ COMMITTED")
        assert connection.exec_driver_sql("SELECT 1").scalar() == 1
        if ending != "implicit-rollback":
            getattr(connection, ending)()
        connection.close()
        assert connection.closed and case.engine.pool.checkedout() == 0
        with pytest.raises(PgSafetyError): safety.require_verified(connection)
        with pytest.raises(PgSafetyError): driver.execute("SELECT 1")
        with case.engine.connect() as fresh:
            safety.require_verified(fresh)
            assert fresh.connection.driver_connection is not driver
            assert fresh.connection.driver_connection._native is native
            assert fresh.exec_driver_sql("SELECT 1").scalar() == 1
        assert len(verified) == 2 and case.lab.created == 1


@pytest.mark.parametrize("operation", ["sql", "commit", "configuration", "other-connection", "copied-thread"])
def test_return_denies_business_and_foreign_configuration(return_lab, monkeypatch, operation):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from sqlalchemy import event
    from tests.postgres import dbapi
    from tests.postgres._synthetic import DBAPI
    original = DBAPI.__setattr__
    with return_lab() as case:
        connection = case.engine.connect()
        driver = connection.connection.driver_connection
        connection.execution_options(isolation_level="READ COMMITTED")
        other = case.engine.connect()
        other_driver = other.connection.driver_connection
        safety.revoke(other)
        observed = []
        def set_attribute(native, name, value):
            scope = dbapi._return_scope()
            if native is driver._native and scope is not None and scope.reset_step is not None:
                with pytest.raises(PgSafetyError): safety.require_verified(connection)
                before = len(case.lab.sql)
                if operation == "sql":
                    with pytest.raises(PgSafetyError): driver.execute("SELECT 1")
                elif operation == "commit":
                    with pytest.raises(PgSafetyError): driver.commit()
                elif operation == "configuration":
                    with pytest.raises(PgSafetyError): driver.read_only = False
                    with pytest.raises(PgSafetyError): driver.autocommit = True
                    # The current approved write was already consumed before
                    # entering this synthetic native setter.
                    with pytest.raises(PgSafetyError): driver.autocommit = False
                    from psycopg import IsolationLevel
                    with pytest.raises(PgSafetyError): driver.isolation_level = IsolationLevel.SERIALIZABLE
                elif operation == "other-connection":
                    with pytest.raises(PgSafetyError): other_driver.autocommit = False
                else:
                    context = copy_context()
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(context.run, setattr, driver, "autocommit", False)
                        with pytest.raises(PgSafetyError): future.result(timeout=3)
                assert len(case.lab.sql) == before
                observed.append(name)
            return original(native, name, value)
        monkeypatch.setattr(DBAPI, "__setattr__", set_attribute)
        def before_reset(proxy, record, state):
            if proxy is driver:
                # Merely being inside close() is not a configuration permit.
                with pytest.raises(PgSafetyError): proxy.autocommit = False
        event.listen(case.engine.pool, "reset", before_reset)
        connection.close()
        assert observed == ["autocommit", "isolation_level"]
        assert dbapi._returning.get() is None and not dbapi._returns
        with pytest.raises(PgSafetyError): driver.isolation_level = None
        other.close()


@pytest.mark.parametrize("failure", ["reset-setting", "pool-rollback", "physical-close"])
def test_return_failure_discards_checkout_and_stops_engine(return_lab, monkeypatch, failure):
    from tests.postgres import dbapi, policy
    from tests.postgres._synthetic import DBAPI
    original_set = DBAPI.__setattr__
    original_rollback = DBAPI.rollback
    with return_lab() as case:
        connection = case.engine.connect()
        driver = connection.connection.driver_connection
        record = driver._record()
        if failure != "pool-rollback":
            connection.execution_options(isolation_level="READ COMMITTED")
        def set_attribute(native, name, value):
            scope = dbapi._return_scope()
            if native is driver._native and scope is not None and scope.reset_step is not None:
                raise RuntimeError("synthetic return-setting failure")
            return original_set(native, name, value)
        def rollback(native):
            if native is driver._native and dbapi._return_scope() is not None:
                raise RuntimeError("synthetic return-rollback failure")
            return original_rollback(native)
        if failure == "pool-rollback":
            monkeypatch.setattr(DBAPI, "rollback", rollback)
        else:
            monkeypatch.setattr(DBAPI, "__setattr__", set_attribute)
        if failure == "physical-close":
            def close(native): raise RuntimeError("synthetic native-close failure")
            monkeypatch.setattr(DBAPI, "close", close)
        with pytest.raises((RuntimeError, PgSafetyError)):
            connection.close()
        assert connection.closed and record.dbapi_connection is None
        assert case.engine.pool.checkedout() == 0 and policy.state(case.engine).failed
        with pytest.raises(PgSafetyError): safety.require_verified(connection)
        before = case.lab.created
        with pytest.raises(PgSafetyError): case.engine.connect()
        assert case.lab.created == before
        assert dbapi._returning.get() is None and not dbapi._returns


def test_return_pool_event_order_and_lease_revocation(return_lab, monkeypatch):
    from sqlalchemy import event
    from tests.postgres import dbapi
    from tests.postgres._synthetic import DBAPI
    original = DBAPI.__setattr__
    order = []
    with return_lab() as case:
        connection = case.engine.connect()
        driver = connection.connection.driver_connection
        connection.execution_options(isolation_level="READ COMMITTED")
        def reset(proxy, record, state):
            if proxy is driver:
                with pytest.raises(PgSafetyError): safety.require_verified(connection)
                order.append("pool-reset")
        def set_attribute(native, name, value):
            if native is driver._native and dbapi._return_scope() is not None:
                order.append(name)
            return original(native, name, value)
        def checkin(proxy, record):
            if proxy is driver: order.append("checkin")
        event.listen(case.engine.pool, "reset", reset)
        event.listen(case.engine.pool, "checkin", checkin)
        monkeypatch.setattr(DBAPI, "__setattr__", set_attribute)
        connection.close()
        assert order == ["pool-reset", "autocommit", "isolation_level", "checkin"]


def test_return_concurrent_reborrow_does_not_revoke_new_lease(return_lab):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from tests.postgres import dbapi
    with return_lab() as case:
        connection = case.engine.connect()
        old_driver = connection.connection.driver_connection
        connection.execution_options(isolation_level="READ COMMITTED")
        released, borrowed, finish = Event(), Event(), Event()
        release = case.engine.pool._return_conn
        holder = []
        def borrow():
            assert released.wait(3)
            with case.engine.connect() as fresh:
                assert fresh.connection.driver_connection is not old_driver
                assert fresh.connection.driver_connection._native is old_driver._native
                safety.require_verified(fresh)
                borrowed.set()
                assert finish.wait(3)
                safety.require_verified(fresh)
                assert fresh.exec_driver_sql("SELECT 1").scalar() == 1
        def publish(record):
            result = release(record)
            if not released.is_set():
                assert dbapi._return_scope().release_started
                released.set()
                assert borrowed.wait(3)
            return result
        case.engine.pool._return_conn = publish
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(borrow)
            try:
                connection.close()
            finally:
                released.set(); finish.set()
            task.result(timeout=5)
        assert case.lab.created == 1 and case.engine.pool.checkedout() == 0


def test_return_two_threads_have_independent_permits(return_lab):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import event
    from tests.postgres import dbapi
    with return_lab() as case:
        connections = [case.engine.connect(), case.engine.connect()]
        for c in connections: c.execution_options(isolation_level="READ COMMITTED")
        gate = Barrier(2)
        def reset(proxy, record, state):
            scope = dbapi._return_scope()
            assert scope.driver is proxy and scope.record is record
            gate.wait(timeout=4)
        event.listen(case.engine.pool, "reset", reset)
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(c.close) for c in connections]
            for task in tasks: task.result(timeout=6)
        assert not dbapi._returns and case.engine.pool.checkedout() == 0
        event.remove(case.engine.pool, "reset", reset)
        with case.engine.connect() as fresh: safety.require_verified(fresh)


@pytest.mark.parametrize("fail_reset", [False, True])
def test_return_production_workspace_transaction_manager(return_lab, monkeypatch, fail_reset):
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker
    from app.db import session as db
    from app.db.workspace_session import workspace_write_session, WorkspaceCommitUnknownError
    from tests.postgres import dbapi, policy
    from tests.postgres._synthetic import DBAPI
    original = DBAPI.__setattr__
    with return_lab() as case:
        monkeypatch.setattr(db, "get_session_factory", lambda: sessionmaker(bind=case.engine))
        def set_attribute(native, name, value):
            scope = dbapi._return_scope()
            if fail_reset and scope is not None and scope.reset_step is not None:
                raise RuntimeError("synthetic workspace return failure")
            return original(native, name, value)
        monkeypatch.setattr(DBAPI, "__setattr__", set_attribute)
        def transaction():
            with workspace_write_session() as session:
                session.execute(text("UPDATE workspaces SET name=:name WHERE id=:id"),
                                {"name":"synthetic", "id":"00000000-0000-4000-8000-000000000001"})
        if fail_reset:
            with pytest.raises(WorkspaceCommitUnknownError): transaction()
            assert policy.state(case.engine).failed
        else:
            transaction()
            assert not policy.state(case.engine).failed
        assert case.lab.commits == 1 and case.engine.pool.checkedout() == 0


def test_return_dispose_exception_keeps_engine_closed(return_lab, monkeypatch):
    from tests.postgres import policy
    with return_lab() as case:
        with case.engine.connect() as c:
            c.execution_options(isolation_level="READ COMMITTED")
        original = case.engine.pool.dispose
        def fail(): raise RuntimeError("synthetic pool-dispose failure")
        monkeypatch.setattr(case.engine.pool, "dispose", fail)
        with pytest.raises(RuntimeError): case.engine.dispose()
        assert policy.state(case.engine).closed
        before = case.lab.created
        with pytest.raises(PgSafetyError): case.engine.connect()
        assert case.lab.created == before
        monkeypatch.setattr(case.engine.pool, "dispose", original)


@pytest.mark.parametrize("state", ["revoked", "fused"])
def test_return_unleased_or_fused_checkout_cannot_get_reset_permission(return_lab, state):
    from tests.postgres import policy, dbapi
    with return_lab() as case:
        c = case.engine.connect()
        c.execution_options(isolation_level="READ COMMITTED")
        record = c.connection.driver_connection._record()
        if state == "revoked": safety.revoke(c)
        else: policy.trip(case.engine)
        with pytest.raises(PgSafetyError): c.close()
        assert record.dbapi_connection is None and case.engine.pool.checkedout() == 0
        assert policy.state(case.engine).failed and dbapi._returning.get() is None


@pytest.mark.parametrize("failure", ["finalizer", "checkin"])
def test_return_callback_exception_discards_unpublished_record(return_lab, failure):
    from sqlalchemy import event
    from tests.postgres import policy
    with return_lab() as case:
        c = case.engine.connect()
        driver = c.connection.driver_connection
        record = driver._record()
        def fail(*args): raise RuntimeError("synthetic return callback failure")
        if failure == "finalizer": record.finalize_callback.append(fail)
        else:
            def checkin(proxy, record):
                if proxy is driver: fail()
            event.listen(case.engine.pool, "checkin", checkin)
        with pytest.raises(RuntimeError): c.close()
        assert record.dbapi_connection is None and case.engine.pool.checkedout() == 0
        assert policy.state(case.engine).failed


def test_return_multiple_real_isolation_callbacks_are_independent(return_lab):
    with return_lab() as case:
        c = case.engine.connect()
        c.execution_options(isolation_level="READ COMMITTED")
        c.execution_options(isolation_level="READ COMMITTED")
        c.close()
        assert case.engine.pool.checkedout() == 0


def test_return_reentrant_and_foreign_thread_close_are_rejected(return_lab):
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import event
    with return_lab() as case:
        c = case.engine.connect()
        def reset(proxy, record, state):
            with pytest.raises(PgSafetyError): c.close()
            with ThreadPoolExecutor(max_workers=1) as pool:
                task = pool.submit(c.close)
                with pytest.raises(PgSafetyError): task.result(timeout=3)
        event.listen(case.engine.pool, "reset", reset)
        c.close()
        assert case.engine.pool.checkedout() == 0



def test_return_verification_context_cannot_execute_sql(return_lab):
    from sqlalchemy import event, select, literal
    with return_lab() as case:
        c=case.engine.connect()
        driver=c.connection.driver_connection
        def reset(proxy,record,state):
            before=len(case.lab.sql)
            with pytest.raises(PgSafetyError): c.scalar(select(literal(1)))
            assert len(case.lab.sql)==before
        event.listen(case.engine.pool,"reset",reset)
        token=safety._verifying.set(id(c))
        try:c.close()
        finally:safety._verifying.reset(token)
        assert case.engine.pool.checkedout()==0
