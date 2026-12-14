'use strict';
// W7-R10: WebKit, 1560x1040, one ephemeral context. No Chrome or persistent profile.
const fs = require('node:fs');
const path = require('node:path');
const {webkit} = require('playwright');
const {PNG} = require(path.join(process.env.NODE_PATH,'playwright-core/lib/utilsBundle.js'));
const origin = 'http://127.0.0.1:18874';
const routes = {
  pool:'stage&stage=STAGE_0930_0935', board:'a-top200', buckets:'cross-line'
};
function quality({width:w,height:h,data:p}) {
  let dark=0, bright=0, edges=0;
  const tones = new Set();
  for (let i=0;i<w*h;i++) {
    const j=i*4, l=Math.floor((p[j]+p[j+1]+p[j+2])/3);
    tones.add(l);
    if(l<105) dark++;
    if(l>180) bright++;
    if(i%w && Math.abs(p[j]-p[j-4])>60) edges++;
  }
  return {width:w,height:h,tones:tones.size,dark,bright,edges,
    pass:w>=1280 && h>=800 && tones.size>60 && dark>3000 && bright>3000 && edges>2000};
}
function allowed(method,url) {
  const u=new URL(url);
  if(method!=='GET'||u.origin!==origin||u.username||u.password||
      /hk|港股|holdings|account|portfolio|orders|token|password|cookie/i.test(decodeURIComponent(u.search))) return false;
  return ['/api/v4/readonly/cross-line-board','/api/v4/research/a-share/top200-hit'].includes(u.pathname) ||
    /^\/api\/v4\/research\/workbench\/days\/\d{4}-\d{2}-\d{2}\/events$/.test(u.pathname) || u.pathname==='/' || /^\/assets\/[\w.-]+\.(js|css|svg|png|woff2?)$/.test(u.pathname) ||
    /^\/api\/v4\/(?:preselection-pools|research\/a-share\/top200-hub|runtime-graph\/frontend-build|workbench\/stage(?:-batch)?|tasks\/status|research\/a-share\/cross-line(?:-board)?)$/.test(u.pathname) ||
    ['/api/v1/runs/date-list','/healthz','/favicon.ico'].includes(u.pathname);
}
async function snap(input) {
  const {day,kind,slot,summary}=input;
  const key=day.replaceAll('-','');
  const browser=await webkit.launch({headless:true,timeout:12000});
  try {
    const ctx=await browser.newContext({viewport:{width:1560,height:1040},timezoneId:'Asia/Shanghai',
      locale:'zh-CN',serviceWorkers:'block',acceptDownloads:false});
    const blocked=new Set(), api=new Map();
    await ctx.routeWebSocket('**/*',s=>s.close());
    await ctx.route('**/*',async r=>{
      const q=r.request(), u=new URL(q.url());
      if(!allowed(q.method(),q.url())) {
        blocked.add(u.origin===origin?u.pathname.slice(0,95):'external');
        return r.abort();
      }
      try {
        const a=await r.fetch({maxRedirects:0,timeout:6500});
        if(a.status()>=300&&a.status()<400) return r.abort();
        if(u.pathname.startsWith('/api/')) api.set(u.pathname,{http:a.status(),date:u.searchParams.get('date')});
        if(u.pathname==='/api/v4/readonly/cross-line-board') {
          const obj=await a.json(), stamp=obj.trade_date;
          api.set(u.pathname,{http:a.status(),date:/^\d{4}-\d{2}-\d{2}$/.test(stamp)?stamp:null});
        }
        return r.fulfill({response:a});
      } catch {return r.abort();}
    });
    const page=await ctx.newPage();
    page.setDefaultTimeout(8000);
    const target=origin+'/?date='+key+'&view='+routes[kind];
    const res=await page.goto(target,{waitUntil:'domcontentloaded',timeout:14000});
    if(!res.ok()||page.url().split('?')[0]!==origin+'/') throw Error('PAGE_URL');
    await page.waitForLoadState('networkidle',{timeout:5000}).catch(()=>{});
    if(kind==='board' && slot!=='1805') {
      const label=slot==='0932'?'策略结果':'运行节点';
      await page.locator('.hub-tabs').getByRole('button',{name:label,exact:true}).click();
    }
    const anchor={pool:'#unifiedPreselectPanel',board:'body',buckets:'body'}[kind];
    const panel=page.locator(anchor);
    await panel.waitFor({state:'visible'});
    if(kind==='pool') await panel.evaluate(e=>e.scrollIntoView({block:'start'}));
    if(kind==='buckets') await page.getByRole('heading',{name:/资金生态分桶/}).first().evaluate(e=>e.scrollIntoView());
    if(kind==='board' && slot==='1136') {
      const node=page.getByText(/午盘|SOP[- ]?4|同分钟/).first();
      if(await node.isVisible()) await node.evaluate(e=>e.scrollIntoView({block:'center'}));
    }
    await page.waitForTimeout(360);
    const content=(await panel.innerText()).trim();
    const title={pool:/预选池/,board:/Top ?200|9A|竞价/i,buckets:/资金生态分桶/}[kind];
    if(!title.test(content)||content.length<25) throw Error('SURFACE_MISMATCH');
    const mask=page.getByText(/\/Users\/|\b\d{5}\.HK\b|HK\.\d{5}|港股独立|港股通预选/);
    const masks=[mask,page.locator('tr').filter({hasText:/HKC|港股独立/})];
    if(kind==='pool') {
      const columns=panel.locator('.market-column');
      const a=columns.filter({has:page.locator('h3').filter({hasText:/^A股所有预选池汇总/})});
      if(await a.count()!==1 || await columns.count()<2) throw Error('POOL_PARTITION');
      masks.push(columns.filter({hasNot:page.locator('h3').filter({hasText:/^A股所有预选池汇总/})}),
        panel.getByText(/港股通|导出港股/));
    }
    const visible=await page.evaluate(()=>Array.from(document.querySelectorAll('body *')).filter(e=>{
      const r=e.getBoundingClientRect(); return r.width&&r.height&&r.top<innerHeight&&r.bottom>0;
    }).flatMap(e=>Array.from(e.childNodes).filter(n=>n.nodeType===3).map(n=>n.textContent)).join(' '));
    if(/Bearer |ya29\.|账号密码|凭证密钥|持仓明细|[\w.+-]+@[\w.-]+\.[a-z]{2,}/i.test(visible)) throw Error('UNSAFE_VISIBLE');
    const raw=await page.screenshot({animations:'disabled',mask:masks,maskColor:'#dce4ea',timeout:9000});
    const image=quality(PNG.sync.read(raw));
    const pattern=new RegExp(day.split('-').join('[-年/月. ]*'));
    const data=[...api].find(([k])=>k.endsWith(kind==='pool'?'/preselection-pools':kind==='buckets'?'/cross-line-board':'/top200-hub'));
    const markers={ '0836':/排雷|风险过滤/, '0846':/禁发|FAIL_CLOSED_NO_PUBLISH/, '0932':/竞价|撮合/,
       '1136':/量比|同分钟/, '1525':/资金生态分桶/, '1805':/次日|次交易日/ };
    const meta={masked:await mask.count(),slot,kind,http:res.status(),image,source:target,dateVisible:pattern.test(content),
      expectedSection:markers[slot].test(visible),loadError:/Load failed|加载失败|网络错误|请求失败|Internal Server Error/i.test(visible),empty:/暂无|未生成|未就绪|未落盘|无可用|未发布|缺失|读取失败|请求失败|CANNOT_CONFIRM|MISSING|UNAVAILABLE/i.test(visible),
      api:data?.[1]||null,blockedCount:blocked.size};
    meta.dateBound=meta.dateVisible && meta.api?.http===200 && meta.api.date===(kind==='pool'?key:day);
    if (!meta.dateBound) {
      meta.localOnly=input.file;
      if(summary) summary.rows.unshift(['日期未绑定 · 原图仅留本机','目标 '+day+'，页面接口 '+(meta.api?.date||'未知')+'，禁止沿用旧数据']);
    }
    if(!image.pass) throw Error('PIXEL_QUALITY');
    fs.writeFileSync(input.file,raw,{flag:'wx'});
    if(summary) {
      // W7-style local evidence sheet, separately labelled, never substituted for a live page.
      const sheet=await ctx.newPage();
      await sheet.setContent('<html lang="zh"><meta charset="utf-8"><style>body{background:#eff4f6;color:#102f44;font:27px system-ui;margin:0}header{background:#112d41;color:white;padding:42px 72px;border-left:16px solid #41daba}h1{font-size:48px;margin:20px 0}main{margin:42px 70px}section{background:white;padding:25px 28px;margin:18px 0;border-left:8px solid #c98419}small{display:block;margin-top:16px;color:#4a6274;font-size:22px}</style><header>TOP200　/　只读证据摘要　/　非业务页面<h1></h1><time></time></header><main></main></html>');
      await sheet.evaluate(s=>{
        document.querySelector('h1').textContent=s.title;
        document.querySelector('time').textContent=s.when;
        for(const [a,b] of s.rows) {
          const row=document.createElement('section'), detail=document.createElement('small');
          row.textContent=a; detail.textContent=b;row.append(detail);document.querySelector('main').append(row);
        }
      },summary);
      const bytes=await sheet.screenshot();
      meta.summary=quality(PNG.sync.read(bytes));
      if(!meta.summary.pass) throw Error('SUMMARY_PIXELS');
      fs.writeFileSync(input.extra,bytes,{flag:'wx'});
    }
    console.log(JSON.stringify(meta));
  } finally {await browser.close();}
}
module.exports={quality,allowed};
if(require.main===module) snap(JSON.parse(fs.readFileSync(0,'utf8'))).catch(e=>{
  console.error(String(e.message).split('\n')[0].slice(0,140));process.exitCode=2;
});
