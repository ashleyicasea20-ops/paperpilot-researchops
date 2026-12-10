"""Scoped Compose operations. No global prune, no implicit volume deletion."""
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
from backup_validation import digest, private_directory, verified_backup
import subprocess
import sys
from operation_lock import project_lock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app.core.recovery import RecoveryStore, RecoveryBlocked, deployment_id
def restore_backup(folder, scratch, project, database, preflight, counts, hashes, restore_db, import_pdf, revision, emit=print, pause=None, space_check=None, empty_counts=None, prepare_database=None, recovery=None, models_closed=None):
    state = dict(status='FAILED', completed=[], failed_stage=None, database_restore_started=False, database_restored=False, partial_restore=False, services_stopped=pause is None)
    activated=False
    def phase(name):
        if recovery:recovery.phase(name)
    stage = 'manifest_and_file_integrity'
    try:
        with verified_backup(folder, scratch) as (manifest, snapshot):
            state['completed'].append(stage)
            stage = 'pdf_readonly_preflight'
            with (snapshot/'private.tar').open('rb') as source:
                if preflight(source) != manifest['private_objects']:raise RuntimeError('Archive object hashes differ')
            state['completed'].append(stage)
            stage = 'source_target_isolation'
            if manifest['project']==project:raise RuntimeError('Restore must target a DIFFERENT isolated project')
            if manifest['database']!=database:raise RuntimeError('Database name mismatch')
            if prepare_database:prepare_database(manifest,False)
            state['completed'].append(stage)
            stage = 'empty_target_checks'
            if any((empty_counts or counts)().values()):raise RuntimeError('Restore target is not empty')
            if hashes():raise RuntimeError('Restore target private volume is not empty')
            state['completed'].append(stage)
            if space_check:space_check(snapshot)
            if recovery:
                recovery.transition('restoring','quiesce');activated=True
            if pause:
                pause();state['services_stopped']=True
                if any((empty_counts or counts)().values()) or hashes():raise RuntimeError('Restore target changed before quiescence')
            stage = 'database_restore';phase(stage)
            state['database_restore_started']=True
            if prepare_database:prepare_database(manifest,True)
            with (snapshot/'database.dump').open('rb') as source:restore_db(source)
            state['database_restored']=True;state['completed'].append(stage)
            stage = 'pdf_import';phase(stage)
            with (snapshot/'private.tar').open('rb') as source:import_pdf(source)
            state['completed'].append(stage)
            stage = 'consistency_verification';phase(stage)
            if hashes()!=manifest['private_objects']:raise RuntimeError('Restored PDF hashes differ')
            actual=counts()
            expected=manifest['database_counts']
            bootstrap={'admission_controls':4,'admission_invites':0,'admission_accounts':0,'admission_counters':0,'model_calls':0,'admission_rates':0}
            if any(actual.get(n)!=v for n,v in expected.items()) or any(n not in bootstrap or v!=bootstrap[n] for n,v in actual.items() if n not in expected):raise RuntimeError('Restored row counts differ')
            if revision()!=b'20261210_0007':raise RuntimeError('Restored schema mismatch')
            state['completed'].append(stage)
            if recovery:
                stage='models_closed_verification';phase(stage)
                if models_closed is None or not models_closed():raise RecoveryBlocked('Restored model gates are not closed')
                state['completed'].append(stage)
        if recovery:recovery.transition('verified','all_consistency_checks_passed')
        state['status']='PASS_RESTORE_BYTES_AND_REVISION'
    except BaseException as error:
        state['status']='FAILED'
        state['failed_stage']=stage;state['failure_type']=type(error).__name__
        state['partial_restore']=state['database_restore_started']
        if recovery and activated:
            stage=recovery.read()['stage'];state['failed_stage']=stage
            recovery.transition('failed',stage)
        raise
    finally:
        emit('RESTORE_STATE='+json.dumps(state,sort_keys=True))
    return state

