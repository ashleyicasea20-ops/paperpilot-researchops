// TEST ONLY. Loopback-only synthetic API. Never imported by production code.
import http from "node:http";
import { readFileSync } from "node:fs";
const A="11111111-1111-4111-8111-111111111111", B="22222222-2222-4222-8222-222222222222";
const ids=["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1","aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2","aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3","aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4"];
let papers,spaces,settings,counter;
let researchCalls=[], members=[], workspaceCalls=[], preparationReads=[];
const heldSpaces=new Set();
const heldLists=new Set();
const pdf=readFileSync(new URL("./fixtures/synthetic.pdf",import.meta.url));
function reset(){
  researchCalls=[];workspaceCalls=[];preparationReads=[];for(const release of heldSpaces)release();heldSpaces.clear();members=[{user_id:"33333333-3333-4333-8333-333333333333",role:"owner",joined_at:null},{user_id:"55555555-5555-4555-8555-555555555555",role:"editor",joined_at:"2026-12-01T00:00:00Z"}];
  for(const release of heldLists)release();
  heldLists.clear();
  settings={forceRole:"",listError:0,expire:false,delayA:0,empty:false,holdAOffsetZero:false};
  spaces=[{id:A,name:"能源预测研究",effective_role:"owner"},{id:B,name:"第二研究空间",effective_role:"owner"}];
  const make=(id,name,status,wid=A)=>({id,workspace_id:wid,uploader_id:"33333333-3333-4333-8333-333333333333",original_filename:name,file_size:1258291,sha256:"a".repeat(64),status,created_at:"2026-12-03T04:00:00Z",updated_at:"2026-12-03T04:00:00Z",page_count:status==="ready"?3:null,has_text:status==="ready"?true:null,parser_version:status==="pending"?null:"pypdf-7.2.0/text-v1",error_code:status==="failed"?"invalid_pdf":null,text_outcome:status==="ready"?"extracted":"unavailable",ocr_recommended:false});
  papers=[make(ids[0],"能源预测方法研究.pdf","ready"),make(ids[1],"待解析模型比较.pdf","pending"),make(ids[2],"损坏实验笔记.pdf","failed"),{...make(ids[3],"扫描草稿.pdf","ready"),has_text:false,text_outcome:"no_text",ocr_recommended:true},make("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb","空间B独有.pdf","ready",B)];
  counter=10;
}
reset();
async function body(req){const chunks=[];for await(const c of req)chunks.push(c);return Buffer.concat(chunks);}
function send(res,status,value,headers={}){
  if(res.destroyed)return;
  res.writeHead(status,{"Content-Type":"application/json","Cache-Control":"no-store","X-PaperPilot-Test":"synthetic",...headers});
  res.end(value===undefined?"":JSON.stringify(value));
}
const server=http.createServer(async(req,res)=>{
  res.setHeader("Access-Control-Allow-Origin","http://127.0.0.1:3100");
  res.setHeader("Access-Control-Allow-Methods","GET,POST,PATCH,DELETE,OPTIONS");
  res.setHeader("Access-Control-Allow-Headers","Authorization,Content-Type,Accept");
  if(req.method==="OPTIONS"){res.writeHead(204);res.end();return;}
  const url=new URL(req.url,"http://127.0.0.1:8766"),path=url.pathname;
  if(path==="/__test__/reset"){reset();send(res,200,{synthetic:true,A,B,ids});return;}
  if(path==="/__test__/settings"){Object.assign(settings,JSON.parse((await body(req)).toString()||"{}"));send(res,200,settings);return;}
  if(path==="/__test__/papers"){
    const {count}=JSON.parse((await body(req)).toString());
    if(!Number.isInteger(count)||count<0||count>50){send(res,400,{detail:"Invalid synthetic count"});return;}
    const template=papers[0];
    papers=[...Array.from({length:count},(_,i)=>({...template,id:"eeeeeeee-eeee-4eee-8eee-"+String(i+1).padStart(12,"0"),workspace_id:A,original_filename:"pagination-"+(i+1)+".pdf"})),...papers.filter(p=>p.workspace_id!==A)];
    send(res,200,{count});return;
  }
  if(path==="/__test__/pending-lists"){send(res,200,{count:heldLists.size});return;}
  if(path==="/__test__/release-lists"){
    settings.holdAOffsetZero=false;
    for(const release of heldLists)release();
    heldLists.clear();send(res,200,{released:true});return;
  }
  if(path==="/__test__/research-mode"){
    settings.researchMode=true;spaces[0].name="Solar Forecast Lab";spaces[1].name="Materials Research";
    const names=["Solar forecasting methods.pdf","Model comparison.pdf","Experiment notes.pdf","Scanned appendix.pdf"];
    papers.forEach((p,i)=>p.original_filename=names[i]);send(res,200,{synthetic:true});return;
  }
  if(path==="/__test__/spaces"){
    const {count}=JSON.parse((await body(req)).toString());
    if(!Number.isInteger(count)||count<2||count>150){send(res,400,{});return;}
    spaces=[spaces[0],spaces[1],...Array.from({length:count-2},(_,i)=>({id:"abababab-abab-4bab-8bab-"+String(i+3).padStart(12,"0"),name:"Workspace "+(i+3),effective_role:"owner"}))];
    send(res,200,{spaces});return;
  }
  if(path==="/__test__/pending-spaces"){send(res,200,{count:heldSpaces.size});return;}
  if(path==="/__test__/release-spaces"){settings.holdSpaceOffset100=false;for(const release of heldSpaces)release();heldSpaces.clear();send(res,200,{});return;}
  if(path==="/__test__/metrics"){send(res,200,{researchCalls,workspaceCalls,preparationReads});return;}
  if(path==="/api/v1/auth/register"){
    const data=JSON.parse((await body(req)).toString());if(data.email==="existing@example.test"){send(res,409,{detail:"Email is already registered"});return;}
    send(res,201,{id:"66666666-6666-4666-8666-666666666666",email:data.email,is_active:true});return;
  }
  if(path==="/api/v1/health"){send(res,200,{status:"ok",service:"paperpilot-api",version:"test-only"});return;}
  if(path==="/api/v1/auth/login"){
    const data=JSON.parse((await body(req)).toString());
    if(!["Synthetic-Only","Synthetic-Only-Password"].includes(data.password)){send(res,401,{detail:"Invalid credentials"});return;}
    const role=data.email.split("@")[0];
    send(res,200,{access_token:"mock-"+role,token_type:"bearer",expires_in:900});return;
  }
  if(settings.expire){send(res,401,{detail:"Invalid access token"});return;}
  const token=req.headers.authorization||"";
  if(!token.startsWith("Bearer mock-")){send(res,401,{detail:"Invalid access token"});return;}
  const role=settings.forceRole||token.replace("Bearer mock-","");
  if(path==="/api/v1/auth/me"){send(res,200,{id:role==="viewer"?"44444444-4444-4444-8444-444444444444":"33333333-3333-4333-8333-333333333333",email:role+"@example.test",is_active:true});return;}
  if(path==="/api/v1/workspaces"){
    if(req.method==="POST"){
      const data=JSON.parse((await body(req)).toString());const workspace={id:"cccccccc-cccc-4ccc-8ccc-"+String(++counter).padStart(12,"0"),name:data.name,effective_role:"owner"};
      spaces.push(workspace);send(res,201,workspace);return;
    }
    const offset=Number(url.searchParams.get("offset")||0),limit=Number(url.searchParams.get("limit")||100);
    workspaceCalls.push({kind:"list",offset,limit});
    const all=(settings.empty?[]:spaces).filter(s=>s.id!==settings.deniedWorkspace).map(s=>({...s,effective_role:role}));
    const response={items:all.slice(offset,offset+limit),total:all.length,limit,offset};
    if(offset===100&&settings.holdSpaceOffset100)await new Promise(resolve=>heldSpaces.add(resolve));
    send(res,200,response);return;
  }
  const wm=path.match(/^\/api\/v1\/workspaces\/([^/]+)(?:\/(search|qa|members)(?:\/([^/]+))?)?$/);
  if(wm){
    const [,wid,action,mid]=wm;const space=spaces.find(w=>w.id===wid);
    if(!space||wid===settings.deniedWorkspace){send(res,404,{detail:"Workspace not found"});return;}
    if(!action&&req.method==="GET"){workspaceCalls.push({kind:"detail",id:wid});if(settings.workspaceDetailError){send(res,settings.workspaceDetailError,{});return;}send(res,200,{...space,effective_role:role});return;}
    if(!action&&req.method==="PATCH"){if(!["owner","admin"].includes(role)){send(res,403,{});return;}const data=JSON.parse((await body(req)).toString());space.name=data.name;send(res,200,{...space,effective_role:role});return;}
    if(!action&&req.method==="DELETE"){if(role!=="owner"){send(res,403,{});return;}spaces=spaces.filter(w=>w.id!==wid);papers=papers.filter(p=>p.workspace_id!==wid);send(res,204);return;}
    if(action==="members"){
      if(req.method==="GET"){const offset=Number(url.searchParams.get("offset")||0);send(res,200,{items:members.slice(offset,offset+20),total:members.length,offset,limit:20});return;}
      if(!["owner","admin"].includes(role)){send(res,403,{detail:"Insufficient workspace permissions"});return;}
      const value=req.method==="DELETE"?{}:JSON.parse((await body(req)).toString());
      const previous=members.find(m=>m.user_id===mid);
      if((previous?.role==="admin"||value.role==="admin")&&role!=="owner"){send(res,403,{});return;}
      if(req.method==="POST"){if(members.some(m=>m.user_id===value.user_id)){send(res,409,{});return;}const m={...value,joined_at:new Date().toISOString()};members.push(m);send(res,201,m);return;}
      if(!previous){send(res,404,{});return;}
      if(req.method==="DELETE"){members=members.filter(m=>m!==previous);send(res,204);return;}
      previous.role=value.role;send(res,200,previous);return;
    }
    if(action==="search"||action==="qa"){
      const value=JSON.parse((await body(req)).toString());researchCalls.push({kind:action,workspace:wid,body:value});
      const selected=papers.filter(p=>p.workspace_id===wid&&(value.document_ids===null||value.document_ids===undefined||value.document_ids.includes(p.id))&&p.embedded);
      const sourceText=settings.injectText?'<img src="https://untrusted.invalid/image" onerror="window.__researchXss=true">':"The study uses ARIMA for solar power forecasting.";
      const hits=selected.slice(0,value.top_k).map((p,i)=>({document_id:p.id,chunk_id:"77777777-7777-4777-8777-"+String(i+1).padStart(12,"0"),ordinal:0,page_number:1,text:settings.injectText?'<img src="https://untrusted.invalid/image" onerror="window.__researchXss=true">':'The study uses ARIMA for solar power forecasting.',start_offset:0,end_offset:sourceText.length,truncated:false,chunk_result_version:"88888888-8888-4888-8888-888888888888",embedding_result_version:"99999999-9999-4999-8999-999999999999",cosine_distance:0.366223}));
      if(settings.researchDelay)await new Promise(r=>setTimeout(r,settings.researchDelay));
      if(settings.researchError){send(res,settings.researchError,{detail:"synthetic failure"});return;}
      if(action==="search"){send(res,200,{workspace_id:wid,top_k:value.top_k,hits});return;}
      const citations=hits.map((h,i)=>({...h,citation_id:"S"+(i+1)}));
      send(res,200,citations.length?{status:"answered",answer:settings.invalidCitation?"Forged [S99]":(settings.injectText?'<img src="https://untrusted.invalid/image" onerror="window.__researchXss=true">':"The paper uses ARIMA.")+" [S1]",citations:citations.slice(0,1)}:{status:"insufficient_evidence",answer:"Insufficient evidence",citations:[]});return;
    }
  }
  const prep=path.match(/^\/api\/v1\/workspaces\/([^/]+)\/documents\/([^/]+)\/(chunks|embeddings)$/);
  if(prep){
    const [,wid,did,stage]=prep;const paper=papers.find(p=>p.id===did&&p.workspace_id===wid);
    if(!paper){send(res,404,{});return;}
    if(req.method==="GET"){
      preparationReads.push(stage);
      const failure=stage==="chunks"?settings.chunkGetError:settings.embeddingGetError;
      if(failure){send(res,failure,{detail:"synthetic state failure"});return;}
    }
    if(req.method==="POST"){
      researchCalls.push({kind:stage,workspace:wid,document:did});
      if(role==="viewer"){send(res,403,{});return;}
      if(paper.status!=="ready"||(stage==="embeddings"&&!paper.chunked)){send(res,409,{});return;}
      paper[stage==="chunks"?"chunked":"embedded"]=true;
    }
    if(stage==="chunks"){
      if(!paper.chunked){send(res,409,{detail:"chunk_not_generated"});return;}
      const value={document_id:did,result_version:"88888888-8888-4888-8888-888888888888",chunk_count:1,generated_at:"2026-12-09T00:00:00Z",reused:false};
      send(res,200,req.method==="POST"?value:{...value,offset:0,limit:5,next_offset:null,chunks:[{id:"77777777-7777-4777-8777-777777777777",ordinal:0,page_number:1,start_offset:0,end_offset:49,text:"The study uses ARIMA for solar power forecasting."}]});return;
    }
    send(res,200,{document_id:did,status:paper.embedded?"current":"chunk_missing",chunk_count:paper.chunked?1:null,embedding_count:paper.embedded?1:null,generation_enabled:true,usable_for_configured_space:!!paper.embedded,embedding_result_version:paper.embedded?"99999999-9999-4999-8999-999999999999":null});return;
  }
  const match=path.match(/^\/api\/v1\/workspaces\/([^/]+)(?:\/documents(?:\/([^/]+)(?:\/(parse|pages|download))?)?)?$/);
  if(!match){send(res,404,{detail:"Workspace not found"});return;}
  const [,wid,did,action]=match;
  const workspace=spaces.find(s=>s.id===wid);
  if(!workspace){send(res,404,{detail:"Workspace not found"});return;}
  if(!path.includes("/documents")){send(res,200,{...workspace,effective_role:role});return;}
  if(!did){
    if(req.method==="POST"){
      if(role==="viewer"){send(res,403,{detail:"Insufficient workspace permissions"});return;}
      const data=(await body(req)).toString("utf8");
      const name=(data.match(/filename="([^"]+)"/)||[])[1]||"uploaded.pdf";
      if(name.includes("duplicate")){send(res,409,{detail:"Document already exists"});return;}
      if(name.includes("oversize")){send(res,413,{detail:"Upload limit exceeded"});return;}
      const row={...papers[1],id:"dddddddd-dddd-4ddd-8ddd-"+String(++counter).padStart(12,"0"),workspace_id:wid,original_filename:name,status:"pending",page_count:null,has_text:null,text_outcome:"unavailable",error_code:null};
      papers.unshift(row);send(res,201,row);return;
    }
    if(settings.listError){send(res,settings.listError,{detail:"Synthetic unavailable"});return;}
    if(wid===A&&settings.delayA)await new Promise(r=>setTimeout(r,settings.delayA));
    const all=papers.filter(p=>p.workspace_id===wid),offset=Number(url.searchParams.get("offset")||0),limit=Number(url.searchParams.get("limit")||10);
    const response={items:all.slice(offset,offset+limit),total:all.length,offset,limit,has_more:offset+limit<all.length};
    if(wid===A&&offset===0&&settings.holdAOffsetZero)await new Promise(resolve=>heldLists.add(resolve));
    send(res,200,response);return;
  }
  const paper=papers.find(p=>p.id===did&&p.workspace_id===wid);
  if(!paper){send(res,404,{detail:"Workspace not found"});return;}
  if(req.method==="DELETE"){
    if(!["owner","admin"].includes(role)){send(res,403,{detail:"Insufficient workspace permissions"});return;}
    papers=papers.filter(p=>p!==paper);send(res,204);return;
  }
  if(action==="parse"){
    if(role==="viewer"){send(res,403,{detail:"Insufficient workspace permissions"});return;}
    paper.status="ready";paper.page_count=3;paper.has_text=true;paper.parser_version="pypdf-7.2.0/text-v1";paper.error_code=null;paper.text_outcome="extracted";paper.ocr_recommended=false;
    send(res,200,paper);return;
  }
  if(action==="pages"){
    const rows=[{page_number:1,text:paper.ocr_recommended?"":"这是第一物理页的合成文本。\n<script>window.__paperXss=true</script>"},{page_number:2,text:""},{page_number:3,text:paper.ocr_recommended?"":"最后一物理页，页码没有前移。"}];
    const after=Number(url.searchParams.get("after_page")||0),limit=Number(url.searchParams.get("limit")||1),items=rows.filter(p=>p.page_number>after).slice(0,limit);
    send(res,200,{...paper,pages:items,next_page:items.at(-1)?.page_number<3?items.at(-1).page_number:null,after_page:after,limit});return;
  }
  if(action==="download"){res.writeHead(200,{"Content-Type":"application/pdf","Content-Disposition":"attachment; filename=synthetic.pdf","Cache-Control":"private, no-store"});res.end(pdf);return;}
  send(res,200,paper);
});
server.listen(8766,"127.0.0.1",()=>console.log("TEST ONLY synthetic API listening on 127.0.0.1:8766"));
