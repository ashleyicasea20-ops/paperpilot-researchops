// Focused UI behavior on the production build; API fixtures are explicitly mocked.
import {chromium,expect} from '@playwright/test';
import {writeFileSync} from 'node:fs';
import path from 'node:path';
const E=process.argv[2],WEB=process.argv[3]||'http://127.0.0.1:3099';const browser=await chromium.launch({channel:'msedge',headless:true});const results=[];let lastPage;
const fixtureUser={id:'10000000-0000-0000-0000-000000000001',email:'synthetic@example.com',is_active:true};
const workspace={id:'20000000-0000-0000-0000-000000000001',owner_id:fixtureUser.id,name:'Synthetic workspace',effective_role:'owner'};
async function pageFor(mode,options={}){
 const context=await browser.newContext({viewport:{width:1440,height:1000}});const page=await context.newPage();lastPage=page;let posts=0,registrationBody,loginCount=0;
 await page.route('**/api/v1/**',async route=>{const req=route.request(),u=new URL(req.url()),p=u.pathname;let body={},status=200;
  if(p.endsWith('/auth/policy'))body={registration:mode};
  else if(p.endsWith('/auth/register')){registrationBody=req.postDataJSON();body=fixtureUser;status=201;}
  else if(p.endsWith('/auth/login')){loginCount++;body={access_token:'synthetic-token-'+loginCount,expires_in:3600};}
  else if(p.endsWith('/auth/me'))body=fixtureUser;
  else if(p==='/api/v1/workspaces')body={items:[workspace,{...workspace,id:workspace.id.slice(0,-1)+'2',name:'Workspace B'}],total:2,limit:100,offset:0};
  else if(p==='/api/v1/admission/me'){
   const first=req.headers().authorization==='Bearer synthetic-token-1';
   if(options.delayed&&first)await new Promise(r=>setTimeout(r,1200));
   body={embedding:{limit:first?3:9,used:0},chat:{limit:1,used:0},models_enabled:!options.disabled,resets_at:'2026-12-11T00:00:00+00:00'};
  }else if(p.endsWith('/search')&&req.method()==='POST'){posts++;status=options.disabled?503:429;body={detail:options.disabled?'models_disabled':'user_quota_exhausted'};}
  else if(p.endsWith('/documents'))body={items:[],total:0,limit:20,offset:0};
  else body={items:[],total:0,limit:20,offset:0};
  await route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)}).catch(()=>{});
 });
 return {page,context,posts:()=>posts,registration:()=>registrationBody};
}
async function login(page){await page.getByLabel('Email',{exact:true}).fill('synthetic@example.com');await page.getByLabel('Password',{exact:true}).fill('Synthetic UI password 123');await page.getByRole('button',{name:'Sign in',exact:true}).click();await expect(page.locator('.r-header')).toContainText('Synthetic workspace');}
try{
 {const {page,context}=await pageFor('closed');await page.goto(WEB+'/dashboard');await expect(page.getByText('Registration is closed. Existing accounts can still sign in.')).toBeVisible();await expect(page.getByRole('button',{name:'New here? Create an account'})).toBeDisabled();await page.screenshot({path:path.join(E,'ui-registration-closed.png'),fullPage:true});results.push('closed registration: clear hint and existing login retained');await context.close();}
 {const {page,context,registration}=await pageFor('invite_only');await page.goto(WEB+'/dashboard');await page.getByRole('button',{name:'New here? Create an account'}).click();await page.getByLabel('Invitation code').fill('synthetic-ui-fixture-not-a-real-invite');await page.getByLabel('Email',{exact:true}).fill('synthetic@example.com');await page.getByLabel('Password',{exact:true}).fill('Synthetic UI password 123');await page.getByRole('button',{name:'Create account',exact:true}).click();await expect(page.getByRole('status')).toContainText('Account created');expect(registration().invite_code).toBe('synthetic-ui-fixture-not-a-real-invite');expect(await page.evaluate(()=>[localStorage.length,sessionStorage.length])).toEqual([0,0]);results.push('invitation goes only in registration body; browser stores remain empty');await context.close();}
 for(const disabled of [false,true]){const {page,context,posts}=await pageFor('invite_only',{disabled});await page.goto(WEB+'/dashboard');await login(page);await expect(page.getByRole('region',{name:'Model quota'})).toHaveCount(1);await expect(page.getByRole('region',{name:'Model quota'})).toContainText('Embedding: 3 remaining');await page.getByRole('navigation',{name:'Main navigation'}).getByRole('link',{name:'Search',exact:true}).click();await page.getByLabel('Search query',{exact:true}).fill('ARIMA');await page.getByRole('button',{name:'Search papers',exact:true}).click();await expect(page.locator('.r-notice[role=alert]')).toContainText(disabled?'Model operations are disabled':'Your model quota is exhausted');await page.waitForTimeout(700);expect(posts()).toBe(1);await page.screenshot({path:path.join(E,disabled?'ui-model-disabled.png':'ui-quota-exhausted.png'),fullPage:true});results.push(disabled?'disabled notice, one request, no automatic retry':'429 quota notice, one request, no automatic retry');await context.close();}
 {const {page,context}=await pageFor('invite_only',{delayed:true});await page.goto(WEB+'/dashboard');await login(page);await page.getByRole('button',{name:'Sign out',exact:true}).click();await login(page);await expect(page.getByRole('region',{name:'Model quota'})).toHaveCount(1);await expect(page.getByRole('region',{name:'Model quota'})).toContainText('Embedding: 9 remaining');await page.waitForTimeout(1500);await expect(page.getByRole('region',{name:'Model quota'})).not.toContainText('Embedding: 3 remaining');await page.getByLabel('Workspace',{exact:true}).selectOption(workspace.id.slice(0,-1)+'2');await expect(page.getByRole('region',{name:'Model quota'})).toHaveCount(1);await expect(page.getByRole('region',{name:'Model quota'})).toContainText('Embedding: 9 remaining');results.push('late old-session quota cannot overwrite new user; workspace switch refetches current identity');await context.close();}
 writeFileSync(path.join(E,'FRONTEND-UI-RESULT.json'),JSON.stringify({status:'PASS',cases:results.length,results,scope:'production frontend with explicit API fixtures; separate real-container flow has no interception'},null,2));console.log('PASS',results.length);
}catch(error){const diagnostics=await lastPage?.evaluate(()=>({panels:[...document.querySelectorAll('[aria-label="Model quota"]')].map(n=>({text:n.textContent,html:n.outerHTML})),frames:document.querySelectorAll('.research-app').length}));await lastPage?.screenshot({path:path.join(E,'ui-failure.png'),fullPage:true});writeFileSync(path.join(E,'ui-diagnostics.json'),JSON.stringify(diagnostics,null,2));writeFileSync(path.join(E,'FRONTEND-UI-RESULT.json'),JSON.stringify({status:'FAILED',results,failure:error.message},null,2));process.exitCode=1;}finally{await browser.close();}
