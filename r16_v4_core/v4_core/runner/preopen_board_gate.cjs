const {createHash} = require('node:crypto');
const {createInterface} = require('node:readline');

const ORIGIN = 'http://127.0.0.1:18874';
const API = ORIGIN + '/api/v4';
const WORKBENCH = API + '/research/workbench';
const STAGE7 = 'a_d1_stage7_fenshi_review_pool';
const TIMEOUT = 4000;
const SHA = /^[a-f0-9]{64}$/;

function requireValue(condition, reason) {
  if (!condition) throw Error(reason);
}

function admitsReadOnlyRequest(url, method, origin) {
  if (method !== 'GET' && method !== 'HEAD') return false;
  try {
    const target = new URL(url);
    return target.origin === origin && !target.username && !target.password;
  } catch {
    return false;
  }
}

async function installReadOnlyRoutes(context, origin, forward) {
  await context.route('**/*', route => {
    const request = route.request();
    return admitsReadOnlyRequest(request.url(), request.method(), origin) ? forward(route, request) : route.abort();
  });
  await context.routeWebSocket('**/*', route => route.close());
}

function createPipeTransport(input=process.stdin, output=process.stdout) {
  const reader=createInterface({input});
  const replies=reader[Symbol.asyncIterator]();
  let queued=Promise.resolve();
  const read=(method,url)=>{
    const work=queued.then(async ()=>{
      output.write(JSON.stringify({type:'request',method,url})+'\n');
      const reply=await replies.next();
      if(reply.done)throw Error('BROKER_DISCONNECTED');
      return JSON.parse(reply.value);
    });
    queued=work.catch(()=>{});
    return work;
  };
  return {read, close(){reader.close();input.pause();}};
}

async function json(read, url) {
  const response=await read('GET', url);
  requireValue(response.ok&&response.status===200, response.reason??'OWNER_DATA_NOT_READY');
  return JSON.parse(Buffer.from(response.body_base64,'base64').toString('utf8'));
}

const versioned=(url,pin)=>url+(url.includes('?')?'&':'?')+new URLSearchParams({revision:pin});

async function measure(checks, name, run) {
  try {
    checks[name] = await run();
  } catch(error) {
    const reason = error.message.split('\n', 1)[0];
    checks[name] = {status:'BLOCKED', reason: /^[A-Z_]+$/.test(reason) ? reason : 'CHROME_CHECK_FAILED'};
  }
}

async function verifyChart(page, read, day, symbol) {
  const url=WORKBENCH+'/days/'+day.source_date+'/formula-daily-k/'+symbol;
  const value=await json(read,versioned(url,day.revision));
  const overlay = value.original_marks;
  requireValue(value.revision===day.revision && value.composite_publication_id===day.revision,
    'D35C_COMPOSITE_IDENTITY_UNBOUND');
  requireValue(value.source_date===day.source_date && value.observation_date===day.observation_date &&
    value.symbol===symbol && SHA.test(day.generation) && value.generation===day.generation &&
    overlay?.generation===day.generation && overlay.symbol===symbol &&
    ['READY','PARTIAL_WITH_UNKNOWN'].includes(overlay.status) && value.rows?.length>0 &&
    overlay.lines?.白线?.length===value.rows.length && overlay.lines?.黄线?.length===value.rows.length,
    'D35C_DATE_GENERATION_OR_LINES_UNBOUND');
  const canvas = page.locator('#formulaDailyChart canvas');
  const expected = new RegExp(symbol.replace('.', '\\.')+'.*'+day.source_date);
  await page.getByRole('img', {name:expected}).first().waitFor({timeout:TIMEOUT});
  await page.getByText(/原 V4 主图 · D35C/).first().waitFor({timeout:TIMEOUT});
  const paint = await canvas.evaluate(element => {
    const pixels = element.getContext('2d').getImageData(0,0,element.width,element.height).data;
    const counts = {white:0,yellow:0};
    for(let i=0;i<pixels.length;i+=4){
      if(pixels[i+3]<230)continue;
      const r=pixels[i],g=pixels[i+1],b=pixels[i+2];
      if(r>246 && g>246 && b>246)counts.white++;
      if(Math.abs(r-251)<10 && Math.abs(g-205)<10 && Math.abs(b-45)<10)counts.yellow++;
    }
    return counts;
  });
  requireValue(paint.white>10 && paint.yellow>10,'D35C_REAL_CANVAS_PAINT_MISSING');
  return {status:'PASS', symbol, generation:day.generation, bars:value.rows.length,
          marks:overlay.marks?.length ?? 0, overlay_status:overlay.status, painted:paint};
}

