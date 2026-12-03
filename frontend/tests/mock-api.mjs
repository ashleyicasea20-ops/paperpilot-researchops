// TEST ONLY. Loopback-only synthetic API. Never imported by production code.
import http from "node:http";
const A="11111111-1111-4111-8111-111111111111", B="22222222-2222-4222-8222-222222222222";
const ids=["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1","aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2","aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3","aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa4"];
let papers,spaces,settings,counter;
const heldLists=new Set();
const pdf=Buffer.from("%PDF-1.7\n% synthetic browser fixture only\n%%EOF");
function reset(){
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
  res.setHeader("Access-Control-Allow-Methods","GET,POST,DELETE,OPTIONS");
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
  if(path==="/api/v1/health"){send(res,200,{status:"ok",service:"paperpilot-api",version:"test-only"});return;}
  if(path==="/api/v1/auth/login"){
    const data=JSON.parse((await body(req)).toString());
    if(data.password!=="Synthetic-Only"){send(res,401,{detail:"Invalid credentials"});return;}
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
    const items=(settings.empty?[]:spaces).map(s=>({...s,effective_role:role}));
    send(res,200,{items,total:items.length,limit:100,offset:0});return;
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
