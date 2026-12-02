/* Controlled Chrome regression for independent D35C coverage.
 * Uses only GET/HEAD on 18874 for the existing shell and roster. Browser-local
 * interception supplies synthetic chart proofs and leaves the server unchanged.
 */
const assert = require('node:assert/strict');
const {join} = require('node:path');
const {test} = require('node:test');
const {chromium} = require(process.env.V4_U1_PLAYWRIGHT_MODULE || 'playwright');
const {pinnedPerfectPattern} = require('./perfect_pattern.fixture.cjs');

const origin = 'http://127.0.0.1:18874';
const dayPath = '/api/v4/research/workbench/days/2026-12-01';
const host = '/research-panel/workbench-host/';
const shell = host + 'dot/shell/';
const assets = join(__dirname, '..', 'public');
const candidateAssets = new Set([host+'bootstrap.mjs', host+'kb-single-stock.mjs',
  shell+'workbench.local.mjs', shell+'perfect-pattern-left.mjs']);
const perfectOnly = '601990.SH';
const missingReason = 'WORKBENCH_D35C_HISTORY_UNAVAILABLE';
const safe = {RESEARCH_ONLY:true,production_allowed:false,buy_gate_updated:false,orders_sent:false};

function fixtureChart(day, symbol, groups, missing=false) {
  const chart = {...safe, schema:'V4_WORKBENCH_DAILY_K_V1', symbol, source_date:day.source_date,
    observation_date:day.observation_date, revision:day.revision, generation:day.generation,
    input_sha256:day.input_sha256, numeric_manifest:day.numeric_manifest,
    composite_publication_id:day.revision, historical_PIT:false,
    selector:day.source_close_reference.selector, snapshot:day.source_close_reference.snapshot,
    formula_group_sha256:day.formula_groups.artifact.sha256,
    price_basis:'QFQ_ASOF_20261201', volume_basis:'QFQ_EVENT_VOLUME'};
  if (missing) return {...chart, status:'CANNOT_CONFIRM', rows:[],
    d35c_coverage:{status:'CANNOT_CONFIRM',groups,reason:missingReason}};
  const rows = ['20261126','20261127','20261130','20261201'].map((trade_date,index) =>
    ({trade_date,open:10+index/3,close:10.2+index/3,high:11+index/3,low:9+index/3,volume:100+index}));
  const points = base => rows.map(({trade_date},index) => ({trade_date,y:String(base+index/3)}));
  return {...chart,status:'READY',rows,d35c_coverage:{status:'READY',groups,reason:null},
    original_marks:{...chart,schema:'V4_WORKBENCH_ORIGINAL_D35C_MARKS_V1',status:'READY',
      formula_sha256:'d35c9a30d7133420272ee5a2014f67ce64c0c7cd5a5ef9c16b846c025e2a05ac',
      engine_sha256:'ae4243ec9582055fb6f2ee796978ad20e17f9dee7a56388063cbdbcb56ef0d1c',
      sidecar:{path:'controlled-fixture',sha256:'a'.repeat(64)},
      unresolved_conditions:0,marks:[],lines:{白线:points(10.9),黄线:points(9.4)}}};
}

async function requirePaint(page, symbol) {
  const canvas = page.locator('#formulaDailyChart canvas');
  await canvas.waitFor({state:'visible'});
  assert.match(await canvas.getAttribute('aria-label'), new RegExp('^'+symbol+' 前复权日K和成交量，数据截至 2026-12-01$'));
  const pixels = await canvas.evaluate(element => {
    const data=element.getContext('2d').getImageData(0,0,element.width,element.height).data;
    let white=0,yellow=0;
    for (let i=0;i<data.length;i+=4) {
      if (data[i+3]<230) continue;
      if (data[i]>246&&data[i+1]>246&&data[i+2]>246) white++;
      if (Math.abs(data[i]-251)<10&&Math.abs(data[i+1]-205)<10&&Math.abs(data[i+2]-45)<10) yellow++;
    }
    return {white,yellow};
  });
  assert.ok(pixels.white>10&&pixels.yellow>10, JSON.stringify(pixels));
  assert.match(await page.locator('#formulaDailyChart .chart-toolbar').textContent(), /原 V4 主图 · D35C.*白线.*黄线/);
  assert.equal(await page.locator('#kbSingleResearch').isVisible(),false);
}

