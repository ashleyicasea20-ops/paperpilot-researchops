"""Registration cleanup faults use only synthetic data and memory SQLite."""

from unittest.mock import Mock

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import User


@pytest.fixture
def cleanup_session(workspace_database):
    session = workspace_database()
    try:
        yield session
    finally:
        # Release test resources even if an assertion fails under fault injection.
        Session.close(session)


@pytest.mark.parametrize("status", [409, 422, 503])
@pytest.mark.parametrize("fault", ["rollback", "close", "both"])
def test_cleanup_preserves_registration_failure(
    auth_client, workspace_database, cleanup_session, monkeypatch, caplog, status, fault,
):
    marker = "synthetic-registration-cleanup-diagnostic"
    email = "cleanup@example.com"
    with workspace_database.begin() as seed:
        seed.add(User(email=email, password_hash="synthetic-stored-placeholder"))

    session = cleanup_session
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: lambda: session)
    monkeypatch.setattr("app.services.registration.hash_password", lambda _: "synthetic-new-placeholder")
    if status == 503:
        monkeypatch.setattr(session, "flush", Mock(side_effect=OperationalError(None, None, RuntimeError(marker))))
    if fault in ("rollback", "both"):
        monkeypatch.setattr(session, "rollback", Mock(side_effect=RuntimeError(marker)))
    if fault in ("close", "both"):
        monkeypatch.setattr(session, "close", Mock(side_effect=RuntimeError(marker)))
    invalidate = Mock(wraps=session.invalidate)
    monkeypatch.setattr(session, "invalidate", invalidate)

    response = auth_client.post("/api/v1/auth/register", json={
        "email": email, "password": [] if status == 422 else "synthetic-cleanup-passphrase",
    })

    assert response.status_code == status
    details = {409: "Email is already registered", 422: "Invalid registration input", 503: "Database is unavailable"}
    assert response.json() == {"detail": details[status]}
    assert marker not in response.text + caplog.text
    if fault in ("close", "both"):
        invalidate.assert_called_once_with()
    assert workspace_database.kw["bind"].pool.checkedout() == 0
    with workspace_database() as reader:
        assert reader.scalar(select(func.count()).select_from(User)) == 1


def test_session_close_failure_without_primary_error_is_invalidated_and_raised(workspace_database, cleanup_session, monkeypatch):
    from app.db.session import get_db_session

    session = cleanup_session
    session.connection()
    marker = "synthetic-close-only-diagnostic"
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: lambda: session)
    monkeypatch.setattr(session, "close", Mock(side_effect=RuntimeError(marker)))
    invalidate = Mock(wraps=session.invalidate)
    monkeypatch.setattr(session, "invalidate", invalidate)
    dependency = get_db_session()
    assert next(dependency) is session
    with pytest.raises(RuntimeError, match=marker):
        next(dependency)
    invalidate.assert_called_once_with()
    assert workspace_database.kw["bind"].pool.checkedout() == 0


def test_rollback_failure_does_not_replace_primary_exception(cleanup_session, monkeypatch):
    from app.db.session import get_db_session
    from app.services.registration import EmailAlreadyRegistered

    session = cleanup_session
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: lambda: session)
    monkeypatch.setattr(session, "rollback", Mock(side_effect=RuntimeError("synthetic-rollback-diagnostic")))
    dependency = get_db_session()
    assert next(dependency) is session
    primary = EmailAlreadyRegistered()
    with pytest.raises(EmailAlreadyRegistered) as caught:
        dependency.throw(primary)
    assert caught.value is primary


def test_deeply_nested_registration_body_is_invalid_input(auth_client, monkeypatch, caplog):
    marker = "synthetic-nested-body-marker"
    hasher = Mock(side_effect=AssertionError("Invalid JSON must not reach hashing"))
    monkeypatch.setattr("app.services.registration.hash_password", hasher)
    response = auth_client.post("/api/v1/auth/register", content=(
        '{"password":' + '[' * 2000 + '"' + marker + '"' + ']' * 2000 + '}'
    ), headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid registration input"}
    assert marker not in response.text + caplog.text
    hasher.assert_not_called()


@pytest.fixture(autouse=True)
def legacy_open_registration_policy(monkeypatch):
    from app.admission.config import policy
    monkeypatch.setenv('PAPERPILOT_RUNTIME','development')
    monkeypatch.setenv('PAPERPILOT_ADMISSION_ENABLED','false')
    monkeypatch.setenv('PAPERPILOT_ADMISSION_REGISTRATION','open')
    policy.cache_clear()
    yield
    policy.cache_clear()
