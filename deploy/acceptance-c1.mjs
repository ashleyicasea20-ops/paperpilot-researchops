// Host-side browser against actual Linux containers. No page.route / mock API.
import {createRequire} from 'node:module';
import {readFileSync,writeFileSync} from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createHash} from 'node:crypto';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const require=createRequire(path.join(root,'frontend/package.json'));const {chromium,expect}=require('@playwright/test');
const [phase,web,evidenceDir]=process.argv.slice(2);const fixture=path.join(root,'frontend/tests/fixtures/synthetic.pdf');
if(!['flow','persist','restore'].includes(phase)||!/^http:\/\/127\.0\.0\.1:\d+$/.test(web))throw Error('Explicit local acceptance URL and phase required');
const evidence={phase,models:'explicit offline Fake Providers only',realProviderPosts:0,http:[],steps:[]};let browser,page,ownerToken;
const pending=[];
try{
 browser=await chromium.launch({headless:true,channel:process.platform==='win32'?'msedge':undefined});const ctx=await browser.newContext({viewport:{width:1440,height:1050}});page=await ctx.newPage();
 page.on('response',res=>{const u=new URL(res.url());if(u.pathname.startsWith('/api/v1/')){expect(u.origin).toBe(web);evidence.http.push({method:res.request().method(),path:u.pathname,status:res.status(),bearerHeaderPresent:!!res.request().headers().authorization});}});
 page.on('response',r=>{if(r.url().endsWith('/auth/login')&&r.status()===200)pending.push(r.json().then(v=>{ownerToken=v.access_token;}));});
 await page.goto(web+'/dashboard');
 if(phase==='flow'){
  await page.getByRole('button',{name:'New here? Create an account'}).click();await page.getByLabel('Email',{exact:true}).fill('stage07-container@example.com');await page.getByLabel('Password',{exact:true}).fill(process.env.STAGE07_ACCEPTANCE_PASSWORD);await page.getByLabel('Invitation code',{exact:true}).fill(process.env.C1_INVITE);await page.getByRole('button',{name:'Create account',exact:true}).click();await expect(page.getByRole('status')).toContainText('Account created');
 }
 await page.getByLabel('Email',{exact:true}).fill('stage07-container@example.com');await page.getByLabel('Password',{exact:true}).fill(process.env.STAGE07_ACCEPTANCE_PASSWORD);await page.getByRole('button',{name:'Sign in',exact:true}).click();
 if(phase==='flow'){
  await expect(page.getByRole('heading',{name:'Create your first research workspace',exact:true})).toBeVisible();await page.getByLabel('New workspace name',{exact:true}).fill('Stage07 container A');await page.getByRole('button',{name:'Create workspace',exact:true}).click();
 }else{await expect(page.locator('.r-header')).toContainText('Stage07 container A');}
 const nav=async name=>{await page.getByRole('navigation',{name:'Main navigation'}).getByRole('link',{name,exact:true}).click();await expect(page.getByRole('heading',{name,exact:true})).toBeVisible();};
 await nav('Library');
 if(phase==='flow'){
  await page.locator('#r-upload').setInputFiles(fixture);await expect(page.getByRole('heading',{name:'synthetic.pdf',exact:true})).toBeVisible();await page.getByRole('button',{name:'Parse PDF',exact:true}).click();await expect(page.getByText('parse: ready',{exact:true})).toBeVisible({timeout:60000});await page.getByRole('button',{name:'Build chunks',exact:true}).click();await expect(page.getByText('chunks: 1 chunks',{exact:true})).toBeVisible();
  const embedding=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/embeddings'));await page.getByRole('button',{name:'Generate embeddings',exact:true}).click();await page.getByRole('dialog').getByRole('button',{name:'Confirm',exact:true}).click();expect((await embedding).status()).toBe(200);await expect(page.getByText('Ready for semantic retrieval',{exact:true})).toBeVisible();evidence.steps.push('actual Linux upload, parse, chunk and Fake Provider embedding');
  await nav('Search');await page.getByLabel('Search query',{exact:true}).fill('ARIMA');const searchPromise=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/search'));await page.getByRole('button',{name:'Search papers',exact:true}).click();const search=await searchPromise;expect(search.status()).toBe(200);expect((await search.json()).hits).toHaveLength(1);evidence.steps.push('actual PostgreSQL pgvector search with offline query vector');
  await nav('AI Assistant');await page.getByLabel('Research question',{exact:true}).fill('What does the synthetic research paper mention?');const qaPromise=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/qa'));await page.getByRole('button',{name:'Ask the papers',exact:true}).click();const qa=await qaPromise;expect(qa.status()).toBe(200);const answer=await qa.json();expect(answer.status).toBe('answered');expect(answer.citations).toHaveLength(1);expect(answer.citations[0].page_number).toBe(1);expect(answer.answer).toContain('[S1]');evidence.answer=answer;
  await page.getByRole('button',{name:'Inspect citation S1',exact:true}).click();await expect(page.getByRole('region',{name:'Citation panel'})).toContainText('ARIMA');await page.getByRole('button',{name:'View cited PDF · page 1',exact:true}).click();evidence.steps.push('actual QA citation revalidation with explicit Fake Chat Provider');
 }else{
  await page.locator('.r-paper').first().click();await expect(page.getByRole('heading',{name:'synthetic.pdf',exact:true})).toBeVisible();await expect(page.getByText('Ready for semantic retrieval',{exact:true})).toBeVisible();evidence.steps.push('document and current embedding remain after '+phase);
 }
 const downloadPromise=page.waitForResponse(r=>r.url().endsWith('/download'));await page.getByRole('button',{name:'View authenticated PDF',exact:true}).click();const download=await downloadPromise;expect(download.status()).toBe(200);const hash=createHash('sha256').update(await download.body()).digest('hex');expect(hash).toBe(createHash('sha256').update(readFileSync(fixture)).digest('hex'));evidence.pdf_sha256=hash;await page.screenshot({path:path.join(evidenceDir,phase+'-source.png'),fullPage:true});evidence.steps.push('authenticated original PDF bytes and physical page');
 if(phase==='flow'){
  const workspace=await page.getByLabel('Workspace',{exact:true}).inputValue();
  await Promise.all(pending);const ownerHeaders={Authorization:'Bearer '+ownerToken};
  const call=async(method,payloadPath,data,headers=ownerHeaders)=>ctx.request.fetch(web+payloadPath,{method,data,headers});
  const prefix='/api/v1/workspaces/'+workspace;
  const registration=await call('POST','/api/v1/auth/register',{email:'stage07-viewer@example.com',password:process.env.STAGE07_ACCEPTANCE_PASSWORD,invite_code:process.env.C1_INVITE_B},{});expect(registration.status()).toBe(201);
  const login=await call('POST','/api/v1/auth/login',{email:'stage07-viewer@example.com',password:process.env.STAGE07_ACCEPTANCE_PASSWORD},{});expect(login.status()).toBe(200);const viewerHeaders={Authorization:'Bearer '+(await login.json()).access_token};
  const me=await call('GET','/api/v1/auth/me',undefined,viewerHeaders);const viewerId=(await me.json()).id;
  expect((await call('GET',prefix+'/documents',undefined,viewerHeaders)).status()).toBe(404);
  expect((await call('POST',prefix+'/members',{user_id:viewerId,role:'viewer'})).status()).toBe(201);
  expect((await call('GET',prefix+'/documents',undefined,viewerHeaders)).status()).toBe(200);
  expect((await call('PATCH',prefix,{name:'forbidden'},viewerHeaders)).status()).toBe(403);
  expect((await call('POST',prefix+'/members',{user_id:viewerId,role:'admin'},viewerHeaders)).status()).toBe(403);
  expect((await call('DELETE',prefix+'/members/'+viewerId)).status()).toBe(204);
  expect((await call('GET',prefix+'/documents',undefined,viewerHeaders)).status()).toBe(404);
  expect((await call('GET',prefix+'/documents',undefined,{})).status()).toBe(401);
  evidence.steps.push('real database: outsider hidden, viewer read permitted, writes/admin forbidden, revocation immediate, anonymous denied');
  const countPath='/api/v1/acceptance/provider-counts';
  const beforeDenied=await (await call('GET',countPath)).json();
  const denied=await call('POST',prefix+'/search',{query:'ARIMA'});expect(denied.status()).toBe(429);expect((await denied.json()).detail).toBe('user_quota_exhausted');
  expect(await (await call('GET',countPath)).json()).toEqual(beforeDenied);
  const bspace=await call('POST','/api/v1/workspaces',{name:'Independent demo B'},viewerHeaders);expect(bspace.status()).toBe(201);const bid=(await bspace.json()).id;
  const upload=await ctx.request.post(web+'/api/v1/workspaces/'+bid+'/documents',{headers:viewerHeaders,multipart:{file:{name:'synthetic.pdf',mimeType:'application/pdf',buffer:readFileSync(fixture)}}});expect(upload.status()).toBe(201);const bdoc=(await upload.json()).id;
  const bpath='/api/v1/workspaces/'+bid+'/documents/'+bdoc;
  for(const step of ['parse','chunks','embeddings'])expect((await call('POST',bpath+'/'+step,{},viewerHeaders)).status()).toBe(200);
  const beforeGlobal=await (await call('GET',countPath)).json();
  const globalDenied=await call('POST','/api/v1/workspaces/'+bid+'/search',{query:'ARIMA'},viewerHeaders);expect(globalDenied.status()).toBe(429);expect((await globalDenied.json()).detail).toBe('global_budget_exhausted');
  expect(await (await call('GET',countPath)).json()).toEqual(beforeGlobal);
  evidence.accounting={after_workflow:beforeDenied,after_second_user:beforeGlobal,user_rejection_no_send:true,global_rejection_no_send:true};
  await page.getByRole('button',{name:'Close document details',exact:true}).click();
  await nav('Settings');await page.getByLabel('New workspace name',{exact:true}).fill('Stage07 container B');await page.getByRole('button',{name:'Create workspace',exact:true}).click();await nav('Library');await expect(page.locator('.r-paper')).toHaveCount(0);await page.getByLabel('Workspace',{exact:true}).selectOption(workspace);evidence.steps.push('workspace switch clears source and document state');
 }
 await page.getByRole('button',{name:'Sign out',exact:true}).click();await expect(page.getByRole('heading',{name:'Welcome back',exact:true})).toBeVisible();expect(await page.evaluate(()=>[localStorage.length,sessionStorage.length])).toEqual([0,0]);evidence.steps.push('logout clears temporary session data');evidence.status='PASS_C1_CONTAINER_BROWSER_'+phase.toUpperCase();
}catch(error){evidence.status='FAILED';evidence.failure={type:error.name,message:error.message?.replaceAll(process.env.STAGE07_ACCEPTANCE_PASSWORD,'[REDACTED]').replaceAll(process.env.C1_INVITE||'__absent_invite__','[REDACTED]').replaceAll(process.env.C1_INVITE_B||'__absent_invite_b__','[REDACTED]')};process.exitCode=1;await page?.screenshot({path:path.join(evidenceDir,phase+'-failure.png'),fullPage:true}).catch(()=>{});}finally{await browser?.close();writeFileSync(path.join(evidenceDir,'browser-'+phase+'.json'),JSON.stringify(evidence,null,2));console.log(evidence.status);}