class UniqueValue(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        seen=getattr(namespace,'_seen',set())
        if self.dest in seen:parser.error('Repeated option: '+option_string)
        seen.add(self.dest);namespace._seen=seen;setattr(namespace,self.dest,values)


def parse_args(argv=None):
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('action',choices=['config','build','start','status','logs','stop','backup','restore','clean','migrate','initialize','recovery-status','recovery-confirm','admission'])
    parser.add_argument('--project',required=True,action=UniqueValue)
    parser.add_argument('--env-file',required=True,action=UniqueValue)
    parser.add_argument('--acceptance',action='store_true')
    parser.add_argument('--mode',choices=['development','production','acceptance'],default='development',action=UniqueValue)
    parser.add_argument('--local-simulation',action='store_true')
    parser.add_argument('--backup-dir',action=UniqueValue)
    parser.add_argument('--confirm',action=UniqueValue)
    parser.add_argument('--reconciled',action='store_true')
    parser.add_argument('--cli',nargs=argparse.REMAINDER)
    args=parser.parse_args(argv)
    if not re.fullmatch(r'paperpilot-[a-z0-9][a-z0-9_-]{1,48}',args.project):parser.error('Explicit paperpilot-* project required')
    if args.acceptance and args.mode not in ('development','acceptance'):parser.error('Conflicting modes')
    args.mode='acceptance' if args.acceptance else args.mode
    if args.local_simulation and args.mode!='production':parser.error('Simulation requires production mode')
    if args.action in ('restore','clean','recovery-confirm') and args.confirm!=args.project:parser.error('Exact --confirm PROJECT required')
    if args.action in ('restore','backup') and not args.backup_dir:parser.error('Explicit --backup-dir required')
    if args.action=='recovery-confirm' and not args.reconciled:parser.error('Explicit --reconciled required')
    if args.action=='admission' and not args.cli:parser.error('Explicit --cli COMMAND required')
    if args.cli and args.action!='admission':parser.error('--cli is only valid for admission')
    args.env_file=str(Path(args.env_file).resolve())
    return args


def main(argv=None):
    args=parse_args(argv)
    with project_lock(ROOT,args.project,'all'):
        return managed_main(args)


def managed_main(args):
    os.environ['COMPOSE_PARALLEL_LIMIT']='1'
    identity=deployment_id(ROOT,args.project)
    os.environ['PAPERPILOT_DEPLOYMENT_ID']=identity
    recovery=RecoveryStore(ROOT/'.runtime'/'recovery'/args.project,args.project,identity)
    base=['docker','compose','--project-name',args.project,'--env-file',str(Path(args.env_file).resolve()),'-f',str(ROOT/'compose.yaml')]
    mode=args.mode
    if mode=='production':
        base+=['-f',str(ROOT/'compose.production.yaml')]
        if args.local_simulation:base+=['-f',str(ROOT/'compose.production.local.yaml')]
    elif mode=='acceptance':base+=['-f',str(ROOT/'compose.acceptance.yaml')]
    def run(*command,**kwargs):return subprocess.run(base+list(command),cwd=ROOT,check=True,**kwargs)
    config=json.loads(subprocess.check_output(base+['config','--format','json'],cwd=ROOT))
    if config['name']!=args.project:raise RuntimeError('Project identity mismatch')
    database=config['services']['postgres']['environment']['POSTGRES_DB']
    if not re.fullmatch(r'[a-z][a-z0-9_]{2,62}',database):raise RuntimeError('Invalid database identity')
    if mode=='production':
        cfg=config['services']['caddy']['environment']
        if not cfg.get('DOMAIN') or not cfg.get('ACME_EMAIL'):raise RuntimeError('Explicit production ingress configuration required')
        if not args.local_simulation and (cfg['DOMAIN'].endswith('.invalid') or cfg['DOMAIN'] in ('localhost','127.0.0.1')):raise RuntimeError('Actual production domain required')
    backend=config['services'].get('backend',{})
    if not backend:raise RecoveryBlocked('Backend recovery configuration missing')
    if backend:
        environment=backend['environment']
        if environment.get('PAPERPILOT_DEPLOYMENT_PROJECT')!=args.project or environment.get('PAPERPILOT_DEPLOYMENT_ID')!=identity:raise RecoveryBlocked('Compose recovery identity mismatch')
        mounts=[m for m in backend.get('volumes',[]) if m.get('target')=='/run/paperpilot-recovery']
        if len(mounts)!=1 or Path(mounts[0]['source']).resolve()!=recovery.directory.resolve() or not mounts[0].get('read_only'):raise RecoveryBlocked('Compose recovery mount mismatch')
    def initialize():
        existing=set(subprocess.check_output(['docker','volume','ls','--format','{{.Name}}'],cwd=ROOT).decode().splitlines())
        names={config['volumes'][n]['name'] for n in ('pgdata','private_pdf')}
        if existing & names:raise RecoveryBlocked('Cannot initialize state over existing deployment data')
        recovery.initialize()
    if args.action=='initialize':initialize();return
    if args.action=='recovery-status':print(json.dumps(recovery.read(),sort_keys=True));return
    if args.action=='start':
        if not recovery.directory.exists():initialize()
        recovery.require_business()
    if args.action=='admission':
        if args.cli[0]=='models' and 'enable' in args.cli:recovery.require_models()
        run('exec','-T','backend','python','-m','app.admission.cli',*args.cli);return
    if args.action in ('config','build','start','status','logs','stop','migrate'):
        options={'config':['config','--quiet'],'build':['build','--pull'],'start':['up','-d','--wait'],'status':['ps'],'logs':['logs','--tail','100'],'stop':['stop'],'migrate':['run','--rm','migrate']}
        run(*options[args.action]);return
    if args.action=='clean':
        run('down','--volumes');return
    folder=Path(args.backup_dir).absolute() if args.backup_dir else None
    # Compose limits simultaneous build/service operations on small hosts.
    # Pause inbound traffic AND all application writers before both snapshots.
    def database_counts():
        query="SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename<>'alembic_version' ORDER BY tablename"
        tables=subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c',query],cwd=ROOT).decode().splitlines()
        counts={}
        for table in tables:
            if not re.fullmatch(r'[a-z_]+',table):raise RuntimeError('Unexpected table identifier')
            counts[table]=int(subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c','SELECT count(*) FROM public.'+table],cwd=ROOT))
        return counts
    def models_closed():
        query="SELECT count(*)=3 AND NOT bool_or(enabled) FROM admission_controls WHERE scope IN ('all','embedding','chat')"
        return subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c',query],cwd=ROOT).strip()==b't'
    if args.action=='recovery-confirm':
        recovery.require_business()
        if not models_closed():raise RecoveryBlocked('Disable all model gates before reconciliation acknowledgment')
        recovery.confirm_admission();print('Recovery admission acknowledged; model gates remain closed');return
    if args.action=='backup':
        recovery.require_business()
        folder.mkdir(mode=0o700,parents=True,exist_ok=False)
        private_directory(folder)
        run('stop','caddy','backend')
        dump=folder/'database.dump';pdf=folder/'private.tar'
        try:
            with dump.open('xb') as output:run('exec','-T','postgres','pg_dump','-U','paperpilot_admin','-d',database,'-Fc',stdout=output)
            with pdf.open('xb') as output:run('run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','export',stdout=output)
            with pdf.open('rb') as source:
                archive_hashes=json.loads(subprocess.check_output(base+['run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','preflight'],cwd=ROOT,stdin=source))
            hashes=json.loads(subprocess.check_output(base+['run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','hashes'],cwd=ROOT))
            if hashes!=archive_hashes:raise RuntimeError('Private objects changed during backup')
            for file in (dump,pdf):file.chmod(0o600)
            counts=database_counts()
            manifest=dict(project=args.project,database=database,created=datetime.now(timezone.utc).isoformat(),files={p.name:digest(p) for p in (dump,pdf)},private_objects=hashes,database_counts=counts,consistent_writes_paused=True)
            pending=folder/'manifest.pending'
            pending.write_text(json.dumps(manifest,indent=2),encoding='utf-8');pending.chmod(0o600)
            pending.replace(folder/'manifest.json')
        except BaseException:
            print('Backup incomplete; writers remain stopped. Inspect and retry explicitly.');raise
        print('Matched database/PDF backup saved; backend and ingress remain STOPPED. Explicit start resumes service.')
    else:
        def preflight(source):
            return json.loads(subprocess.check_output(base+['run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','preflight'],cwd=ROOT,stdin=source))
        def hashes():
            return json.loads(subprocess.check_output(base+['run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','hashes'],cwd=ROOT))
        def restore_db(source):
            recovery.phase('pg_restore')
            run('exec','-T','postgres','pg_restore','--exit-on-error','--clean','--if-exists','-U','paperpilot_admin','-d',database,stdin=source)
            recovery.phase('migration')
            run('run','--rm','migrate')
            recovery.phase('model_disable')
            run('exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-v','ON_ERROR_STOP=1','-c',"UPDATE admission_controls SET enabled=false WHERE scope IN ('all','embedding','chat')")
        def import_pdf(source):
            run('run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','import',stdin=source)
        def revision():
            return subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c','select version_num from alembic_version'],cwd=ROOT).strip()
        def empty_counts():
            values=database_counts()
            if values.get('admission_controls')==4:
                enabled=int(subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c',"select count(*) from admission_controls where enabled"],cwd=ROOT))
                if enabled:raise RuntimeError('Target admission policy was already enabled')
                values.pop('admission_controls')
            return values
        def prepare_database(manifest,execute):
            admission={'admission_controls','admission_invites','admission_accounts','admission_counters','model_calls','admission_rates'}
            present=set(manifest['database_counts']) & admission
            if present and present!=admission:raise RuntimeError('Incomplete admission schema in backup manifest')
            if not present and execute:
                # Only after both empty-target checks, under the project lock.
                # Drop new empty FK dependents before restoring the legacy schema.
                code="import os;from pathlib import Path;assert os.environ['DB_USER']=='paperpilot_owner' and os.environ['DB_HOST']=='postgres';os.environ['DB_PASSWORD']=Path(os.environ['DB_PASSWORD_FILE']).read_text().strip();from app.db.session import get_engine;from alembic import command;from alembic.config import Config;engine=get_engine();\nwith engine.begin() as c:\n cfg=Config('alembic.ini');cfg.attributes['connection']=c;command.downgrade(cfg,'20261203_0006')"
                run('run','--rm','-T','migrate','python','-c',code)
        def space_check(snapshot):
            margin=64*1024*1024
            private_free=int(subprocess.check_output(base+['run','--rm','--no-deps','-T','backend','python','-c',"import shutil;print(shutil.disk_usage('/private').free)"],cwd=ROOT))
            database_free=int(subprocess.check_output(base+['exec','-T','postgres','df','-B1','--output=avail','/var/lib/postgresql/data'],cwd=ROOT).decode().splitlines()[-1])
            if private_free<(snapshot/'private.tar').stat().st_size*5+margin or database_free<(snapshot/'database.dump').stat().st_size*5+margin:raise RuntimeError('Insufficient estimated restore space')
        restore_backup(folder,ROOT/'.runtime',args.project,database,preflight,database_counts,hashes,restore_db,import_pdf,revision,pause=lambda:run('stop','caddy','backend'),space_check=space_check,empty_counts=empty_counts,prepare_database=prepare_database,recovery=recovery,models_closed=models_closed)
        print('Restore bytes and revision verified; services remain STOPPED. Perform API/count/source acceptance after explicit start; this message alone is not a full recovery PASS.')

if __name__=='__main__':main()
