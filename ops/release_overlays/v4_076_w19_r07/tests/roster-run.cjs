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
 const b=await webkit.launch({headless:true}),log=fs.openSync('evidence/roster.jsonl','wx')
 try{
 const urls=['extended98','webkit_v45'].flatMap(k=>fs.readFileSync(process.env.PRE+'/evidence/'+k+'.jsonl','utf8').trim().split('\n').map(line=>JSON.parse(line).path))
 assert.equal(urls.length,115)
 const c=await b.newContext({serviceWorkers:'block',viewport:{width:1360,height:950},locale:'zh-CN',timezoneId:'Asia/Shanghai'})
 await c.route('**/*',fetchLocal)
 for(const [i,path] of urls.entries()){
  assert(path.startsWith('/')&&!path.startsWith('//')&&!path.includes('8873')&&!path.includes('://'))
  const p=await c.newPage();observe(p)
  const n=errors.length,m=failed.length,f=external.length
  let r=await p.goto(origin+path,{waitUntil:'networkidle',timeout:28000});await p.waitForLoadState('networkidle')
  const body=await p.locator('body').innerText()
  const row={id:i,path,status:r.status(),len:body.length,errors:errors.slice(n),failed:failed.slice(m),blocked:external.slice(f),untranslated:Array.from(new Set(body.match(/\b[A-Z]{2,}_[A-Z0-9_]+\b/g))).slice(0,35)}
  fs.writeSync(log,JSON.stringify(row)+'\n')
  if(i<29){fs.writeFileSync('evidence/r'+i+'.txt',body);await p.screenshot({path:'evidence/r'+i+'.jpg',quality:68})}
  await p.close()
 }
 await c.close()
 }finally{await b.close();console.log('roster',hits.length,errors.length,failed.length,external.length)}
 assert.deepEqual(errors,[]);assert.deepEqual(failed,[]);assert.deepEqual(external,[])
})().then(()=>process.exit(0)).catch(e=>{console.error(String(e).slice(0,560));process.exit(1)})
