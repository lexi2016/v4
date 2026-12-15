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
 for (const [width,height] of [[887,874],[390,844]]){
  const cfg={serviceWorkers:'block',viewport:{width,height},locale:'zh-CN',timezoneId:'Asia/Shanghai'}
  const c=await b.newContext(cfg);await c.route('**/*',fetchLocal)
  const p=await c.newPage();observe(p)
  await p.goto(origin+'/?date=20261214&view=research',{waitUntil:'networkidle'})
  await p.getByRole('link',{name:'数据面板',exact:true}).click()
  const panel=p.locator('#pairCoverage')
  await panel.getByText(/选股 5572/).waitFor({timeout:10000})
  assert.equal(await p.locator('#researchCalendar').inputValue(),'2026-12-14')
  await panel.locator('summary').click()
  assert((await panel.innerText()).includes('cc29139d11d7'))
  await p.screenshot({path:process.env.RUN+'/evidence/coverage-'+width+'.png'})
  console.log(width,p.url(),(await panel.innerText()).slice(0,120))
  await p.locator('#researchCalendar').fill('2026-12-15')
  await p.locator('#researchCalendar').dispatchEvent('change')
  await p.waitForFunction(()=>document.querySelector('#pairCoverage').innerText.includes('2026-12-15 · A 股复权覆盖待核'),null,{timeout:6000})
  assert(!(await panel.innerText()).includes('5572'))
  console.log('missing next date verified',width); await c.close()
 }
 assert(!errors.length,JSON.stringify(errors).slice(0,250))
 assert(!external.length)
 } finally {await b.close();for(const req of opened)req.destroy()}
})().catch(err=>{console.error(err);process.exitCode=1})
