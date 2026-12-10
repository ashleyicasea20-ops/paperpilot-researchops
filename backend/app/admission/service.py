"""Persistent admission controls, invitation redemption, and conservative accounting."""
from contextlib import contextmanager
from datetime import datetime,timezone,timedelta
from uuid import uuid4
import hashlib,secrets
from sqlalchemy import select,update,delete,func
from app.db.session import get_session_factory
from app.admission.config import policy,AdmissionError
from app.admission.models import Invite,AccountGrant,Counter,Control,ModelCall,RateWindow
from app.core.recovery import require_models,registration_mode

def now():return datetime.now(timezone.utc)
def aware(d):return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d
@contextmanager
def transaction():
    try:
        with get_session_factory()() as s:
            with s.begin():yield s
    except AdmissionError:raise
    except Exception:raise AdmissionError('admission_unavailable',503) from None

def insert_once(s,model,values,keys):
    dialect=s.get_bind().dialect.name
    if dialect=='postgresql':from sqlalchemy.dialects.postgresql import insert
    elif dialect=='sqlite':from sqlalchemy.dialects.sqlite import insert
    else:raise AdmissionError('admission_unavailable',503)
    s.execute(insert(model).values(**values).on_conflict_do_nothing(index_elements=keys))

def eligible(s,subject):
    from app.models import User
    row=s.scalar(select(User).where(User.id==subject).with_for_update(read=True))
    if row is None or not row.is_active:raise AdmissionError('account_unavailable',403)
    grant=s.get(AccountGrant,subject)
    if grant and (grant.revoked or aware(grant.expires_at)<=now()):raise AdmissionError('demo_expired',403)
    return grant

def create_invite(s,*,hours=24,uses=1,purpose='member',demo_days=7,embedding=5,chat=2):
    if not 1<=hours<=720 or not 1<=uses<=1000 or purpose not in ('demo','member') or not 1<=demo_days<=30 or not 1<=embedding<=10000 or not 1<=chat<=1000:raise ValueError('Invalid invitation policy')
    code=secrets.token_urlsafe(32);row=Invite(id=uuid4(),digest=hashlib.sha256(code.encode()).hexdigest(),created_at=now(),expires_at=now()+timedelta(hours=hours),max_uses=uses,uses=0,revoked=False,purpose=purpose,demo_days=demo_days,embedding_limit=embedding,chat_limit=chat);s.add(row);s.flush();return row.id,code

def redeem(s,code):
    p=policy()
    mode=registration_mode(p.registration)
    if mode=='closed':raise AdmissionError('registration_closed',403)
    if mode=='open':return None
    value=code.get_secret_value() if code else ''
    digest=hashlib.sha256(value.encode()).hexdigest()
    row=s.scalar(select(Invite).where(Invite.digest==digest).with_for_update())
    if not row or row.revoked or aware(row.expires_at)<=now() or row.uses>=row.max_uses:raise AdmissionError('invitation_invalid',403)
    row.uses+=1;s.flush();return row

def account_for_invite(s,user_id,invite):
    if invite and invite.purpose=='demo':s.add(AccountGrant(user_id=user_id,expires_at=now()+timedelta(days=invite.demo_days),revoked=False,embedding_limit=invite.embedding_limit,chat_limit=invite.chat_limit))

def control(s,kind):
    row=s.scalar(select(Control).where(Control.scope==kind).with_for_update())
    if row is None:raise AdmissionError('admission_unavailable',503)
    return row

def enabled(s,kind):
    if not control(s,'all').enabled or not control(s,kind).enabled:raise AdmissionError('models_disabled',503)
    import os
    if os.getenv('PAPERPILOT_RUNTIME')!='acceptance' and not policy().real_models:raise AdmissionError('models_disabled',503)

def locked_counters(s,subject,day):
    rows=[]
    for scope,window in [('global','lifetime'),('global',day),(str(subject),day)]:
        insert_once(s,Counter,dict(scope=scope,window=window,embedding=0,chat=0,input_bytes=0,output_tokens=0),['scope','window'])
        rows.append(s.scalar(select(Counter).where(Counter.scope==scope,Counter.window==window).with_for_update()))
    return rows

def reserve(subject,workspace,operation,kind,provider,model,input_bytes,items=1,output_tokens=0,exclude_active_id=None):
    require_models()
    p=policy()
    if not p.enabled:return None
    if kind not in ('embedding','chat') or not 0<=input_bytes<=p.request_input_bytes or not 0<=output_tokens<=p.max_output_tokens or not 1<=items<=512:raise AdmissionError('model_input_limit',413)
    day=now().date().isoformat()
    with transaction() as s:
        grant=eligible(s,subject);enabled(s,kind)
        active_query=select(func.count()).select_from(ModelCall).where(ModelCall.status.in_(['reserved','possibly_sent']))
        if exclude_active_id is not None:
            sibling=s.get(ModelCall,exclude_active_id)
            if sibling is None or sibling.user_id!=subject or sibling.workspace_id!=workspace or sibling.status!='reserved':raise AdmissionError('admission_unavailable',503)
            active_query=active_query.where(ModelCall.id!=exclude_active_id)
        active=s.scalar(active_query)
        if active>=p.concurrent_calls:raise AdmissionError('model_busy',429)
        life,global_day,user=locked_counters(s,subject,day)
        limit=min(getattr(p,'user_'+kind),getattr(grant,kind+'_limit')) if grant else getattr(p,'user_'+kind)
        if getattr(user,kind)>=limit:raise AdmissionError('user_quota_exhausted',429)
        if getattr(global_day,kind)>=getattr(p,'global_'+kind) or life.embedding+life.chat>=p.lifetime_calls or global_day.input_bytes+input_bytes>p.daily_input_bytes:raise AdmissionError('global_budget_exhausted',429)
        for row in (life,global_day,user):
            setattr(row,kind,getattr(row,kind)+1);row.input_bytes+=input_bytes;row.output_tokens+=output_tokens
        call=ModelCall(id=uuid4(),user_id=subject,workspace_id=workspace,operation=operation,provider=provider,model=model,kind=kind,day=day,input_bytes=input_bytes,items=items,output_tokens=output_tokens,status='reserved',created_at=now());s.add(call);identifier=call.id
    return identifier

