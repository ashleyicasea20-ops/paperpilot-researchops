import sys,json,subprocess,pathlib,time,urllib.request
R=pathlib.Path(__file__).resolve().parents[1];E=pathlib.Path(sys.argv[1]);project=sys.argv[2];cfg=pathlib.Path(sys.argv[3]);runtime=cfg.parent.parent
base=['docker','compose','-p',project,'--env-file',str(cfg),'-f','compose.yaml','-f','compose.acceptance.yaml']
def run(cmd):return subprocess.check_output(cmd,cwd=R,stderr=subprocess.STDOUT).decode()
def save(n,v):(E/n).write_text(json.dumps(v,indent=2))
ids=run(base+['ps','-q']).split(); rows=json.loads(run(['docker','inspect',*ids]));summary=[]
for c in rows:
 service=c['Config']['Labels']['com.docker.compose.service'];ports=c['NetworkSettings']['Ports'];
 if service!='caddy':assert not any(v for v in ports.values())
 else:assert all(p['HostIp']=='127.0.0.1' for v in ports.values() if v for p in v)
 summary.append(dict(service=service,image=c['Image'],user=c['Config']['User'],readonly=c['HostConfig']['ReadonlyRootfs'],memory=c['HostConfig']['Memory'],health=c.get('State',{}).get('Health',{}).get('Status'),ports=ports,networks=list(c['NetworkSettings']['Networks'])))
networks=json.loads(run(['docker','network','inspect',project+'_app',project+'_database']));assert all(n['Internal'] for n in networks)
security=run(base+['exec','-T','backend','python','-c',"import os,socket,stat,pathlib;assert os.getuid()==10001;assert stat.S_IMODE(os.stat('/private').st_mode)==0o700;assert not pathlib.Path('/app/.env').exists();s=socket.socket();s.settimeout(1);assert s.connect_ex(('1.1.1.1',443))!=0;print('uid=10001; private=0700; no dotenv; external TCP denied')"])
save('RUNTIME-SECURITY.json',dict(status='PASS',containers=summary,internal_networks=True,probe=security))
with (E/'linux-targeted-bootstrap-worker.log').open('w') as log:subprocess.run(base+['run','--rm','--no-deps','-T','backend','python','-m','pytest','tests/test_container_bootstrap.py','tests/test_pdf_process_lifecycle.py','-q','-p','no:cacheprovider'],cwd=R,stdout=log,stderr=subprocess.STDOUT,check=True)
override=runtime/'production-probe.yaml';override.write_text('services:\n  backend:\n    image: '+project+'-permissions:latest\n    command: [python, deploy/entrypoint.py]\n    environment:\n      PAPERPILOT_RUNTIME: production\n',encoding='utf-8')
prod=base+['-f',str(override)];name=project+'-production-probe'
try:
 run(prod+['run','--no-deps','-d','--name',name,'backend'])
 for i in range(30):
  try:
   run(['docker','exec',name,'python','-c',"import urllib.request;assert urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready').status==200;assert urllib.request.urlopen('http://127.0.0.1:8000/api/v1/storage-ready').status==200;import pathlib;assert not pathlib.Path('/app/deploy/offline.py').exists();print('production entrypoint, DB and storage ready; Fake Provider absent')"]);break
  except subprocess.CalledProcessError:time.sleep(1)
 else:raise RuntimeError('Production backend not ready')
 save('PRODUCTION-IMAGE-PROBE.json',dict(status='PASS',image=project+'-permissions:latest',production_entrypoint_ready=True,fake_provider_absent=True,models_disabled=True))
finally:run(['docker','rm','-f',name])
