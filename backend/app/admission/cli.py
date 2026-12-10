"""Maintainer-only CLI. Never accepts a supplier key or a fixed demo password."""
import argparse,json,sys
from datetime import timedelta
from uuid import UUID
from sqlalchemy import select,delete
from app.admission.config import policy
from app.admission.models import Invite,AccountGrant,Control,Counter,ModelCall,RateWindow
from app.admission.service import transaction,create_invite,set_models,now,locked_counters

def main():
    parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='action',required=True)
    make=sub.add_parser('invite-create');make.add_argument('--hours',type=int,default=24);make.add_argument('--uses',type=int,default=1);make.add_argument('--purpose',choices=['member','demo'],default='demo');make.add_argument('--demo-days',type=int,default=7);make.add_argument('--embedding',type=int,default=5);make.add_argument('--chat',type=int,default=2)
    sub.add_parser('invite-list');revoke=sub.add_parser('invite-revoke');revoke.add_argument('id',type=UUID)
    demo=sub.add_parser('demo-revoke');demo.add_argument('user',type=UUID)
    models=sub.add_parser('models');models.add_argument('scope',choices=['all','embedding','chat']);models.add_argument('state',choices=['enable','disable']);models.add_argument('--reconciled',action='store_true')
    budget=sub.add_parser('reconcile-lifetime');budget.add_argument('--at-least',type=int,required=True)
    sub.add_parser('calls');review=sub.add_parser('reconcile-call');review.add_argument('id',type=UUID);review.add_argument('--workers-stopped',action='store_true');sub.add_parser('prune');sub.add_parser('status');args=parser.parse_args()
    if args.action=='models' and args.state=='enable':
        from app.core.recovery import require_models
        require_models()
    from deploy.entrypoint import load_secrets
    load_secrets()
    with transaction() as s:
        if args.action=='invite-create':
            identifier,code=create_invite(s,hours=args.hours,uses=args.uses,purpose=args.purpose,demo_days=args.demo_days,embedding=args.embedding,chat=args.chat)
            # Only print after commit succeeds; the sole intentional secret output.
            result=dict(id=str(identifier),invite_code=code)
        elif args.action=='invite-list':result=[dict(id=str(r.id),purpose=r.purpose,expires_at=r.expires_at.isoformat(),uses=r.uses,max_uses=r.max_uses,revoked=r.revoked) for r in s.scalars(select(Invite).order_by(Invite.created_at.desc()).limit(100))]
        elif args.action=='invite-revoke':
            row=s.get(Invite,args.id)
            if not row:raise ValueError('Invite not found')
            row.revoked=True;result={'revoked':True}
        elif args.action=='demo-revoke':
            from app.models import User
            s.scalar(select(User).where(User.id==args.user).with_for_update())
            row=s.get(AccountGrant,args.user)
            if not row:raise ValueError('Demo account not found')
            row.revoked=True;result={'revoked':True}
        elif args.action=='models':
            if args.state=='enable' and not args.reconciled:raise ValueError('Explicit budget reconciliation acknowledgment required')
            set_models(s,args.scope,args.state=='enable');result={'scope':args.scope,'enabled':args.state=='enable'}
        elif args.action=='reconcile-lifetime':
            if args.at_least<0:raise ValueError('Invalid reconciliation floor')
            from app.admission.service import control,insert_once
            control(s,'all');insert_once(s,Counter,dict(scope='global',window='lifetime',embedding=0,chat=0,input_bytes=0,output_tokens=0),['scope','window']);row=s.scalar(select(Counter).where(Counter.scope=='global',Counter.window=='lifetime').with_for_update());row.embedding+=max(0,args.at_least-row.embedding-row.chat);result={'lifetime_calls_floor':row.embedding+row.chat}
        elif args.action=='calls':result=[dict(id=str(r.id),user_id=str(r.user_id),operation=r.operation,provider=r.provider,model=r.model,status=r.status,reserved_input_bytes=r.input_bytes,reserved_output_tokens=r.output_tokens,created_at=r.created_at.isoformat()) for r in s.scalars(select(ModelCall).order_by(ModelCall.created_at.desc()).limit(100))]
        elif args.action=='reconcile-call':
            from app.admission.service import control
            if not args.workers_stopped or control(s,'all').enabled:raise ValueError('Stop workers and disable models before reconciliation')
            row=s.scalar(select(ModelCall).where(ModelCall.id==args.id).with_for_update())
            if row is None:raise ValueError('Call not found')
            if row.status in ('reserved','possibly_sent'):
                row.status='reconcile';row.failure='operator_reconcile';row.completed_at=now()
            result={'id':str(row.id),'status':row.status,'budget_retained':True}
        elif args.action=='prune':
            s.execute(delete(RateWindow).where(RateWindow.bucket<int((now()-timedelta(days=2)).timestamp())//policy().rate_window_seconds))
            s.execute(delete(Counter).where(Counter.window!='lifetime',Counter.window<(now()-timedelta(days=90)).date().isoformat()))
            s.execute(delete(ModelCall).where(ModelCall.status.in_(['succeeded','released_unsent','failed_may_bill']),ModelCall.completed_at<now()-timedelta(days=180)))
            result={'pruned':True,'unsettled_and_lifetime_preserved':True}
        else:result={'controls':{r.scope:r.enabled for r in s.scalars(select(Control))}}
    print(json.dumps(result))
if __name__=='__main__':
    try:main()
    except Exception:raise SystemExit('Admission maintenance failed closed; no secret details emitted') from None
