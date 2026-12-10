"""One explicit Compose job, using the non-superuser schema owner."""
import os
from pathlib import Path
from alembic import command
from alembic.config import Config

def main():
    if os.environ.get('DB_USER')!='paperpilot_owner' or os.environ.get('DB_HOST')!='postgres':raise RuntimeError()
    os.environ['DB_PASSWORD']=Path(os.environ['DB_PASSWORD_FILE']).read_text().rstrip('\r\n')
    from app.db.session import get_engine
    from sqlalchemy import text
    engine=get_engine()
    with engine.begin() as c:
        role=c.execute(text('select rolsuper,rolcreatedb,rolcreaterole,rolbypassrls from pg_roles where rolname=current_user')).one()
        if any(role):raise RuntimeError()
        config=Config('alembic.ini');config.attributes['connection']=c
        command.upgrade(config,'head')
        c.execute(text('REVOKE ALL ON alembic_version FROM paperpilot_app'))
        c.execute(text('GRANT SELECT ON alembic_version TO paperpilot_app'))
        if c.execute(text('select version_num from alembic_version')).scalar_one()!='20261210_0007':raise RuntimeError()
        if c.execute(text("select format_type(atttypid,atttypmod) from pg_attribute where attrelid='document_chunk_embeddings'::regclass and attname='embedding'")).scalar_one()!='vector(1024)':raise RuntimeError()
    engine.dispose()

if __name__=='__main__':
    try:main()
    except Exception:raise SystemExit('Migration failed closed; details suppressed') from None
