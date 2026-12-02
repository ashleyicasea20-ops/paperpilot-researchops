"""Recover durable upload candidates and deletion outbox entries.

Lock order: filesystem object lease -> cleanup row -> reference read. The row
lock/upsert resolves an in-flight commit before a READ COMMITTED reference test.
No object is deleted merely because a request returned an error or timed out.
"""
import logging
from sqlalchemy import select
from app.db.session import auth_read_session
from app.db.workspace_session import workspace_write_session, WorkspaceCommitUnknownError
from app.models import Document, FileCleanupTask
from app.services.file_cleanup import enqueue_cleanup
from app.uploads.storage import open_storage, valid_key, LeaseBusy

logger = logging.getLogger(__name__)


def _record_error(key, code):
    try:
        with workspace_write_session() as session:
            enqueue_cleanup(session, [key])
            task = session.scalar(select(FileCleanupTask).where(FileCleanupTask.storage_key == key).with_for_update())
            task.attempts += 1
            task.last_error = code
    except Exception:
        logger.warning("Cleanup diagnostic deferred")


def reconcile_key(settings, key):
    if not valid_key(key):
        _record_error(key, "invalid_key")
        return "invalid_key"
    try:
        with open_storage(settings) as storage:
            with storage.lease(key):
                with workspace_write_session() as session:
                    # Also repairs orphan lease/part/pdf entries left before an
                    # intent acknowledgement or after a cleanup commit loss.
                    enqueue_cleanup(session, [key])
                    task = session.scalar(select(FileCleanupTask).where(FileCleanupTask.storage_key == key).with_for_update())
                    referenced = session.scalar(select(Document.id).where(Document.storage_key == key)) is not None
                    if referenced:
                        if storage.exists(key):
                            session.delete(task)
                            result = "referenced"
                        else:
                            task.attempts += 1
                            task.last_error = "referenced_missing"
                            result = "referenced_missing"
                    else:
                        storage.remove_objects(key)
                        session.delete(task)
                        result = "deleted"
            if result == "deleted":
                storage.forget_lease(key)
            return result
    except LeaseBusy:
        return "busy"
    except WorkspaceCommitUnknownError:
        logger.warning("Cleanup commit outcome unknown")
        return "deferred"
    except Exception:
        logger.warning("Object cleanup deferred")
        _record_error(key, "storage_error")
        return "deferred"


def run_maintenance(settings, *, limit=100, after_key=None):
    if not 1 <= limit <= 1000 or (after_key is not None and (not isinstance(after_key, str) or len(after_key) > 512)):
        raise ValueError("Invalid maintenance arguments")
    with auth_read_session() as session:
        key_order = FileCleanupTask.storage_key.collate("C" if session.get_bind().dialect.name == "postgresql" else "BINARY")
        statement = select(FileCleanupTask.storage_key).order_by(key_order)
        if after_key is not None:
            statement = statement.where(key_order > after_key)
        candidates = set(session.scalars(statement.limit(limit + 1)))
    with open_storage(settings) as storage:
        candidates.update(key for key in storage.keys() if after_key is None or key > after_key)
    ordered = sorted(candidates)
    selected = ordered[:limit]
    counts = {}
    for key in selected:
        result = reconcile_key(settings, key)
        counts[result] = counts.get(result, 0) + 1
    return {"counts": counts, "processed": len(selected), "next_cursor": selected[-1] if len(ordered) > limit else None}
