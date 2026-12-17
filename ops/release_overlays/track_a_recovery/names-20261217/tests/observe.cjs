const {webkit}=require(process.env.PW),http=require('http'),fs=require('fs'),assert=require('node:assert/strict')
const origin='http://127.0.0.1:18874', sock=process.env.SOCKET;
const opened=new Set(); const errors=[],hits=[],failed=[],external=[]
function fetchLocal(r) {
 const u=new URL(r.request().url())
 if(u.origin!==origin || r.request().method()!=='GET'){external.push(u.pathname);return r.abort()}
 hits.push(u.pathname+u.search)
 if (!sock)return r.continue()
 return new Promise((ok,bad)=>{const req=http.get({socketPath:sock,path:u.pathname+u.search,headers:{host:u.host,'accept-encoding':'identity'}},res=>{
 const chunks=[];res.on('data',d=>chunks.push(d));res.on('end',()=>{
 if(res.statusCode===307){
   const to=new URL(res.headers.location,origin)
   if(to.origin!==origin||u.pathname!=='/research-panel/'&&u.pathname!=='/research-panel'&&u.pathname!=='/research-panel/index.html')return bad(Error('unexpected redirect '+to.pathname))
   const html='<meta charset="utf-8"><script>location.replace('+JSON.stringify(to.pathname+to.search).replaceAll('<','\\u003c')+')</script>'
   r.fulfill({contentType:'text/html',body:html}).then(ok,bad);return
 }
 let headers={...res.headers};for(let h of ['transfer-encoding','connection','content-length'])delete headers[h]
 r.fulfill({status:res.statusCode,headers,body:Buffer.concat(chunks)}).then(ok,bad)
 })}).on('error',bad); opened.add(req);req.on('close',()=>opened.delete(req))})
}
function observe(p){p.setDefaultTimeout(5500);p.on('pageerror',e=>errors.push(String(e)));p.on('console',m=>{if(m.type()==='error')errors.push(m.text().slice(0,160))});p.on('response',r=>{if(r.status()>=400)failed.push([r.url().slice(22),r.status()])})}
;(async()=>{
 const b=await webkit.launch({headless:true})
 try{
 for(const width of [1086,390]){
  const ctx=await b.newContext({serviceWorkers:'block',viewport:{width,height:910}})
  const p=await ctx.newPage();await ctx.route('**/*',fetchLocal)
  p.on('pageerror',e=>errors.push(String(e)));p.setDefaultTimeout(5500)
  const url=origin+'/?date=20261217&stage=STAGE_'
  for(const stage of ['0930_0935','0935_0940','0940_0945']){
   await p.goto(url+stage,{waitUntil:'networkidle'})
   const s=p.locator('section[aria-label="A股候选"] article .candidate-head button')
   await s.first().waitFor({state:'visible'})
   const names=await s.allTextContents()
   console.log(width,stage,names.length,names.slice(0,3))
   assert.equal(names.length,10);assert(names.every(n=>n.trim() && !n.includes('待核') && /[一-龥]/.test(n)))
   if(stage==='0930_0935'){
    assert(names[0].startsWith('光洋股份')&&names[1].startsWith('英集芯')&&names[2].startsWith('亿嘉和'))
    await s.first().evaluate(e=>e.scrollIntoView({block:'center'}))
    await p.screenshot({path:process.env.RUN+'/evidence/names-'+width+'.png'})
    await s.first().click()
    assert((await p.locator('body').innerText()).includes('光洋股份'))
   }
  }
  await p.goto(url+'0925',{waitUntil:'networkidle'})
  assert.equal(await p.locator('.auction-review article').count(),10)
  await ctx.close()
 }
 console.log('all named, opening preserved',errors,external)
 assert.deepEqual(errors,[]);assert.deepEqual(external,[])
 }finally{await b.close()}
})().catch(e=>{console.error(e,errors,hits.slice(-5));process.exitCode=1})
