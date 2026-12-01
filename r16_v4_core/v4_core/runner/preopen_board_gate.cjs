const ORIGIN = 'http://127.0.0.1:18874';
const API = ORIGIN + '/api/v4';
const WORKBENCH = API + '/research/workbench';
const STAGE7 = 'a_d1_stage7_fenshi_review_pool';
const TIMEOUT = 4000;
const SHA = /^[a-f0-9]{64}$/;

function requireValue(condition, reason) {
  if (!condition) throw Error(reason);
}

async function json(page, url) {
  const response = await page.request.get(url, {timeout: TIMEOUT, maxRedirects: 0});
  requireValue(response.ok(), 'OWNER_DATA_NOT_READY');
  return response.json();
}

async function measure(checks, name, run) {
  try {
    checks[name] = await run();
  } catch(error) {
    const reason = error.message.split('\n', 1)[0];
    checks[name] = {status:'BLOCKED', reason: /^[A-Z_]+$/.test(reason) ? reason : 'CHROME_CHECK_FAILED'};
  }
}

async function verifyChart(page, day, symbol) {
  const value = await json(page, WORKBENCH + '/days/' + day.source_date + '/formula-daily-k/' + symbol);
  const overlay = value.original_marks;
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

async function verifyGroup(page, manifest) {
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
  const originalLinks = ['日报 MD','结果 JSON','选股脚本'];
  for(const name of originalLinks) await page.getByRole('link',{name,exact:true}).first().waitFor({timeout:TIMEOUT});
  if(count){
    const row=page.locator('#stockList button[data-symbol]').first();
    const symbol=await row.getAttribute('data-symbol',{timeout:TIMEOUT});
    await row.click({timeout:TIMEOUT});
    requireValue((await page.locator('#stockCode').innerText({timeout:TIMEOUT})).trim()===symbol,
                 'PERFECT_PATTERN_STOCK_LINKAGE_MISMATCH');
  }
  return {status:'PASS', count, core, reserve, risk_unknown, original_links:originalLinks.length};
}

async function verifyStage7(page, source, target) {
  const date=target.replaceAll('-','');
  const pools=await json(page,API+'/preselection-pools?limit=3&date='+date);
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

async function run(target, playwrightPath) {
  const {chromium}=require(playwrightPath);
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const checks={};
  let source=null;
  try{
    const page=await browser.newPage({viewport:{width:1100,height:940}});
    await page.route('**/*',handle=>{
      const url=new URL(handle.request().url());
      return url.origin===ORIGIN && handle.request().method()==='GET' ? handle.continue() : handle.abort();
    });
    try{
      const catalog=await json(page, WORKBENCH+'/history');
      const entry=catalog.days?.find(item=>item.observation_date===target && item.source_date<target);
      source=entry?.source_date ?? null;
      let day=null;
      let manifest=null;
      if(source){
        day=await json(page,WORKBENCH+'/days/'+source);
        const symbol=day.rows?.find(item=>item.symbol==='002014.SZ')?.symbol ?? day.rows?.[0]?.symbol;
        requireValue(/^[0-9]{6}\.(SH|SZ|BJ)$/.test(symbol ?? ''),'WORKBENCH_SAMPLE_UNAVAILABLE');
        await page.goto(ORIGIN+'/research-panel/workbench.html?'+new URLSearchParams({
          source_date:source,observation_date:target,symbol
        }),{waitUntil:'domcontentloaded',timeout:TIMEOUT});
        await measure(checks,'d35c',()=>verifyChart(page,day,symbol));
        await measure(checks,'perfect_group',async()=>{
          manifest=await json(page,WORKBENCH+'/perfect-pattern?'+new URLSearchParams({close_date:source}));
          requireValue(manifest.close_date===source && manifest.observation_date===target,
                       'PERFECT_PATTERN_SOURCE_DATE_UNBOUND');
          return verifyGroup(page,manifest);
        });
      }
    }catch(error){
      checks.workbench_binding={status:'BLOCKED',reason:'WORKBENCH_DAY_OR_CHROME_UNAVAILABLE'};
    }
    for(const name of ['d35c','perfect_group']){
      checks[name]??={status:'BLOCKED',reason:'EXACT_WORKBENCH_SOURCE_NOT_MATERIALIZED'};
    }
    await measure(checks,'stage7',()=>verifyStage7(page,source,target));
  }finally{await browser.close();}
  const status=Object.values(checks).some(check=>check.status==='BLOCKED')?'BLOCKED':
    checks.stage7.status==='GAP_ONLY'?'PASS_WITH_STAGE7_GAP':'PASS';
  return {status,source_date:source,observation_date:target,checks};
}

run(process.argv[2],process.argv[3]).then(result=>console.log(JSON.stringify(result))).catch(()=>{
  console.log(JSON.stringify({status:'BLOCKED',observation_date:process.argv[2],reason:'CHROME_LAUNCH_FAILED'}));
});
