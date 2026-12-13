const {webkit}=require(process.env.PW),http=require('http'),origin='http://127.0.0.1:18874',sock=process.argv[2];
(async()=>{const b=await webkit.launch({headless:true}),ctx=await b.newContext({serviceWorkers:'block'}),errors=[];
try{
await ctx.route('**/*',async r=>{const u=new URL(r.request().url());
if(u.origin!==origin||r.request().method()!=='GET'){errors.push(['blocked',u.pathname]);return r.abort()}
if(!sock)return r.continue();
await new Promise((ok,bad)=>http.get({socketPath:sock,path:u.pathname+u.search,headers:{host:u.host}},res=>{let a=[];res.on('data',d=>a.push(d));res.on('end',()=>{let headers={...res.headers};for(let h of ['transfer-encoding','connection','content-length'])delete headers[h];r.fulfill({status:res.statusCode,headers,body:Buffer.concat(a)}).then(ok,bad)})}).on('error',bad))
});
const p=await ctx.newPage();p.setDefaultTimeout(9000);
p.on('pageerror',e=>errors.push(e.message));p.on('console',m=>{if(m.type()==='error')errors.push(m.text().slice(0,100))})
let hits=0;p.on('request',r=>{if(r.url().includes('/workbench/days/'))hits++});
async function go(path){await p.goto(origin+path,{waitUntil:'networkidle'});return p.locator('body').innerText()}
const shot=x=>p.screenshot({path:__dirname+'/evidence/'+(sock?'candidate':'live')+'-'+x+'.png'})
const check=(ok,name)=>{if(!ok)throw Error(name);console.log('PASS',name)}
p.on('response',r=>{if(r.status()>=500)errors.push([r.status(),r.url().split('?')[0]])})
await go('/?date=20261214&view=stage')
await p.locator('#b160PreselectGroup').waitFor({state:'visible'})
const a=p.locator('#b160PreselectGroup'),o=p.locator('#old28PreselectGroup')
const rows=await a.locator('tbody tr').allInnerTexts()
console.log(JSON.stringify(rows))
check(rows.length===5&&['300745.SZ 欣锐科技','603933.SH 睿能科技','603048.SH 浙江黎明','605580.SH 恒盛能源','603331.SH 百达精工'].every((x,i)=>x.split(' ').every(y=>rows[i].includes(y))),'5 names')
check((await o.innerText()).includes('BLOCKED_NON_R1')&&(await o.innerText()).includes('0 只'),'OLD28_R1 0')
check((await p.locator('#aPreselectGroup tbody tr').count())===5,'union')
for (const [el,key] of [[a,'B1'],[o,'OLD28'],[p.locator('#aPreselectGroup'),'union']]) {
 await el.scrollIntoViewIfNeeded()
 await el.screenshot({path:__dirname+'/evidence/ui/'+(sock?'test2-':'live-')+key+'.png'})
}
await go('/?date=20261211&view=sop')
const next=p.getByRole('button',{name:/查看次日预选池/})
check((await next.innerText()).includes('2026-12-15'),'next trading date on Dec 14')
await next.click()
await p.waitForURL(/date=20261215/)
await p.waitForLoadState('networkidle')
check((await p.getByTestId('selected-date-context').innerText()).includes('2026-12-15')
 && await a.count()===0 && await o.count()===0,'next-day no cross date')
await p.getByLabel('交易日（日历选择）').fill('2026-12-14')
await p.waitForURL(/date=20261214/)
await a.waitFor({state:'visible'})
check((await a.innerText()).includes('欣锐科技') && await a.locator('tbody tr').count()===5
 && (await o.innerText()).includes('BLOCKED_NON_R1'),'date picker Dec 14')
await go('/?date=20261211&view=stage')
check(await p.locator('#b160PreselectGroup').count()===0,'no cross date')
console.log(JSON.stringify({errors})); if(errors.length)throw Error('WebKit errors')
}finally{await ctx.close();await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