def mark_sent(identifier,subject=None,kind=None,input_bytes=None,items=None,output_tokens=None):
    require_models()
    if identifier is None:return
    # Serialize circuit changes against new sends; no external I/O in this tx.
    with transaction() as s:
        candidate=s.get(ModelCall,identifier)
        if candidate is None:raise AdmissionError('admission_unavailable',503)
        eligible(s,candidate.user_id)
        gate=control(s,'all');row=s.scalar(select(ModelCall).where(ModelCall.id==identifier).with_for_update())
        if row is None or row.status!='reserved':raise AdmissionError('admission_unavailable',503)
        if subject is not None and (row.user_id!=subject or row.kind!=kind or input_bytes>row.input_bytes or items>row.items or output_tokens>row.output_tokens):raise AdmissionError('model_input_limit',413)
        if not gate.enabled or not control(s,row.kind).enabled:
            # Leave the reservation conservative. No send occurs on this path.
            raise AdmissionError('models_disabled',503)
        row.status='possibly_sent'

def settle(identifier,success=False,failure=None,usage=None,uncertain=True):
    if identifier is None:return
    with transaction() as s:
        row=s.scalar(select(ModelCall).where(ModelCall.id==identifier).with_for_update())
        if row and row.status in ('reserved','possibly_sent'):
            row.status='succeeded' if success else ('reconcile' if uncertain else 'failed_may_bill');row.failure=failure;row.completed_at=now();row.usage=usage if success else None

def set_models(s,scope,enabled_value):
    if enabled_value:require_models()
    if scope not in ('all','embedding','chat'):raise ValueError('Invalid model scope')
    row=control(s,scope);row.enabled=enabled_value

def quota(subject):
    p=policy();day=now().date().isoformat()
    with transaction() as s:
        grant=eligible(s,subject);row=s.get(Counter,(str(subject),day))
        result={kind:dict(limit=min(getattr(p,'user_'+kind),getattr(grant,kind+'_limit')) if grant else getattr(p,'user_'+kind),used=getattr(row,kind) if row else 0) for kind in ('embedding','chat')}
        gate=s.get(Control,'all')
        import os
        permitted=bool(gate and gate.enabled and (os.getenv('PAPERPILOT_RUNTIME')=='acceptance' or p.real_models))
        for kind in ('embedding','chat'):
            state=s.get(Control,kind)
            from app.embeddings.config import get_embedding_settings
            from app.chat.config import get_chat_settings
            configured=(get_embedding_settings if kind=='embedding' else get_chat_settings)().enabled
            result[kind]['enabled']=bool(permitted and state and state.enabled and configured)
        result['models_enabled']=any(result[k]['enabled'] for k in ('embedding','chat'));result['resets_at']=(datetime.combine(now().date()+timedelta(days=1),datetime.min.time(),tzinfo=timezone.utc)).isoformat()
        return result

def rate_limit(key,limit,at=None):
    p=policy()
    if not p.enabled:return
    seconds=int((at or now()).timestamp());bucket=seconds//p.rate_window_seconds
    with transaction() as s:
        control(s,'rate')
        s.execute(delete(RateWindow).where(RateWindow.bucket<bucket-2))
        row=s.get(RateWindow,(key,bucket))
        if row is None:
            if s.scalar(select(func.count()).select_from(RateWindow))>=p.rate_max_rows:raise AdmissionError('rate_capacity',429)
            row=RateWindow(key=key,bucket=bucket,count=0);s.add(row)
        if row.count>=limit:raise AdmissionError('rate_limited',429,p.rate_window_seconds-seconds%p.rate_window_seconds)
        row.count+=1


def release_unsent(identifier):
    if identifier is None:return
    with transaction() as s:
        row=s.scalar(select(ModelCall).where(ModelCall.id==identifier).with_for_update())
        if row and row.status=='reserved':
            for counter in locked_counters(s,row.user_id,row.day):
                setattr(counter,row.kind,getattr(counter,row.kind)-1);counter.input_bytes-=row.input_bytes;counter.output_tokens-=row.output_tokens
            row.status='released_unsent';row.completed_at=now()


def reserve_pair(subject,workspace,query_bytes,chat_bytes,embedding_cfg,chat_cfg):
    first=reserve(subject,workspace,'rag_query','embedding',('fake:dashscope' if __import__('os').getenv('PAPERPILOT_RUNTIME')=='acceptance' else 'dashscope'),embedding_cfg.model,query_bytes)
    try:
        second=reserve(subject,workspace,'rag_chat','chat',('fake:deepseek' if __import__('os').getenv('PAPERPILOT_RUNTIME')=='acceptance' else 'deepseek'),chat_cfg.model,chat_bytes,output_tokens=chat_cfg.max_output_tokens,exclude_active_id=first)
        return first,second
    except BaseException:
        try:release_unsent(first)
        except Exception:pass
        raise
