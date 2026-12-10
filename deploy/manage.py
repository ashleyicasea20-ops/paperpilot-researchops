"""Scoped Compose operations. No global prune, no implicit volume deletion."""
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
from backup_validation import digest, private_directory, verified_backup
import subprocess

ROOT=Path(__file__).resolve().parents[1]
def restore_backup(folder, scratch, project, database, preflight, counts, hashes, restore_db, import_pdf, revision, emit=print):
    state = dict(status='FAILED', completed=[], failed_stage=None, database_restore_started=False, database_restored=False, partial_restore=False, services_stopped=True)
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
            state['completed'].append(stage)
            stage = 'empty_target_checks'
            if any(counts().values()):raise RuntimeError('Restore target is not empty')
            if hashes():raise RuntimeError('Restore target private volume is not empty')
            state['completed'].append(stage)
            stage = 'database_restore'
            state['database_restore_started']=True
            with (snapshot/'database.dump').open('rb') as source:restore_db(source)
            state['database_restored']=True;state['completed'].append(stage)
            stage = 'pdf_import'
            with (snapshot/'private.tar').open('rb') as source:import_pdf(source)
            state['completed'].append(stage)
            stage = 'consistency_verification'
            if hashes()!=manifest['private_objects']:raise RuntimeError('Restored PDF hashes differ')
            if counts()!=manifest['database_counts']:raise RuntimeError('Restored row counts differ')
            if revision()!=b'20261203_0006':raise RuntimeError('Restored schema mismatch')
            state['completed'].append(stage)
        state['status']='PASS_RESTORE_BYTES_AND_REVISION'
    except BaseException as error:
        state['status']='FAILED'
        state['failed_stage']=stage;state['failure_type']=type(error).__name__
        state['partial_restore']=state['database_restore_started']
        raise
    finally:
        emit('RESTORE_STATE='+json.dumps(state,sort_keys=True))
    return state

def main():
    os.environ['COMPOSE_PARALLEL_LIMIT']='1'
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['config','build','start','status','logs','stop','backup','restore','clean'])
    parser.add_argument('--project',required=True);parser.add_argument('--env-file',required=True);parser.add_argument('--acceptance',action='store_true');parser.add_argument('--backup-dir');parser.add_argument('--confirm')
    args=parser.parse_args()
    if not re.fullmatch(r'paperpilot-[a-z0-9][a-z0-9_-]{1,48}',args.project):parser.error('Explicit paperpilot-* project required')
    base=['docker','compose','--project-name',args.project,'--env-file',str(Path(args.env_file).resolve()),'-f',str(ROOT/'compose.yaml')]
    if args.acceptance:base+=['-f',str(ROOT/'compose.acceptance.yaml')]
    def run(*command,**kwargs):return subprocess.run(base+list(command),cwd=ROOT,check=True,**kwargs)
    config=json.loads(subprocess.check_output(base+['config','--format','json'],cwd=ROOT))
    if config['name']!=args.project:raise RuntimeError('Project identity mismatch')
    database=config['services']['postgres']['environment']['POSTGRES_DB']
    if not re.fullmatch(r'[a-z][a-z0-9_]{2,62}',database):raise RuntimeError('Invalid database identity')
    if args.action in ('config','build','start','status','logs','stop'):
        options={'config':['config','--quiet'],'build':['build','--pull'],'start':['up','-d','--wait'],'status':['ps'],'logs':['logs','--tail','100'],'stop':['stop']}
        run(*options[args.action]);return
    if args.action=='clean':
        if args.confirm!=args.project:parser.error('clean requires --confirm EXACT_PROJECT')
        run('down','--volumes');return
    if not args.backup_dir:parser.error('backup/restore requires --backup-dir')
    folder=Path(args.backup_dir).absolute()
    # Compose limits simultaneous build/service operations on small hosts.
    # Pause inbound traffic AND all application writers before both snapshots.
    run('stop','caddy','backend')
    def database_counts():
        query="SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename<>'alembic_version' ORDER BY tablename"
        tables=subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c',query],cwd=ROOT).decode().splitlines()
        counts={}
        for table in tables:
            if not re.fullmatch(r'[a-z_]+',table):raise RuntimeError('Unexpected table identifier')
            counts[table]=int(subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c','SELECT count(*) FROM public.'+table],cwd=ROOT))
        return counts
    if args.action=='backup':
        folder.mkdir(mode=0o700,parents=True,exist_ok=False)
        private_directory(folder)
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
        if args.confirm!=args.project:parser.error('restore requires --confirm EXACT_NEW_PROJECT')
        def preflight(source):
            return json.loads(subprocess.check_output(base+['run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','preflight'],cwd=ROOT,stdin=source))
        def hashes():
            return json.loads(subprocess.check_output(base+['run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','hashes'],cwd=ROOT))
        def restore_db(source):
            run('exec','-T','postgres','pg_restore','--exit-on-error','--clean','--if-exists','-U','paperpilot_admin','-d',database,stdin=source)
        def import_pdf(source):
            run('run','--rm','--no-deps','-T','backend','python','deploy/volume_archive.py','import',stdin=source)
        def revision():
            return subprocess.check_output(base+['exec','-T','postgres','psql','-U','paperpilot_admin','-d',database,'-At','-c','select version_num from alembic_version'],cwd=ROOT).strip()
        restore_backup(folder,ROOT/'.runtime',args.project,database,preflight,database_counts,hashes,restore_db,import_pdf,revision)
        print('Restore bytes and revision verified; services remain STOPPED. Perform API/count/source acceptance after explicit start; this message alone is not a full recovery PASS.')

if __name__=='__main__':main()