test('outside formula groups render pinned Top200 and perfect charts, and name honest gaps', {timeout:45_000}, async () => {
  const browser = await chromium.launch({channel:'chrome',headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1480,height:900}});
    page.setDefaultTimeout(10_000);
    await page.addInitScript(() => {
      globalThis.EventSource=class extends EventTarget {close() {}};
    });
    const [dayResponse,topResponse] = await Promise.all([
      page.request.get(origin+dayPath),page.request.get(origin+dayPath+'/top200'),
    ]);
    assert.ok(dayResponse.ok()&&topResponse.ok());
    const day = await dayResponse.json();
    const pattern = await pinnedPerfectPattern(page.request, origin, day, new Set([day.revision]));
    const {top200} = await topResponse.json();
    const selected = new Set(day.rows.map(row => row.symbol));
    const [topOnly,unbound] = top200.map(row => row.symbol).filter(symbol => !selected.has(symbol)&&symbol!==perfectOnly);
    assert.ok(topOnly&&unbound&&!selected.has(perfectOnly));
    const fixtures = new Map([
      [topOnly,fixtureChart(day,topOnly,['top200'])],
      [perfectOnly,fixtureChart(day,perfectOnly,['perfect_pattern'])],
      [unbound,fixtureChart(day,unbound,['top200'],true)],
    ]);
    const chartReads = [];
    const unrelatedReads = [];
    await page.route('**/*', async route => {
      const incoming=route.request(),url=new URL(incoming.url());
      if (url.origin!==origin||!['GET','HEAD'].includes(incoming.method())) return route.abort();
      if (candidateAssets.has(url.pathname)) return route.fulfill({path:join(assets,url.pathname),contentType:'text/javascript'});
      if (await pattern.intercept(route,url)) return;
      if (url.pathname===dayPath) return route.fulfill({json:{...day,composite_publication_id:day.revision,
        d35c_coverage:{schema:'v4.workbench_d35c_coverage.v1',formula_group_sha256:day.formula_groups.artifact.sha256,
          groups:{top200:{status:'READY'},perfect_pattern:{status:'READY'}},
          symbols:Object.fromEntries([...fixtures].map(([symbol,chart])=>[symbol,chart.d35c_coverage]))}}});
      if (url.pathname===dayPath+'/top200') {
        const response=await route.fetch();
        return route.fulfill({response,json:{...await response.json(),composite_publication_id:day.revision}});
      }
      const code=url.pathname.split('/').at(-1);
      if (url.pathname.includes('/formula-daily-k/')&&fixtures.has(code)) {
        chartReads.push({code,revision:url.searchParams.get('revision')});
        return route.fulfill({json:fixtures.get(code)});
      }
      if (fixtures.has(code)&&/\/(f10|company|single-research)\//.test(url.pathname)) unrelatedReads.push(url.pathname);
      return route.continue();
    });
    const entry = origin+'/research-panel/workbench.html?source_date=2026-12-01&observation_date=2026-12-02&symbol=600674.SH';
    await page.goto(entry,{waitUntil:'domcontentloaded'});
    await page.getByRole('button',{name:/^Top200 200$/}).click();
    await page.locator(`#stockList [data-symbol="${topOnly}"]`).click();
    await requirePaint(page,topOnly);
    assert.match(await page.locator('#selectedGroup').textContent(), /Top200.*独立收盘名单/);

    await page.locator(`#stockList [data-symbol="${unbound}"]`).click();
    await page.locator('#formulaDailyChart').getByText(new RegExp(unbound+' · 本日行情待核：'+missingReason)).waitFor();
    assert.equal(await page.locator('#formulaDailyChart canvas').count(),0);
    await page.getByRole('button',{name:'完美图形选股 82',exact:true}).click();
    await page.locator(`#stockList [data-symbol="${perfectOnly}"]`).click();
    await requirePaint(page,perfectOnly);
    assert.match(await page.locator('#selectedGroup').textContent(), /完美图形选股/);
    assert.match(await page.locator('#listCount').textContent(), /完美图形选股 82只/);
    assert.deepEqual(unrelatedReads,[]);
    assert.ok([topOnly,unbound,perfectOnly].every(code =>
      chartReads.some(item => item.code===code&&item.revision===day.revision)));
    assert.ok(chartReads.every(item => item.revision===day.revision));
    assert.deepEqual(new Set(pattern.reads.map(read => read.kind)),new Set(['manifest','result']));
    const resultCount = pattern.reads.filter(read => read.kind==='result').length;
    pattern.responseRevision = day.revision==='0'.repeat(64)?'1'.repeat(64):'0'.repeat(64);
    await page.goto(entry,{waitUntil:'domcontentloaded'});
    const unavailable = page.getByRole('button',{name:'完美图形选股 · 待核',exact:true});
    await unavailable.waitFor({state:'visible'});
    assert.equal(await unavailable.isDisabled(),true);
    assert.equal(pattern.reads.filter(read => read.kind==='result').length,resultCount);
    assert.ok(pattern.reads.every(read => read.revision===day.revision));
  } finally {
    await browser.close();
  }
});
