"""Explicit identity travels with the provider into its owned worker thread."""
from contextvars import ContextVar
import json
import os
from app.admission.config import policy,AdmissionError
from app.admission import service
from app.core.recovery import require_models

_permit=ContextVar('provider_permit',default=None)
def require_attempt(kind):
    require_models()
    if not policy().enabled:return
    permit=_permit.get()
    if permit is None or permit['kind']!=kind or permit['used']:raise AdmissionError('provider_admission_required',503)
    permit['used']=True

def record_usage(value):
    permit=_permit.get()
    if permit is None or not isinstance(value,dict):return
    fields=('prompt_tokens','completion_tokens','total_tokens')
    usage={key:value[key] for key in fields if key in value}
    if not usage or any(type(n) is not int or not 0<=n<=10000000 for n in usage.values()):return
    if 'total_tokens' in usage and usage['total_tokens']!=usage.get('prompt_tokens',0)+usage.get('completion_tokens',0):return
    permit['usage']=json.dumps(usage,sort_keys=True,separators=(',',':'))

class GuardedEmbedding:
    def __init__(self,subject,workspace,operation,provider,cfg,reservation=None):
        self.subject,self.workspace,self.operation,self.provider,self.cfg=subject,workspace,operation,provider,cfg
        self.identity=provider.identity;self.reservation=reservation
    async def embed_batch(self,texts):
        return await charged(self.subject,self.workspace,self.operation,'embedding','fake:dashscope' if os.getenv('PAPERPILOT_RUNTIME')=='acceptance' else 'dashscope',self.cfg.model,sum(len(t.encode('utf-8')) for t in texts),len(texts),0,lambda:self.provider.embed_batch(texts),reservation=self.reservation)
class GuardedChat:
    def __init__(self,subject,workspace,provider,cfg,reservation=None):self.subject,self.workspace,self.provider,self.cfg=subject,workspace,provider,cfg;self.reservation=reservation
    async def complete(self,messages):
        import json
        size=len(json.dumps(messages,ensure_ascii=False).encode('utf-8'))
        return await charged(self.subject,self.workspace,'rag_chat','chat','fake:deepseek' if os.getenv('PAPERPILOT_RUNTIME')=='acceptance' else 'deepseek',self.cfg.model,size,1,self.cfg.max_output_tokens,lambda:self.provider.complete(messages),reservation=self.reservation)
async def charged(subject,workspace,operation,kind,provider,model,size,items,output,send,reservation=None):
    identifier=reservation if reservation is not None else service.reserve(subject,workspace,operation,kind,provider,model,size,items,output)
    token=None;sent=False
    try:
        service.mark_sent(identifier,subject,kind,size,items,output);sent=True
        token=_permit.set(dict(kind=kind,used=False))
        result=await send()
        service.settle(identifier,success=True,usage=_permit.get().get('usage'))
        return result
    except BaseException as error:
        try:
            if not sent:service.release_unsent(identifier)
            else:
                uncertain=getattr(error,'status',None) not in (422,429,502)
                failure='cancelled' if type(error).__name__=='CancelledError' else 'provider_or_settlement'
                service.settle(identifier,failure=failure,uncertain=uncertain)
        except Exception:pass # Durable possibly_sent reservation remains charged.
        raise
    finally:
        if token is not None:_permit.reset(token)
