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
  const click=label=>p.getByRole('button',{name:label,exact:true}).first().click()
  const today=new Intl.DateTimeFormat('sv',{timeZone:'Asia/Shanghai'}).format(new Date()).replaceAll('-','')
  await p.goto(origin+'/?date=20261211&stage=STAGE_0925',{waitUntil:'networkidle'})
  await p.locator('[data-testid=go-today]').click();await p.waitForURL(new RegExp('date='+today))
  await p.waitForLoadState('networkidle');assert.equal(new URL(p.url()).searchParams.get('date'),today)
  await p.locator('.board-entry').click();await p.locator('main.cross .source').waitFor()
  assert.match(await p.locator('main.cross .source').innerText(),/825200bfdf9b/)
  assert.equal(await p.locator('[aria-label=整改任务] tbody tr').count(),10)
  await p.screenshot({path:process.env.RUN+'/board-'+width+'.png'})
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  await p.goto(origin+'/?date=20261214',{waitUntil:'networkidle'})
  await click('D-1 预选池');await click('Top200 选股卡')
  await p.locator('.q-held summary').waitFor()
  assert.match(await p.locator('.q-held summary').innerText(),/321.*29/)
  await p.goto(origin+'/?date=20261215',{waitUntil:'networkidle'})
  await click('D-1 预选池');await click('双核预选');await p.waitForTimeout(500)
  const badge=p.locator('[data-testid=d1-source]')
  const pub=(await (await p.request.get(origin+'/api/v4/preselection-pools?date=20261215&limit=200&offset=0')).json())
  assert.equal(pub.input_fingerprint,JSON.parse(fs.readFileSync(process.env.D+'/evidence/connect-observed.json')).d1)
  assert.match(pub.publication_id,/^[0-9a-f]{64}$/)
  assert.match(await badge.innerText(),new RegExp('2026-12-15.*A 股 37 只.*港股通 100 只.*'+pub.publication_id.slice(0,12)))
  await click('所有来源')
  assert.match(await p.locator('#selectorPreselectGroup .market-title').innerText(),/37/)
  assert.match(await p.locator('#hkPreselectGroup .market-title').innerText(),/100/)
  const row=p.locator('[data-testid=wechat-return]')
  await row.getByText(/A 股待二筛 3 只/).waitFor()
  const text=await row.innerText()
  for(const code of ['601633.SH','603166.SH','688795.SH'])assert(text.includes(code))
  assert(!text.includes('02333') && text.includes('20261214') && text.includes('20261215') && text.includes('不计入正式池'))
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  console.log('Verified 3 A-only research candidates, received date and exclusion notice.')
  console.log('WebKit',width,'today',today,'board 10 / card 321+29 / pools 37 100')
  await click('A 股模型观察')
  const f=p.locator('[data-testid=five-pools]')
  await f.getByText(/离线研究预览/).waitFor()
  const got=await f.innerText()
  for(const part of ['实际市况 R2','R1 未激活','观察 36 只','严格 XG 命中 0 只','航天发展A · 未计算','初筛 27 只','冻结 10 只','去重 56 只','53 只','S1 未核·隔离']) assert(got.includes(part),part)
  assert.equal(await f.locator('li').count(),56)
  assert.equal(await f.locator('li.risk').count(),3)
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  assert.equal(await f.locator('.lane-list button').count(),5)
  for(const [n,count] of [['B1-60',5],['OLD28',5],['真193',36],['航天发展A',0],['航天发展B',10]]){
   await f.locator('.lane-list button').filter({hasText:n}).click()
   assert.equal(await f.locator('article').count(),1)
   assert.equal(await f.locator('li').count(),count)
   assert((await f.locator('h4').innerText()).includes(n))
  }
  await f.getByText('显示全部五池').click()
  assert.equal(await f.locator('article').count(),5)
  await f.screenshot({path:process.env.RUN+'/five-'+width+'.png'})
  console.log('5-pool tab',width,'56 observations, ST 3, A unresolved, B 27/10, formal rows untouched')
  await c.close()
 }
 assert.deepEqual(external,[]);assert.deepEqual(errors,[]);assert.deepEqual(failed,[])
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
