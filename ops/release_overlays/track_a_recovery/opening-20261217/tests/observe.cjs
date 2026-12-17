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
  const p=await ctx.newPage()
  let release,held=false
  const pending=new Promise(resolve=>{release=resolve})
  await ctx.route('**/*',async route=>{
    if(route.request().url().includes('/api/v4/workbench/stage?') && !held){held=true;await pending}
    return fetchLocal(route)
  })
  const asset=p.waitForResponse(r=>r.url().includes('/assets/opening-review-'))
  p.on('pageerror',e=>errors.push(String(e)));p.setDefaultTimeout(6500)
  const url=origin+'/?date=20261217&stage='
  await p.goto(url+'STAGE_0925',{waitUntil:'domcontentloaded'})
  const s=p.locator('.auction-review')
  await (await asset).finished()
  await p.waitForTimeout(275)
  assert(held);assert.equal(await s.count(),0)
  console.log(width,'pending API no review')
  release()
  await s.waitFor({state:'visible'})
  assert.equal(await s.locator('article').count(),10)
  assert((await s.innerText()).includes('睿能科技') && (await s.innerText()).includes('正式选股未完成'))
  await s.locator('summary').click()
  assert((await s.innerText()).includes('3ae673a6'))
  await s.locator('summary').click()
  await s.evaluate(e=>e.scrollIntoView({block:'start'}))
  await p.screenshot({path:process.env.RUN+'/evidence/view-'+width+'.png'})
  console.log(width,'10 observations, expanded SHA OK',await s.evaluate(e=>[e.scrollWidth,e.clientWidth]))
  await p.goto(url+'STAGE_0930_0935',{waitUntil:'networkidle'})
  assert.equal(await s.count(),0)
  assert((await p.locator('body').innerText()).includes('09:35'))
  await p.goto(origin+'/?date=20261216&stage=STAGE_0925',{waitUntil:'networkidle'})
  assert.equal(await s.count(),0)
  await ctx.close()
 }
 console.log('no crossover',errors,external)
 assert.deepEqual(errors,[]);assert.deepEqual(external,[])
 }finally{await b.close()}
})().catch(e=>{console.error(e,errors,hits.slice(-6));process.exitCode=1})
