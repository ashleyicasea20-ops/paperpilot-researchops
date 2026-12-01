"""Live business fixtures reuse the existing launcher, Engine, lease and app binding."""
import pytest
import os
import json
from pathlib import Path
from sqlalchemy import event
from app.main import app
from tests.postgres import engine as engines, safety
from tests.postgres_workspaces._support import Case


def pytest_configure(config):
    config.addinivalue_line("markers", "pg_case(code, group): business coverage matrix identifier")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, "business_report_" + call.when, report)
    stream = getattr(item.config, "_business_report_stream", None)
    if stream is not None:
        stream.write(json.dumps(dict(node=report.nodeid, when=report.when,
                                     outcome=report.outcome, seconds=report.duration), ensure_ascii=True)+"\n")


@pytest.fixture
def pg_case(pg_test_engine, request):
    engines.require_test_engine(pg_test_engine)
    with pg_test_engine.connect() as anchor:
        safety.require_verified(anchor)
    with engines.inject_application(app, pg_test_engine) as factory:
        auth = engines.synthetic_auth_settings()
        case = Case(pg_test_engine, factory, auth, request)
        event.listen(factory, "before_flush", case.track)
        event.listen(factory, "after_begin", case.began)
        event.listen(pg_test_engine, "before_cursor_execute", case.before)
        event.listen(pg_test_engine, "after_cursor_execute", case.after)
        def disposed(engine):
            case.result["engine_disposed"] = True
            case.result["checked_out_at_dispose"] = engine.pool.checkedout()
            case.dump()
        event.listen(pg_test_engine, "engine_disposed", disposed)
        try:
            case.result["initial_counts"] = case.counts()
            assert all(n == 0 for n in case.result["initial_counts"].values()), "Unexpected initial business data; no deletion authorized"
            yield case
        finally:
            report = getattr(request.node, "business_report_call", None)
            case.result["status"] = "PASS" if report is not None and report.passed else "FAIL"
            try:
                case.cleanup()
            except BaseException:
                case.result["cleanup"] = "BLOCKED"
                case.result["status"] = "FAIL"
                raise
            finally:
                case.dump()
                event.remove(factory, "before_flush", case.track)
                event.remove(factory, "after_begin", case.began)
                event.remove(pg_test_engine, "before_cursor_execute", case.before)
                event.remove(pg_test_engine, "after_cursor_execute", case.after)


@pytest.fixture
def tenants(pg_case):
    return pg_case.seed()


def pytest_sessionstart(session):
    # Observe the same authorized run, including worker threads. No guard or
    # driver function is replaced and no separate diagnostic test is launched.
    run = os.environ.get("PAPERPILOT_PG_RUN_ID")
    directory = os.environ.get("PAPERPILOT_PG_RUN_DIR")
    if session.config.getoption("--pg-test") and run and directory:
        if not run.replace("_", "").replace("-", "").isalnum():
            raise RuntimeError("Business run ID refused")
        from tests.postgres_workspaces._diagnostics import ExceptionObserver
        expected = Path(r"D:\PostgreSQL\paperpilot_concurrency_17_ops\records")
        root = Path(directory)
        if root.parent != expected or not root.name.startswith("4b-2-") or not root.is_dir():
            raise RuntimeError("Business diagnostics output location refused")
        observer = ExceptionObserver(root / (run + "-exceptions.jsonl"), Path(__file__).resolve().parents[2])
        observer.start()
        session.config._business_exception_observer = observer
        session.config._business_report_stream = (root / (run + "-pytest.jsonl")).open("x", encoding="utf-8", buffering=1)


def pytest_sessionfinish(session, exitstatus):
    observer = getattr(session.config, "_business_exception_observer", None)
    if observer is not None:
        observer.stop()
        session.config._business_report_stream.close()
