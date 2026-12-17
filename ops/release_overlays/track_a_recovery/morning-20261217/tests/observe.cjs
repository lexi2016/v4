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
  const p=await ctx.newPage();await ctx.route('**/*',fetchLocal);
  p.on('pageerror',e=>errors.push(String(e)));p.setDefaultTimeout(4500)
  await p.goto(origin+'/research-panel/workbench.html?observation_date=2026-12-16',{waitUntil:'networkidle'})
  console.log(width,await p.locator('#researchDateStatus').innerText(),errors, hits.filter(a=>a.includes('numeric')).slice(-4))
  const obs=p.locator('#observationCandidates'),r=p.locator('#aRoster')
  assert((await r.innerText()).includes("367"))
  assert((await obs.innerText()).includes("444"))
  await obs.getByRole('button',{name:'下一页'}).click()
  assert((await obs.innerText()).includes("2 / 56"))
  await obs.locator('select').selectOption('v192')
  assert((await obs.innerText()).includes("36 只"))
  await obs.getByRole('button',{name:'下一页'}).click()
  await obs.locator('select').selectOption('all')
  await obs.locator('summary').click()
  await obs.scrollIntoViewIfNeeded()
  await p.screenshot({path:process.env.RUN+'/evidence/view-'+width+'.png'})
  await r.locator('input').fill('302132')
  assert((await r.innerText()).includes("中航成飞"))
  await p.locator('#researchCalendar').fill('2026-12-17')
  await p.locator('#researchCalendar').dispatchEvent('change')
  await p.waitForFunction(()=>document.querySelector('#observationCandidates')?.innerText.includes('420 只去重候选'))
  assert(!(await obs.innerText()).includes('444 只去重候选'))
  await ctx.close()
 }
 assert.equal(errors.length,0);assert.equal(external.length,0);console.log("PASS WebKit")
 }finally{await b.close();for(const req of opened)req.destroy()}
})().catch(e=>{console.error(e,errors);process.exitCode=1})
