const {webkit}=require(process.env.PW),assert=require('node:assert/strict')
;(async()=>{
 const browser=await webkit.launch({headless:true})
 try{
 const ctx=await browser.newContext({viewport:{width:1140,height:900},locale:'zh-CN',timezoneId:'Asia/Shanghai',serviceWorkers:'block'})
 const origin='http://127.0.0.1:18874'
 await ctx.route('**/*',r=>new URL(r.request().url()).origin===origin&&r.request().method()==='GET'?r.continue():r.abort())
 const page=await ctx.newPage()
 page.setDefaultTimeout(6000)
 await page.goto(origin+'/?date=20261214',{waitUntil:'networkidle'})
 await page.getByRole("button",{name:"研究看板",exact:true}).click();await page.waitForTimeout(700)
 const b=page.getByText("研究数据",{exact:true})
 assert.equal(await b.count(),1)
 await b.first().click()
 await page.waitForLoadState('networkidle')
 await page.waitForTimeout(700)
 const day=page.locator("input[type=date]").first();console.log("date entry",await day.inputValue());await day.fill("2026-12-14");await day.press("Tab");await page.waitForTimeout(900)
 console.log(page.url(),(await page.locator('body').innerText()).slice(0,620))
 await page.screenshot({path:process.env.RUN+'/data-selected-1140.png'})
 assert.equal(await day.inputValue(),"2026-12-14")
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
