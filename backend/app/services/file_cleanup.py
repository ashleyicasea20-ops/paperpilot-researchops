"""Transactional outbox helpers; no storage settings or filesystem effects."""
from app.models import FileCleanupTask

def enqueue_cleanup(session, keys):
    keys = sorted(set(keys))
    if not keys:
        return
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError("Unsupported cleanup database")
    # Bound parameter counts on both SQLite and PostgreSQL.
    for offset in range(0, len(keys), 200):
        session.execute(insert(FileCleanupTask).values([{"storage_key": key} for key in keys[offset:offset + 200]]).on_conflict_do_nothing(index_elements=["storage_key"]))
