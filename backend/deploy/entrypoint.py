"""Container-only bootstrap. Secrets are runtime files, never build arguments."""
import os
from pathlib import Path
import sys

def load_secrets():
    for name in ('DB_PASSWORD','JWT_SECRET_KEY','DASHSCOPE_API_KEY','DEEPSEEK_API_KEY'):
        file=os.environ.get(name+'_FILE')
        if file:
            if os.environ.get(name):raise RuntimeError('Ambiguous secret source')
            value=Path(file).read_text(encoding='utf8').rstrip('\r\n')
            if len(value)>4096:raise RuntimeError('Invalid secret file')
            os.environ[name]=value

def configure():
    from app.core.recovery import require_business
    require_business()
    load_secrets()
    from app.core.config import get_settings,get_auth_settings
    from app.core.token import ISSUER,AUDIENCE
    from app.uploads.config import get_upload_settings
    from app.uploads.storage import open_storage
    from app.embeddings.config import get_embedding_settings
    from app.chat.config import get_chat_settings
    from app.admission.config import policy
    admission=policy()
    if get_chat_settings().enabled and get_chat_settings().max_output_tokens>admission.max_output_tokens:raise RuntimeError("Output policy mismatch")
    if get_embedding_settings().max_retries!=0:raise RuntimeError("Production retries forbidden")
    db=get_settings();get_auth_settings()
    if not db.db_password.get_secret_value() or db.db_user!='paperpilot_app':raise RuntimeError('Runtime must use the application role')
    if os.getenv('JWT_ISSUER',ISSUER)!=ISSUER or os.getenv('JWT_AUDIENCE',AUDIENCE)!=AUDIENCE:raise RuntimeError('JWT issuer/audience contract mismatch')
    if os.getenv('PAPERPILOT_RUNTIME')!='production':raise RuntimeError('Production entry point required')
    if any(os.getenv(k) for k in ('NEXT_PUBLIC_TEST_MODE','PAPERPILOT_TEST_MODE','PAPERPILOT_FAKE_PROVIDER')):raise RuntimeError('Test mode forbidden')
    hosts=os.environ.get('ALLOWED_HOSTS','').split(',')
    if not all(h.strip() and '*' not in h for h in hosts):raise RuntimeError('Explicit allowed hosts required')
    with open_storage(get_upload_settings()) as storage:
        storage.keys()
    for config in (get_embedding_settings(),get_chat_settings()):
        if config.enabled:config.require_enabled()
    return [h.strip() for h in hosts]

def serve(hosts):
    from app.core.recovery import require_business
    require_business()
    from app.main import app
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=hosts)
    @app.get('/api/v1/storage-ready',include_in_schema=False)
    def storage_ready():
        from fastapi import HTTPException
        from app.uploads.config import get_upload_settings
        from app.uploads.storage import open_storage
        try:
            with open_storage(get_upload_settings()) as store:
                with store.gate():pass
        except Exception:raise HTTPException(503,'Storage unavailable') from None
        return {'status':'ok','storage':'ready'}
    import uvicorn
    uvicorn.run(app,host='0.0.0.0',port=8000,access_log=False,proxy_headers=False,timeout_graceful_shutdown=30)

def main():serve(configure())

if __name__=='__main__':
    try:main()
    except Exception:
        # Configuration/driver exceptions may contain secrets. Never print them.
        print('Container startup failed closed; check secret files, role, private storage and configuration.',file=sys.stderr)
        raise SystemExit(1) from None
