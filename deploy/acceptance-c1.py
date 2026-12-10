"""Scoped C1 Linux acceptance. No real supplier credentials or historical DB."""
from pathlib import Path
import argparse,datetime,json,os,secrets,shutil,subprocess,sys,urllib.request,urllib.error
R=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(R/'backend'))
from app.core.recovery import deployment_id
parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--evidence-dir',required=True);parser.add_argument('--port',type=int,default=8098);args=parser.parse_args()
if not 1024<=args.port<=65535:parser.error('Explicit unprivileged loopback port required')
L=Path(args.evidence_dir).resolve();L.mkdir(parents=True,exist_ok=False)
web='http://127.0.0.1:'+str(args.port)
project='paperpilot-c1-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S');target=project+'-restore';runtime=R/'.runtime'/project;runtime.mkdir(parents=True,mode=0o700)
env=dict(os.environ,COMPOSE_PARALLEL_LIMIT='1',STAGE07_ACCEPTANCE_PASSWORD='Synthetic-C1-'+secrets.token_hex(16));configs={};result=dict(status='FAILED',project=project,target=target,real_calls={'dashscope':0,'deepseek':0})
def save(n,v):(L/n).write_text(json.dumps(v,indent=2),encoding='utf-8')
def run(cmd,name,ok=True,**kw):
 with (L/(name+'.log')).open('wb') as log:p=subprocess.run(cmd,cwd=R,env=kw.pop('env',env),stdout=log,stderr=subprocess.STDOUT,**kw)
 if ok and p.returncode:raise RuntimeError('Phase failed: '+name)
 return p.returncode
def compose(p):return ['docker','compose','-p',p,'--env-file',str(configs[p]),'-f','compose.yaml','-f','compose.acceptance.yaml']
def manage(p,action,name,extra=(),ok=True):return run([sys.executable,'deploy/manage.py',action,'--mode','acceptance','--project',p,'--env-file',str(configs[p]),*extra],name,ok)
def output(p,args):return subprocess.check_output(compose(p)+args,cwd=R,env=env)
def sql(p,query):return output(p,['exec','-T','postgres','psql','-U','paperpilot_admin','-d','paperpilot_c1_accept','-At','-c',query]).decode().strip()
def snapshot(p):
 return json.loads(sql(p,"SELECT json_build_object('revision',(SELECT version_num FROM alembic_version),'documents',(SELECT count(*) FROM documents),'vectors',(SELECT json_agg(vector_dims(embedding)) FROM document_chunk_embeddings),'calls',(SELECT count(*) FROM model_calls),'embedding',(SELECT embedding FROM admission_counters WHERE scope='global' AND \"window\"='lifetime'),'chat',(SELECT chat FROM admission_counters WHERE scope='global' AND \"window\"='lifetime'),'controls',(SELECT json_object_agg(scope,enabled) FROM admission_controls))"))
def maintenance(p,*args):return json.loads(output(p,['exec','-T','backend','python','-m','app.admission.cli',*args]))
def record_resources(p):
 ids=output(p,['ps','-aq']).decode().split()
 rows=json.loads(subprocess.check_output(['docker','inspect',*ids])) if ids else []
 resources=json.loads((L/'resources.json').read_text()) if (L/'resources.json').exists() else {}
 resources[p]=[dict(id=c['Id'],name=c['Name'],image=c['Image'],state=c['State']['Status'],networks={n:v['NetworkID'] for n,v in c['NetworkSettings']['Networks'].items()},volumes=[m['Name'] for m in c['Mounts'] if m['Type']=='volume']) for c in rows]
 save('resources.json',resources)

def extra_config(p,i):
 directory=runtime/p;directory.mkdir(mode=0o700);run([sys.executable,'deploy/init-secrets.py',str(directory/'secrets')],p+'-secret-init')
 values=dict(line.split('=',1) for line in configs[project].read_text(encoding='utf-8').splitlines() if '=' in line)
 values.update(COMPOSE_PROJECT_NAME=p,SECRET_DIR=(directory/'secrets').as_posix(),POSTGRES_DB='paperpilot_c1_legacy',PAPERPILOT_DEPLOYMENT_ID=deployment_id(R,p),APP_SUBNET=f'10.231.{i}.0/24',CADDY_APP_IP=f'10.231.{i}.10')
 text='\n'.join(k+'='+v for k,v in values.items())+'\n'
 cfg=directory/'local.env';cfg.write_text(text,encoding='utf-8');configs[p]=cfg
 manage(p,'config',p+'-config');manage(p,'build',p+'-build')