async function verifyGroup(page, read, manifest, day) {
  const {core,reserve,risk_unknown} = manifest.counts ?? {};
  requireValue([core,reserve,risk_unknown].every(n=>Number.isSafeInteger(n)&&n>=0), 'PERFECT_PATTERN_SCOPE_UNBOUND');
  const count=core+reserve+risk_unknown;
  const filters=page.locator('#groupFilters');
  for(const name of [/^192选股/,/^回测选股/,/^Top200/]){
    await filters.getByRole('button',{name}).waitFor({timeout:TIMEOUT});
  }
  const button=filters.getByRole('button',{name:'完美图形选股 '+count,exact:true});
  await button.click({timeout:TIMEOUT});
  requireValue(await button.getAttribute('aria-pressed')==='true', 'PERFECT_PATTERN_NOT_SELECTED');
  const summary=await page.locator('#listCount').innerText({timeout:TIMEOUT});
  requireValue(summary.includes('完美图形选股 '+count+'只') && summary.includes('核心 '+core) &&
    summary.includes('备选 '+reserve) && summary.includes('风险待核 '+risk_unknown), 'PERFECT_PATTERN_SELECTED_COUNT_MISMATCH');
  const originalLinks = {report:'日报 MD',result:'结果 JSON',script:'选股脚本'};
  for(const [kind,name] of Object.entries(originalLinks)){
    const link=page.getByRole('link',{name,exact:true}).first();
    await link.waitFor({timeout:TIMEOUT});
    const href=new URL(await link.getAttribute('href'),ORIGIN);
    const sha=manifest.files?.[kind]?.sha256;
    requireValue(href.origin===ORIGIN &&
      href.pathname==='/api/v4/research/workbench/days/'+day.source_date+'/perfect-pattern/original/'+kind &&
      SHA.test(sha) && href.searchParams.get('sha256')===sha &&
      href.searchParams.get('revision')===day.revision, 'PERFECT_PATTERN_ORIGINAL_IDENTITY_UNBOUND');
    const response=await read('GET',href.href);
    requireValue(response.ok&&response.status===200 &&
      createHash('sha256').update(Buffer.from(response.body_base64,'base64')).digest('hex')===sha,
      'PERFECT_PATTERN_ORIGINAL_DIGEST_MISMATCH');
  }
  if(count){
    const row=page.locator('#stockList button[data-symbol]').first();
    const symbol=await row.getAttribute('data-symbol',{timeout:TIMEOUT});
    await row.click({timeout:TIMEOUT});
    requireValue((await page.locator('#stockCode').innerText({timeout:TIMEOUT})).trim()===symbol,
                 'PERFECT_PATTERN_STOCK_LINKAGE_MISMATCH');
  }
  return {status:'PASS', count, core, reserve, risk_unknown, original_links:Object.keys(originalLinks).length};
}

async function verifyStage7(page, read, source, target, pin) {
  const date=target.replaceAll('-','');
  const query=new URLSearchParams({limit:'3',date,publication_id:pin});
  const pools=await json(read,API+'/preselection-pools?'+query);
  requireValue(pools.publication_id===pin, 'D1_STAGE7_COMPOSITE_IDENTITY_UNBOUND');
  const stage=pools.pools?.find(item=>item.pool_id===STAGE7);
  const other=pools.pools?.filter(item=>item.pool_id!==STAGE7 && item.rows?.length).length ?? 0;
  requireValue((pools.selected_date ?? pools.trade_date)===date, 'D1_SELECTED_DATE_UNBOUND');
  await page.goto(ORIGIN+'/?stage=STAGE_0930_0935&date='+date+'#unifiedPreselectPanel',
                  {waitUntil:'domcontentloaded',timeout:TIMEOUT});
  const heading=page.getByText(/A股 D-1 Stage7\/分时复盘池/).first();
  await heading.waitFor({timeout:TIMEOUT});
  const card=heading.locator('xpath=ancestor::section[contains(@class,"market-column")][1]');
  if(!stage?.rows?.length){
    requireValue(other>0,'D1_EFFECTIVE_POOLS_UNAVAILABLE');
    const reason=pools.unavailable_pools?.[STAGE7]?.cannot_confirm?.[0] ??
      pools.rejected_pools?.[STAGE7] ?? pools.cannot_confirm?.find(item=>item.startsWith(STAGE7+':'));
    requireValue(reason,'D1_STAGE7_MISSING_WITHOUT_EXPLICIT_REASON');
    await card.getByText(/CANNOT_CONFIRM|未生成\/待补齐/).first().waitFor({timeout:TIMEOUT});
    return {status:'GAP_ONLY', reason, other_effective_pools:other};
  }
  const evidence=stage.source_binding;
  requireValue(source && evidence?.role==='A_SHARE_1MIN_STAGE_1445_1500' &&
    evidence.signal_date===source && evidence.target_date===target && SHA.test(evidence.source_sha256) &&
    SHA.test(evidence.artifact_sha256) && SHA.test(evidence.manifest_sha256),'D1_STAGE7_SOURCE_BINDING_INVALID');
  const start=Date.parse(source+'T14:45:00+08:00');
  const end=Date.parse(source+'T15:00:00+08:00');
  requireValue(stage.rows.every(row=>row.market==='A' && row.stage_selection_eligible===false &&
    row.signal_date===source && row.target_date===target && row.data_cutoff?.startsWith(source+'T') &&
    Date.parse(row.data_cutoff)>=start && Date.parse(row.data_cutoff)<=end), 'D1_STAGE7_SOURCE_WINDOW_INVALID');
  const expand=card.getByRole('button',{name:'展开',exact:true});
  if(await expand.count())await expand.click({timeout:TIMEOUT});
  await card.getByText(stage.rows[0].symbol.replace(/\.(SH|SZ|BJ)$/, '')).first().waitFor({timeout:TIMEOUT});
  return {status:'PASS', rows:stage.pool_size, sampled_rows:stage.rows.length,
          source_sha256:evidence.source_sha256, other_effective_pools:other};
}

