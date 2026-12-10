"""Fresh scoped Linux Compose rehearsal; never reuses a configured database.

Only run on a Docker Linux host after reviewing the project configuration.
It creates synthetic secret files under ignored .runtime, never in evidence.
"""
from pathlib import Path
import argparse,datetime,json,os,secrets,shutil,subprocess,sys
ROOT=Path(__file__).resolve().parents[1]
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--evidence-dir',required=True);parser.add_argument('--port',type=int,default=8080);args=parser.parse_args()
    if not 1024<=args.port<=65535:parser.error('Use an unprivileged local port')
    engine=json.loads(subprocess.check_output(['docker','info','--format','{{json .}}']))
    if engine.get('OSType')!='linux':raise SystemExit('Real Linux Docker Engine required; nothing created')
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S');project='paperpilot-stage07-'+stamp;target=project+'-restore'
    runtime=ROOT/'.runtime'/project;runtime.mkdir(mode=0o700,parents=True,exist_ok=False);evidence=Path(args.evidence_dir).absolute();evidence.mkdir(parents=True,exist_ok=False)
    os.environ['COMPOSE_PARALLEL_LIMIT']='1'
    environment=dict(os.environ,STAGE07_ACCEPTANCE_PASSWORD='Synthetic-Stage07-'+secrets.token_hex(16))
    configs={};completed=[]
    def run(command,name,**kwargs):
        with (evidence/(name+'.log')).open('wb') as log:subprocess.run(command,cwd=ROOT,env=environment,stdout=log,stderr=subprocess.STDOUT,check=True,**kwargs)
    def compose(which):return ['docker','compose','-p',which,'--env-file',str(configs[which]),'-f','compose.yaml','-f','compose.acceptance.yaml']
    def manage(which,action,extra=()):run([sys.executable,'deploy/manage.py',action,'--project',which,'--env-file',str(configs[which]),'--acceptance',*extra],which+'-'+action)
    def inspect_database(which):
        sql="SELECT json_build_object('revision',(SELECT version_num FROM alembic_version),'pgvector',(SELECT extversion FROM pg_extension WHERE extname='vector'),'documents',(SELECT count(*) FROM documents),'vectors',(SELECT count(*) FROM document_chunk_embeddings),'dimensions',(SELECT json_agg(public.vector_dims(embedding)) FROM document_chunk_embeddings),'role',(SELECT rolsuper FROM pg_roles WHERE rolname='paperpilot_app'))"
        data=json.loads(subprocess.check_output(compose(which)+['exec','-T','postgres','psql','-U','paperpilot_admin','-d','paperpilot_stage07','-At','-c',sql],cwd=ROOT))
        assert data['revision']=='20261203_0006' and data['pgvector']=='0.8.7' and data['documents']==data['vectors']==1 and data['dimensions']==[1024] and data['role'] is False
        return data
    result=dict(status='FAILED',project=project,restore_project=target,real_supplier_posts={'dashscope':0,'deepseek':0},providers='explicit offline Fake Providers; no real supplier calls')
    try:
        for name in (project,target):
            directory=runtime/name;directory.mkdir(mode=0o700)
            run([sys.executable,'deploy/init-secrets.py',str(directory/'secrets')],name+'-secret-init')
            cfg=directory/'local.env';cfg.write_text('\n'.join(['COMPOSE_PROJECT_NAME='+name,'POSTGRES_DB=paperpilot_stage07','SECRET_DIR='+(directory/'secrets').as_posix(),'ALLOWED_HOSTS=127.0.0.1,localhost','HTTP_PORT='+str(args.port),'EMBEDDING_ENABLED=false','CHAT_ENABLED=false','CORS_ORIGINS='])+'\n',encoding='utf-8');cfg.chmod(0o600);configs[name]=cfg
        manage(project,'config');manage(project,'build');manage(project,'start');completed.append(project)
        run(compose(project)+['run','--rm','--no-deps','-T','backend','python','-m','pytest','tests/test_posix_storage.py','-q'],'real-linux-storage')
        run([sys.executable,'deploy/verify-runtime.py',str(evidence),project,str(configs[project])],'runtime-checks')
        run(['node','deploy/acceptance-browser.mjs','flow','http://127.0.0.1:'+str(args.port),str(evidence)],'browser-flow')
        result['database_before_restart']=inspect_database(project)
        run(compose(project)+['restart','postgres','backend'],'restart')
        manage(project,'start');run(['node','deploy/acceptance-browser.mjs','persist','http://127.0.0.1:'+str(args.port),str(evidence)],'browser-persist')
        result['database_after_restart']=inspect_database(project)
        backup=runtime/'backup';manage(project,'backup',('--backup-dir',str(backup)))
        shutil.copy2(backup/'manifest.json',evidence/'BACKUP-MANIFEST.json')
        # Release ingress before starting the second project on the same local port.
        manage(project,'stop');manage(target,'build');manage(target,'start');completed.append(target)
        manage(target,'restore',('--backup-dir',str(backup),'--confirm',target));manage(target,'start')
        run(['node','deploy/acceptance-browser.mjs','restore','http://127.0.0.1:'+str(args.port),str(evidence)],'browser-restore')
        result['database_after_restore']=inspect_database(target);result['status']='PASS_OFFLINE_LINUX_CONTAINER_REHEARSAL'
    except BaseException as error:
        result['failure_type']=type(error).__name__
        for name in configs:
            try:run(compose(name)+['logs','--no-color','--tail','80'],name+'-failure-diagnostics')
            except BaseException:pass
    finally:
        clean=[]
        for name in configs:
            try:manage(name,'clean',('--confirm',name));clean.append(name)
            except BaseException:result.setdefault('cleanup_failures',[]).append(name)
        result['cleaned_projects']=clean
        # Retain synthetic backup/secrets privately if any cleanup failed, so
        # operators can diagnose; never copy them to the review evidence folder.
        if not result.get('cleanup_failures'):
            assert runtime.resolve().parent==(ROOT/'.runtime').resolve() and runtime.name==project
            shutil.rmtree(runtime);result['runtime_secret_and_backup_directory_removed']=True
        environment.clear();(evidence/'CONTAINER-REHEARSAL.json').write_text(json.dumps(result,indent=2))
    if result['status']!='PASS_OFFLINE_LINUX_CONTAINER_REHEARSAL' or result.get('cleanup_failures'):raise SystemExit(1)

if __name__=='__main__':main()
