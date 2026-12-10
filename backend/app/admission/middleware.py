"""Shared durable rate windows, trusted-proxy source keys, redacted errors."""
import hashlib,hmac,ipaddress,re
from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from app.admission.config import policy,AdmissionError
from app.core.config import AuthenticationConfigurationError
from app.admission.service import rate_limit
from app.core.recovery import require_business,RecoveryBlocked

def source_ip(scope,headers,p):
    peer=ipaddress.ip_address(scope.get('client',('127.0.0.1',0))[0])
    if isinstance(peer,ipaddress.IPv6Address) and peer.ipv4_mapped:peer=peer.ipv4_mapped
    trusted=any(peer in ipaddress.ip_network(n.strip()) for n in p.trusted_proxies.split(',') if n.strip())
    if trusted:
        values=[v for k,v in scope['headers'] if k.lower()==b'x-paperpilot-client-ip']
        if len(values)!=1:raise AdmissionError('proxy_identity_unavailable',503)
        try:peer=ipaddress.ip_address(values[0].decode('ascii'))
        except ValueError:raise AdmissionError('proxy_identity_unavailable',503) from None
    if isinstance(peer,ipaddress.IPv6Address) and peer.ipv4_mapped:peer=peer.ipv4_mapped
    return str(peer)

def classify(method,path):
    if method!='POST':return None
    if path.endswith('/auth/register'):return 'register'
    if path.endswith('/auth/login'):return 'login'
    if re.fullmatch(r'/api/v1/workspaces/[^/]+/documents',path):return 'upload'
    for suffix,kind in (('/parse','parse'),('/chunks','parse'),('/embeddings','embedding'),('/search','search'),('/qa','qa')):
        if path.startswith('/api/v1/workspaces/') and path.endswith(suffix):return kind
    return None

class AdmissionMiddleware:
    def __init__(self,app):self.app=app
    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        try:
            if scope['path']!='/api/v1/health':require_business()
            p=policy();kind=classify(scope['method'],scope['path'])
            if p.enabled and kind:
                from app.core.config import get_auth_settings
                from app.core.token import read_access_token
                headers={k.lower():v for k,v in scope['headers']}
                identity='ip:'+source_ip(scope,headers,p)
                if kind not in ('login','register'):
                    try:
                        value=headers.get(b'authorization',b'').decode()
                        if ' ' in value and value.split(' ',1)[0].lower()=='bearer':identity='user:'+str(read_access_token(value.split(' ',1)[1],get_auth_settings()))
                    except Exception:pass # Authorization remains the route's responsibility.
                secret=get_auth_settings().jwt_secret_key.get_secret_value().encode()
                key=hmac.new(secret,(kind+':'+identity).encode(),hashlib.sha256).hexdigest()
                await run_in_threadpool(rate_limit,key,getattr(p,'rate_'+kind))
            return await self.app(scope,receive,send)
        except RecoveryBlocked:
            response=JSONResponse({'detail':'recovery_blocked'},status_code=503,headers={'Cache-Control':'no-store'})
            return await response(scope,receive,send)
        except AuthenticationConfigurationError:
            response=JSONResponse({"detail":"admission_unavailable"},status_code=503,headers={"Cache-Control":"no-store"})
            return await response(scope,receive,send)
        except AdmissionError as error:
            response=JSONResponse({'detail':error.code},status_code=error.status,headers={'Cache-Control':'no-store','Retry-After':str(error.retry)} if error.status==429 else {'Cache-Control':'no-store'})
            return await response(scope,receive,send)
