"""Acceptance image only. Explicit Fake Providers, real API and database.

This file is absent from the production image. No intercepted HTTP responses.
Network is restricted to the Compose PostgreSQL address before serving API.
"""
import json
import os
import socket
import sys
if os.environ.get('PAPERPILOT_RUNTIME')!='acceptance':raise SystemExit('Acceptance image requires explicit isolated mode')
from app.core.recovery import require_business
require_business()
if any(os.environ.get(k) for k in ('DASHSCOPE_API_KEY','DEEPSEEK_API_KEY')):raise SystemExit('Real provider keys forbidden')
from deploy.entrypoint import load_secrets,serve
load_secrets()
if any(os.environ.get(k) for k in ('DASHSCOPE_API_KEY','DEEPSEEK_API_KEY')):raise SystemExit('Real provider secret files forbidden')
os.environ.update(PAPERPILOT_EMBEDDING_ENABLED='true',PAPERPILOT_CHAT_ENABLED='true',DASHSCOPE_API_KEY='synthetic-offline-only',DEEPSEEK_API_KEY='synthetic-offline-only',PAPERPILOT_EMBEDDING_PROVIDER_WORKSPACE_ID='stage07offline',PAPERPILOT_EMBEDDING_MAX_RETRIES='0',PAPERPILOT_CHAT_MAX_OUTPUT_TOKENS='512')
db_host=os.environ.get('DB_HOST');assert db_host=='postgres'
allowed={entry[4][0] for entry in socket.getaddrinfo(db_host,5432)}|{'127.0.0.1','::1',db_host}
def audit(event,args):
    if event=='socket.connect' and isinstance(args[1],tuple) and args[1][0] not in allowed:raise PermissionError('Offline acceptance external networking forbidden')
sys.addaudithook(audit)
from app.services import document_embeddings,qa
from threading import Lock
counts={'embedding':0,'chat':0};counts_lock=Lock()
class OfflineEmbedding:
    def __init__(self,cfg):self.identity=cfg.identity
    async def embed_batch(self,texts):
        with counts_lock:counts['embedding']+=1
        return [[1.0]+[0.0]*1023 for _ in texts]
class OfflineChat:
    async def complete(self,messages):
        with counts_lock:counts['chat']+=1
        context=json.loads(messages[1]['content'])['evidence']
        if not context:return json.dumps(dict(status='insufficient_evidence',answer='No offline evidence.',citation_ids=[]))
        return json.dumps(dict(status='answered',answer='Offline Fake Provider: '+context[0]['text']+' [S1]',citation_ids=['S1']))
document_embeddings.get_provider=OfflineEmbedding
qa.get_provider=lambda cfg:OfflineChat()
from app.main import app
from app.api.dependencies import CurrentIdentity
@app.get('/api/v1/acceptance/provider-counts')
def provider_counts(identity:CurrentIdentity):
    with counts_lock:return dict(counts)
print('ISOLATED OFFLINE ACCEPTANCE: Fake Providers; real supplier POST count=0',flush=True)
from app.db.session import check_database_connection
try:check_database_connection()
except Exception as e:
    cause=e
    while cause is not None:
        print('Offline DB diagnostic:',type(cause).__name__,str(cause) if isinstance(cause,PermissionError) else getattr(cause,'sqlstate',None),flush=True);cause=cause.__cause__
    raise SystemExit('Offline database probe failed')
serve([h.strip() for h in os.environ['ALLOWED_HOSTS'].split(',')])