async function run(target, playwrightPath, read) {
  const catalog=await json(read, WORKBENCH+'/history');
  const targets=catalog.days?.filter(item=>item.observation_date===target && item.source_date<target)??[];
  const pin=catalog.composite_publication_id;
  requireValue(targets.length===1&&SHA.test(pin)&&targets[0].revision===pin&&SHA.test(targets[0].generation),
    'WORKBENCH_COMPOSITE_HISTORY_UNBOUND');
  const entry=targets[0];
  const source=entry.source_date;
  const day=await json(read,versioned(WORKBENCH+'/days/'+source,pin));
  requireValue(day.source_date===source&&day.observation_date===target&&day.generation===entry.generation&&
    day.revision===pin&&day.composite_publication_id===pin,'WORKBENCH_COMPOSITE_DAY_UNBOUND');
  const symbol=day.rows?.find(item=>item.symbol==='002014.SZ')?.symbol ?? day.rows?.[0]?.symbol;
  requireValue(/^[0-9]{6}\.(SH|SZ|BJ)$/.test(symbol??''),'WORKBENCH_SAMPLE_UNAVAILABLE');

  const {chromium}=require(playwrightPath);
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const checks={};
  try{
    const context=await browser.newContext({viewport:{width:1100,height:940},serviceWorkers:'block'});
    await installReadOnlyRoutes(context,ORIGIN,async (route,request)=>{
      const reply=await read(request.method(),request.url());
      if(!reply.ok)return route.abort();
      return route.fulfill({status:reply.status,headers:reply.headers,body:Buffer.from(reply.body_base64,'base64')});
    });
    const page=await context.newPage();
    await page.goto(ORIGIN+'/research-panel/workbench.html?'+new URLSearchParams({
      source_date:source,observation_date:target,symbol
    }),{waitUntil:'domcontentloaded',timeout:TIMEOUT});
    await measure(checks,'d35c',()=>verifyChart(page,read,day,symbol));
    await measure(checks,'perfect_group',async()=>{
      const query=new URLSearchParams({close_date:source,observation_date:target,revision:pin});
      const manifest=await json(read,WORKBENCH+'/perfect-pattern?'+query);
      requireValue(manifest.close_date===source&&manifest.observation_date===target&&manifest.revision===pin,
                   'PERFECT_PATTERN_COMPOSITE_IDENTITY_UNBOUND');
      return verifyGroup(page,read,manifest,day);
    });
    await measure(checks,'stage7',()=>verifyStage7(page,read,source,target,pin));
  }finally{await browser.close();}
  const status=Object.values(checks).some(check=>check.status==='BLOCKED')?'BLOCKED':
    checks.stage7.status==='GAP_ONLY'?'PASS_WITH_STAGE7_GAP':'PASS';
  return {status,source_date:source,observation_date:target,composite_publication_id:pin,checks};
}

module.exports = {createPipeTransport,installReadOnlyRoutes};

if (require.main === module) {
  const transport=createPipeTransport();
  const target=process.argv[2];
  const output=result=>console.log(JSON.stringify({type:'result',result}));
  run(target,process.argv[3],transport.read).then(output).catch(error=>{
    const reason=/^[A-Z_]+$/.test(error.message)?error.message:'CHROME_CHECK_FAILED';
    output({status:'BLOCKED',observation_date:target,reason});
  }).finally(transport.close);
}