try:
 info=json.loads(subprocess.check_output(['docker','info','--format','{{json .}}']));assert info['OSType']=='linux';save('environment.json',{k:info[k] for k in ('OSType','Architecture','ServerVersion','KernelVersion','MemTotal')})
 for i,p in enumerate((project,target)):
  directory=runtime/p;directory.mkdir(mode=0o700);run([sys.executable,'deploy/init-secrets.py',str(directory/'secrets')],p+'-secret-init')
  cfg=directory/'local.env';cfg.write_text('\n'.join(['COMPOSE_PROJECT_NAME='+p,'PAPERPILOT_DEPLOYMENT_ID='+deployment_id(R,p),'POSTGRES_DB=paperpilot_c1_accept','SECRET_DIR='+(directory/'secrets').as_posix(),'ALLOWED_HOSTS=127.0.0.1,localhost','HTTP_PORT='+str(args.port),'EMBEDDING_ENABLED=false','CHAT_ENABLED=false','CORS_ORIGINS=','REGISTRATION_MODE=invite_only','REAL_MODELS_ENABLED=false','USER_EMBEDDING_CALLS=3','USER_CHAT_CALLS=1','GLOBAL_EMBEDDING_CALLS=4','GLOBAL_CHAT_CALLS=2','LIFETIME_MODEL_CALLS=6','RATE_REGISTER=20','APP_SUBNET=10.231.'+str(71+i)+'.0/24','CADDY_APP_IP=10.231.'+str(71+i)+'.10','DOMAIN=demo.invalid','ACME_EMAIL=operator@example.invalid'])+'\n',encoding='utf-8');configs[p]=cfg
  manage(p,'config',p+'-config');manage(p,'build',p+'-build')
 run([sys.executable,'deploy/manage.py','config','--mode','production','--local-simulation','--project',project,'--env-file',str(configs[project])],'production-file-set-config')
 manage(project,'start','source-start');record_resources(project)
 run(compose(project)+['run','--rm','--no-deps','-T','-v',str(L)+':/evidence','backend','python','-m','pytest','tests/test_admission.py','tests/test_admission_ops.py','tests/test_admission_pg.py','tests/test_backup_restore.py','tests/test_container_bootstrap.py','-q','-p','no:cacheprovider','--junitxml=/evidence/tests.xml','-o','addopts='],'linux-tests',env=dict(env,PAPERPILOT_ADMISSION_PG_TEST='1'))
 # Container environment must explicitly opt in for real PostgreSQL tests.
 run(compose(project)+['run','--rm','--no-deps','-T','-e','PAPERPILOT_ADMISSION_PG_TEST=1','-v',str(L)+':/evidence','backend','python','-m','pytest','tests/test_admission_pg.py','-q','-p','no:cacheprovider','--junitxml=/evidence/pg-tests.xml'],'postgres-concurrency')
 migration="from deploy.migrate import main;main();from app.db.session import get_engine;from alembic.config import Config;from alembic import command;from sqlalchemy import text;engine=get_engine();\nwith engine.begin() as c:\n c.execute(text(\"INSERT INTO users(id,email,password_hash,is_active) VALUES ('00000000-0000-0000-0000-000000000077','legacy-synthetic@example.com','synthetic',true)\"));cfg=Config('alembic.ini');cfg.attributes['connection']=c;command.downgrade(cfg,'20261203_0006');assert c.execute(text(\"select count(*) from users where email='legacy-synthetic@example.com'\")).scalar()==1;command.upgrade(cfg,'head');assert c.execute(text('select count(*) from admission_controls where enabled')).scalar()==0;c.execute(text(\"delete from users where email='legacy-synthetic@example.com'\"));print('MIGRATION_DOWNGRADE_REUPGRADE_DATA_PRESERVED')"
 run(compose(project)+['run','--rm','-T','migrate','python','-c',migration],'migration-roundtrip')
 run([sys.executable,'deploy/verify-runtime.py',str(L),project,str(configs[project])],'production-runtime')
 # HTTP absence of invitation is rejected before any account is committed.
 try:
  urllib.request.urlopen(urllib.request.Request(web+'/api/v1/auth/register',data=json.dumps({'email':'no-invite@example.com','password':env['STAGE07_ACCEPTANCE_PASSWORD']}).encode(),headers={'Content-Type':'application/json'}));raise RuntimeError('Missing invitation accepted')
 except urllib.error.HTTPError as error:assert error.code==403
 for scope in ('embedding','chat','all'):maintenance(project,'models',scope,'enable','--reconciled')
 for key in ('C1_INVITE','C1_INVITE_B'):env[key]=maintenance(project,'invite-create','--purpose','demo','--embedding','3','--chat','1')['invite_code']
 run(['node','deploy/acceptance-c1.mjs','flow',web,str(L)],'browser-flow')
 state=snapshot(project);assert state['calls']==5 and state['embedding']==4 and state['chat']==1 and state['documents']==2;save('accounting-before-restart.json',state)
 fault_code="from deploy.entrypoint import load_secrets;load_secrets();from app.db.session import get_session_factory;from app.models import User;from sqlalchemy import select;from app.admission.service import reserve,mark_sent;import os,json;\nwith get_session_factory()() as s:user=s.scalar(select(User.id).where(User.email=='stage07-viewer@example.com'))\nidentifier=reserve(user,None,'crash_probe','chat','fake:deepseek','deepseek-flash',3,1,1);mark_sent(identifier);fake_attempts=0;fake_attempts+=1;os.write(1,json.dumps({'id':str(identifier),'fake_attempts':fake_attempts,'status':'possibly_sent'}).encode());os._exit(0)"
 pending=json.loads(output(project,['exec','-T','backend','python','-c',fault_code]));save('UNCONFIRMED-FAKE-ATTEMPT.json',pending)
 assert snapshot(project)['calls']==6
 backup=runtime/'backup';manage(project,'backup','backup',('--backup-dir',str(backup)));shutil.copy2(backup/'manifest.json',L/'BACKUP-MANIFEST.json')
 manage(project,'start','source-after-backup')
 maintenance(project,'models','all','disable')
 # Prove a live HTTP request is denied before invoking the Fake Provider.
 def http(path,data=None,token=None):
  headers={'Content-Type':'application/json'}
  if token:headers['Authorization']='Bearer '+token
  request=urllib.request.Request(web+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
  try:
   with urllib.request.urlopen(request) as response:return response.status,json.load(response)
  except urllib.error.HTTPError as error:return error.code,json.load(error)
 code,login=http('/api/v1/auth/login',{'email':'stage07-viewer@example.com','password':env['STAGE07_ACCEPTANCE_PASSWORD']});assert code==200;token=login['access_token']
 bid=sql(project,"SELECT w.id FROM workspaces w JOIN users u ON w.owner_id=u.id WHERE u.email='stage07-viewer@example.com' LIMIT 1")
 _,before=http('/api/v1/acceptance/provider-counts',token=token)
 code,denied=http('/api/v1/workspaces/'+bid+'/search',{'query':'ARIMA'},token);assert code==503 and denied['detail']=='models_disabled'
 _,after_denied=http('/api/v1/acceptance/provider-counts',token=token);assert before==after_denied
 save('LIVE-MODEL-DISABLE.json',dict(status=code,detail=denied['detail'],fake_counts_before=before,fake_counts_after=after_denied))
 del token,login
 run(compose(project)+['restart','backend'],'backend-restart');manage(project,'start','source-restarted');after=snapshot(project);assert after['calls']==6 and after['embedding']==4 and after['controls']['all'] is False;save('accounting-after-restart.json',after)
 pending_after=json.loads(sql(project,"SELECT json_build_object('status',status,'completed',completed_at,'kind',kind) FROM model_calls WHERE operation='crash_probe'"));assert pending_after['status']=='possibly_sent' and pending_after['completed'] is None;save('UNCONFIRMED-AFTER-BACKEND-RESTART.json',pending_after)
 # Invalid confirmation must not stop the source backend.
 bad=manage(project,'restore','invalid-confirm',('--backup-dir',str(runtime/'absent'),'--confirm','wrong'),ok=False);assert bad!=0
 source_id=output(project,['ps','-q','backend']).decode().strip();assert json.loads(subprocess.check_output(['docker','inspect',source_id]))[0]['State']['Running']
 bad_backup=manage(project,'restore','invalid-backup-live',('--backup-dir',str(runtime/'absent'),'--confirm',project),ok=False);assert bad_backup!=0
 assert json.loads(subprocess.check_output(['docker','inspect',source_id]))[0]['State']['Running'];save('PRESTOP-SAFETY.json',dict(invalid_confirm_did_not_stop=True,invalid_backup_did_not_stop=True))
 run(compose(project)+['stop','caddy','backend','frontend'],'source-stop');manage(target,'start','target-start');record_resources(target)
 manage(target,'restore','restore',('--backup-dir',str(backup),'--confirm',target));restored=snapshot(target);assert restored['calls']==6 and restored['embedding']==4 and restored['chat']==2 and not any(restored['controls'].values());save('accounting-restored.json',restored)
 assert sql(target,"SELECT status FROM model_calls WHERE operation='crash_probe'")=='possibly_sent'
 manage(target,'start','restored-start');run(['node','deploy/acceptance-c1.mjs','restore',web,str(L)],'browser-restore')
 # Verify pre-admission backups on two additional isolated minimal stacks.
 legacy_source=project+'-old';legacy_target=project+'-old-restore'
 for name,i in ((legacy_source,73),(legacy_target,74)):
  extra_config(name,i);manage(name,'initialize',name+'-initialize');run(compose(name)+['up','-d','--wait','postgres'],name+'-postgres-start');run(compose(name)+['run','--rm','--no-deps','-T','permissions'],name+'-permissions');run(compose(name)+['run','--rm','-T','migrate'],name+'-migration');record_resources(name)
 downgrade="import os;from pathlib import Path;os.environ['DB_PASSWORD']=Path(os.environ['DB_PASSWORD_FILE']).read_text().strip();from app.db.session import get_engine;from sqlalchemy import text;from alembic import command;from alembic.config import Config;engine=get_engine();\nwith engine.begin() as c:\n cfg=Config('alembic.ini');cfg.attributes['connection']=c;command.downgrade(cfg,'20261203_0006');c.execute(text(\"INSERT INTO users(id,email,password_hash,is_active) VALUES ('00000000-0000-0000-0000-000000000088','legacy@example.com','synthetic-only',true)\"))"
 run(compose(legacy_source)+['run','--rm','-T','migrate','python','-c',downgrade],'legacy-source-downgrade')
 oldbackup=runtime/'old-backup';manage(legacy_source,'backup','legacy-backup',('--backup-dir',str(oldbackup)));shutil.copy2(oldbackup/'manifest.json',L/'LEGACY-BACKUP-MANIFEST.json')
 manage(legacy_target,'restore','legacy-restore',('--backup-dir',str(oldbackup),'--confirm',legacy_target))
 legacy_query="SELECT json_build_object('revision',(select version_num from alembic_version),'users',(select count(*) from users),'controls',(select json_object_agg(scope,enabled) from admission_controls),'calls',(select count(*) from model_calls))"
 legacy=json.loads(output(legacy_target,['exec','-T','postgres','psql','-U','paperpilot_admin','-d','paperpilot_c1_legacy','-At','-c',legacy_query]));assert legacy['revision']=='20261210_0007' and legacy['users']==1 and legacy['calls']==0 and not any(legacy['controls'].values())
 probe="from deploy.entrypoint import load_secrets;load_secrets();from app.admission.service import reserve;from app.admission.config import AdmissionError;from app.core.recovery import RecoveryBlocked;from uuid import UUID;\ntry:reserve(UUID('00000000-0000-0000-0000-000000000088'),None,'old_restore','embedding','fake','fake',3)\nexcept (AdmissionError,RecoveryBlocked) as e:assert isinstance(e,RecoveryBlocked) or e.code=='models_disabled';print('OLD_RESTORE_MODEL_SEND_BLOCKED')\nelse:raise RuntimeError('Unsafe restored model gate')"
 run(compose(legacy_target)+['run','--rm','--no-deps','-T','backend','python','-c',probe],'legacy-model-gate')
 save('LEGACY-RESTORE-RESULT.json',dict(status='PASS',**legacy,provider_send_blocked=True))
 result.update(status='PASS_C1_LINUX_ACCEPTANCE',revision='20261210_0007',concurrency_connections=8,persistent_calls=6,restored_models_disabled=True,invalid_invitation_rejected=True)
except BaseException as error:
 import traceback
 (L/'failure.log').write_text(traceback.format_exc(),encoding='utf-8');result['failure_type']=type(error).__name__
 for p in configs:run(compose(p)+['logs','--no-color','--tail','50'],p+'-diagnostics',ok=False)
finally:
 clean=[]
 for p in configs:
  if manage(p,'clean',p+'-clean',('--confirm',p),ok=False)==0:clean.append(p)
 result['cleaned_projects']=clean
 if len(clean)==len(configs):
  for p in configs:
   directory=R/'.runtime/recovery'/p
   assert directory.resolve().parent==(R/'.runtime/recovery').resolve()
   save(p+'-RECOVERY-STATE.json',json.loads((directory/'state.json').read_text(encoding='utf-8')));shutil.rmtree(directory)
  assert runtime.resolve().parent==(R/'.runtime').resolve();shutil.rmtree(runtime);result['synthetic_runtime_removed']=True
 save('CONTAINER-ACCEPTANCE-RESULT.json',result)
if result['status']!='PASS_C1_LINUX_ACCEPTANCE':raise SystemExit(1)
