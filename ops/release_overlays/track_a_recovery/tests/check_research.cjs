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
 const b=await webkit.launch({headless:true})
 try{
 for (const [width,height] of [[887,874],[390,844]]){
  const cfg={serviceWorkers:'block',viewport:{width,height},locale:'zh-CN',timezoneId:'Asia/Shanghai'}
  const c=await b.newContext(cfg);await c.route('**/*',fetchLocal)
  const p=await c.newPage();observe(p)
  await p.goto(origin+'/?date=20261214&view=research',{waitUntil:'networkidle'})
  await p.getByRole('button',{name:'按需打开完整研报决策台'}).click()
  const pane=p.locator('.hourly-context-pane')
  await pane.getByText('307',{exact:true}).waitFor({timeout:14000})
  const quality=pane.getByText('股票池',{exact:true}).first()
  await quality.scrollIntoViewIfNeeded()
  await quality.locator('../..').screenshot({path:process.env.RUN+'/quality-'+width+'.png',timeout:14000})
  const text=await pane.innerText()
  assert(/证据行\s*484/.test(text)&&/股票池\s*307/.test(text)&&!text.includes('无时间线事件'))
  assert((await pane.locator('.hourly-source-panel').first().locator('.hourly-quality-row').count())>0)
  const links=hits.filter(h=>h.startsWith('/api/v4/research/lane?'))
  console.log('verified',width,'timeline and 484 / 307',links.at(-1)?.slice(0,49))
  await c.close()
 }
 assert(!errors.length,JSON.stringify(errors).slice(0,250))
 assert(!external.length)
 } finally {await b.close()}
})().catch(err=>{console.error(err);process.exitCode=1})
