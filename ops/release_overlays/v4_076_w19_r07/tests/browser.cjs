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
  const goto=async path=>{await p.goto(origin+path,{waitUntil:'networkidle'})}
  const shoot=async name=>{
   const text=await p.locator('body').innerText()
   fs.writeFileSync('evidence/'+name+width+'.txt',text)
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);console.log(name,width,'overflow',await p.evaluate(()=>[document.documentElement.scrollWidth,innerWidth]),'raw',Array.from(new Set(text.match(/[A-Z_]{4,}/g))).slice(0,22))
   await p.screenshot({path:'evidence/'+name+width+'.png'})
   const snap=await p.evaluate(()=>{
    const html=document.documentElement.cloneNode(true)
    html.querySelectorAll('script,link,iframe,img,source,video,style,noscript').forEach(x=>x.remove())
    const style=document.createElement('style')
    style.textContent=Array.from(document.styleSheets,x=>Array.from(x.cssRules,y=>y.cssText).join('\n')).join('\n')
    html.querySelector('head').appendChild(style)
    return '<!DOCTYPE html>'+html.outerHTML
   })
   const offline=await b.newContext({...cfg,offline:true})
   let requests=0;await offline.route('**/*',r=>{requests++;return r.abort()})
   const q=await offline.newPage();observe(q);q.on('request',()=>requests++)
   await q.setContent(snap);await q.waitForTimeout(70)
   assert.equal(requests,0)
   await q.screenshot({path:'evidence/offline-'+name+width+'.png'})
   await offline.close()
  }
  await goto('/?date=20261214')
  assert.equal(await p.locator('.q-nav > button').count(),4)
  assert.match(await p.locator('.q-nav details a').last().textContent(),/8910/)
  await shoot('stage');await click('D-1 预选池');await click('双核预选')
  await p.waitForTimeout(370);await shoot('dual')
  await click('Top200 选股卡')
  await p.locator('.q-eligible tbody tr').first().waitFor()
  await p.locator('#unifiedPreselectPanel').evaluate(el=>el.scrollIntoView())
  await p.waitForTimeout(500);await shoot('card')
  const count=async n=>assert.equal(await p.locator('.q-eligible tbody tr').count(),n)
  await count(5);await click('A 组');await count(2);await click('B 组');await count(3);await click('等待回调');await count(9);await click('全部候选')
  await p.locator('.q-eligible tbody button').first().click();await p.waitForTimeout(240)
  assert.match(await p.locator('dialog').innerText(),/本卡未提供判定/);await shoot('drawer')
  await p.keyboard.press('Escape');await p.locator('.q-held summary').click()
  await click('待核');await click('下一页');assert.equal(await p.locator('.q-held tbody tr').count(),5)
  await click('研究看板');await p.waitForLoadState('networkidle');await p.waitForTimeout(650);await shoot('board')
  await goto('/daily-research-command/?date=20261214');await shoot('daily')
  await goto('/?date=20261211&view=research')
  await p.locator('.sem article').first().waitFor()
  await shoot('unique')
  assert.match(await p.locator('.sem-info').innerText(),/5,281/)
  await click('题材聚类');await p.locator('.sem article').first().waitFor()
  await shoot('topics')
  await p.locator('.sem article button').first().click()
  await p.locator('.sem article').first().waitFor()
  await p.locator('.sem article button').first().click()
  await p.getByText('原始出处',{exact:true}).waitFor()
  await shoot('sources')
  await p.getByRole('searchbox',{name:'搜索研报'}).fill('光模块扩产的主要原因')
  await click('语义搜索')
  await p.locator('.sem article').first().waitFor();await shoot('semantic')
  assert.equal(await p.locator('.sem article').count(),20)
  await click('港股研报')
  await p.locator('.sem article').first().waitFor()
  assert.match(await p.locator('.sem-info').innerText(),/^8 条证据/)
  assert.equal(await p.getByRole('searchbox',{name:'搜索研报'}).inputValue(),'')
  await p.getByRole('searchbox',{name:'搜索研报'}).fill('电影票房')
  await click('语义搜索')
  await p.locator('.sem article').first().waitFor();await shoot('hongkong')
  assert.equal(await p.locator('.sem article').count(),1)
  await click('固定批次原文');await p.locator('.q-report').first().waitFor();await shoot('report')
  if(!await p.locator('.q-report').count())console.log('REPORT MISSING',hits.slice(-6))
  else{
   await click('查看原文证据');await p.locator('.q-report aside').waitFor()
   await click('下一页');await p.locator('.q-report').first().waitFor()
  }
  await c.close()
 }
 }finally{await b.close();fs.writeFileSync('evidence/check.json',JSON.stringify({errors,hits,failed,external}));console.log('status',hits.length,errors.slice(0,4),failed.slice(0,4),external)}
 assert.deepEqual(errors,[]);assert.deepEqual(failed,[]);assert.deepEqual(external,[])
})().then(()=>process.exit(0)).catch(e=>{console.error(String(e).slice(0,900));process.exit(1)})
