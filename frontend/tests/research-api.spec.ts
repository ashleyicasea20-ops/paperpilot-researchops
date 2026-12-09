import { test, expect } from "@playwright/test";
import { validateResearch, safeAnswer, researchError, type Answer } from "../src/app/lib/research-api";
import { ApiError, ApiClient } from "../src/app/lib/library-api";
test("research input boundaries preserve explicit scope",()=>{
 expect(validateResearch("中".repeat(682),20,null)).toBe("");expect(validateResearch("😀".repeat(512),1,[])).toBe("");
 for(const text of [""," ","中".repeat(683),"x\0y","\ud800"])expect(validateResearch(text,5,null)).not.toBe("");
 for(const k of [0,21,1.5,NaN])expect(validateResearch("q",k,null)).not.toBe("");expect(validateResearch("q",5,Array(33).fill("id"))).not.toBe("");
});
test("unmapped, duplicate and malformed citations never render as sources",()=>{
 const c={document_id:"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",chunk_id:"77777777-7777-4777-8777-777777777777",citation_id:"S1",page_number:1,start_offset:0,end_offset:3,text:"abc",chunk_result_version:"v",embedding_result_version:"e",ordinal:0,truncated:false,cosine_distance:0};
 const value:Answer={status:"answered",answer:"Fact [S1]",citations:[c]};expect(safeAnswer(value)).toBe(value);
 for(const v of [{...value,answer:"Fact [S99]"},{...value,citations:[c,c]},{...value,answer:"Fact [S1"},{...value,citations:[]},{...value,citations:[{...c,page_number:0}]}])expect(()=>safeAnswer(v)).toThrow(ApiError);
 expect(researchError(new ApiError(504))).toContain("timed out");expect(researchError(new TypeError("private network body"))).not.toContain("private network body");
});
test("client timeout is explicit and never automatically retries",async()=>{
 let calls=0;const transport=((_url:RequestInfo|URL,init?:RequestInit)=>{calls++;return new Promise<Response>((_resolve,reject)=>{init?.signal?.addEventListener("abort",()=>reject(new DOMException("abort","AbortError")));});}) as typeof fetch;
 const api=new ApiClient("synthetic",()=>{},transport);await expect(api.json("/qa",{timeoutMs:20})).rejects.toMatchObject({status:408});expect(calls).toBe(1);api.dispose();
});
