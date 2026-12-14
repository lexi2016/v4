const {webkit}=require(process.env.PW),http=require('http'),fs=require('fs'),assert=require('node:assert/strict')
const origin='http://127.0.0.1:18874', sock=process.env.SOCKET;
const errors=[],hits=[],failed=[],external=[]
function fetchLocal(r) {
 const u=new URL(r.request().url())
 if(u.origin!==origin || r.request().method()!=='GET'){external.push(u.pathname);return r.abort()}
 hits.push(u.pathname+u.search)
 if (!sock)return r.continue()
 return new Promise((ok,bad)=>http.get({socketPath:sock,path:u.pathname+u.search,headers:{host:u.host,'accept-encoding':'identity'}},res=>{
 const chunks=[];res.on('data',d=>chunks.push(d));res.on('end',()=>{
 if(res.statusCode===307){
   const to=new URL(res.headers.location,origin)
   if(to.origin!==origin||u.pathname!=='/research-panel/'&&u.pathname!=='/research-panel'&&u.pathname!=='/research-panel/index.html')return bad(Error('unexpected redirect '+to.pathname))
   const html='<meta charset="utf-8"><script>location.replace('+JSON.stringify(to.pathname+to.search).replaceAll('<','\\u003c')+')</script>'
   r.fulfill({contentType:'text/html',body:html}).then(ok,bad);return
 }
 let headers={...res.headers};for(let h of ['transfer-encoding','connection','content-length'])delete headers[h]
 r.fulfill({status:res.statusCode,headers,body:Buffer.concat(chunks)}).then(ok,bad)
 })}).on('error',bad))
}
function observe(p){p.setDefaultTimeout(5500);p.on('pageerror',e=>errors.push(String(e)));p.on('console',m=>{if(m.type()==='error')errors.push(m.text().slice(0,160))});p.on('response',r=>{if(r.status()>=400)failed.push([r.url().slice(22),r.status()])})}
;(async()=>{
 assert(sock)
 const b=await webkit.launch({headless:true})
 try{
  const c=await b.newContext({viewport:{width:887,height:874},serviceWorkers:'block'})
  await c.route('**/*',fetchLocal)
  const p=await c.newPage();observe(p)
  await p.goto(origin+'/daily-research-command/?date=20261214',{waitUntil:'networkidle'})
  const closed=await p.locator('body').innerText()
  const d=p.locator('.daily-research-command__page > details.q-details')
  await d.locator('summary').click()
  const visible=await d.innerText()
  const found=Object.fromEntries(['REGISTRY_MISSING','BOUND_RESEARCH_DAY_ARCHIVE_UNAVAILABLE','production_allowed','orders_sent','20261214'].map(k=>[k,visible.includes(k)]))
  const result={found,leaked_when_closed:/REGISTRY_MISSING|BOUND_RESEARCH_DAY_ARCHIVE_UNAVAILABLE|production_allowed/.test(closed),errors,failed,external}
  console.log(result)
  fs.writeFileSync('evidence/diagnostic.json',JSON.stringify(result,null,2))
  assert(!result.leaked_when_closed&&Object.values(found).every(Boolean)&&![...errors,...failed,...external].length)
  await c.close()
 }finally{await b.close()}
})().catch(e=>{console.error(e.message);process.exit(1)})
