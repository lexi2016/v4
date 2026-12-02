/*
 * Simulated SSE delivery against read-only 18874 data with an intercepted candidate
 * shell. Run manually with V4_U1_PLAYWRIGHT_MODULE set to the existing Playwright.
 */
const assert = require('node:assert/strict');
const {join} = require('node:path');
const {test} = require('node:test');
const {chromium} = require(process.env.V4_U1_PLAYWRIGHT_MODULE || 'playwright');
const {pinnedPerfectPattern} = require('./perfect_pattern.fixture.cjs');

const origin = 'http://127.0.0.1:18874';
const dayPath = '/api/v4/research/workbench/days/2026-12-01';
const observationPath = dayPath + '/observations';
const host = '/research-panel/workbench-host/';
const shell = host + 'dot/shell/';
const assets = join(__dirname, '..', 'public');
const candidateAssets = new Set([host+'bootstrap.mjs', host+'kb-single-stock.mjs',
  shell+'workbench.local.mjs', shell+'perfect-pattern-left.mjs']);

async function serveCandidate(route, pathname) {
  if (!candidate || !candidateAssets.has(pathname)) return false;
  await route.fulfill({path:join(assets, pathname), contentType:'text/javascript'});
  return true;
}

async function installSimulatedStreams(page) {
  await page.addInitScript(() => {
    globalThis.testEventStreams = [];
    globalThis.EventSource = class extends EventTarget {
      constructor(url) {
        super();
        this.url = url;
        globalThis.testEventStreams.push(this);
      }
      close() { this.closed = true; }
    };
  });
}
const banner = '完美图形选股 82';
const candidate = process.env.V4_U1_BASELINE !== '1';

function deferred() {
  let release;
  const promise = new Promise(resolve => { release = resolve; });
  return {promise, release};
}

async function waitForState(page, group, symbol, pageNumber) {
  await page.waitForFunction(({group, symbol, pageNumber}) => {
    return document.querySelector('#groupFilters [aria-pressed="true"]')?.textContent === group &&
      document.querySelector('#stockCode')?.textContent === symbol &&
      document.querySelector('#listPage')?.textContent.includes('第 ' + pageNumber + ' 页');
  }, {group, symbol, pageNumber});
}

async function replay(page, identity, sequence, kind = 'list') {
  await page.evaluate(({identity, sequence, kind}) => {
    const url = '/days/' + identity.source_date + '/events';
    const stream = globalThis.testEventStreams.findLast(source => source.url.endsWith(url) && !source.closed);
    if (!stream) throw new Error('Expected day-specific SSE listener');
    stream.dispatchEvent(new MessageEvent('workbench_completed', {data:JSON.stringify({
      ...identity, modules:{[kind]:sequence}, RESEARCH_ONLY:true, production_allowed:false,
      buy_gate_updated:false, orders_sent:false,
    })}));
  }, {identity, sequence, kind});
}

test('same-session SSE and authoritative rebinding preserve the active research view', {timeout:45_000}, async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  const oldRequested = deferred();
  const releaseOld = deferred();
  const independentRequested = deferred();
  const releaseIndependent = deferred();
  const observationRequested = deferred();
  const releaseObservation = deferred();
  let interception = 'none';
  let holdObservation = false;
  try {
    const page = await browser.newPage({viewport:{width:1480,height:900}});
    page.setDefaultTimeout(10_000);
    await installSimulatedStreams(page);
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin || !['GET', 'HEAD'].includes(request.method())) return route.abort();
      if (await serveCandidate(route, url.pathname)) return;
      if (url.pathname === observationPath && holdObservation) {
        holdObservation = false;
        const response = await route.fetch();
        observationRequested.release();
        await releaseObservation.promise;
        return route.fulfill({response});
      }
      if (url.pathname === dayPath && interception !== 'none') {
        const age = interception;
        interception = 'none';
        const response = await route.fetch();
        const day = await response.json();
        day.workflow.push({label:age, status:'SIMULATED'});
        if (age === 'older response') {
          oldRequested.release();
          await releaseOld.promise;
        }
        if (age === 'independent list response') {
          independentRequested.release();
          await releaseIndependent.promise;
        }
        return route.fulfill({response, json:day});
      }
      return route.continue();
    });
    const url = origin + '/research-panel/workbench.html?source_date=2026-12-01&observation_date=2026-12-02&symbol=600674.SH';
    await page.goto(url, {waitUntil:'domcontentloaded'});
    await page.getByRole('button', {name:banner, exact:true}).click();
    await page.locator('#stockList [data-symbol="601990.SH"]').click();
    const {generation, input_sha256, source_date} = await page.evaluate(async path => {
      const r = await fetch(path);
      return r.json();
    }, dayPath);
    const identity = {generation, input_sha256, source_date};
    assert.ok(generation && input_sha256 && source_date);
    interception = 'direct response';
    const updated = page.waitForResponse(r => new URL(r.url()).pathname === dayPath);
    await replay(page, identity, 'direct-repro');
    assert.equal((await updated).status(), 200);
    await page.locator('#workflow').getByText('direct response', {exact:true}).waitFor({state:'attached'});
    await waitForState(page, banner, '601990.SH', 1);

    // An observations event has its own authoritative request. It cannot replace
    // a list request still loading because the observed modules contribute separately.
    interception = 'independent list response';
    await replay(page, identity, 'independent-list');
    await independentRequested.promise;
    const observed = page.waitForResponse(r => new URL(r.url()).pathname === observationPath);
    await replay(page, identity, 'independent-observations', 'observations');
    assert.equal((await observed).status(), 200);
    releaseIndependent.release();
    await page.locator('#workflow').getByText('independent list response', {exact:true}).waitFor({state:'attached'});
    assert.equal(await page.locator('#workflow').getByText('independent list response', {exact:true}).count(), 1);
    await waitForState(page, banner, '601990.SH', 1);

    holdObservation = true;
    await replay(page, identity, 'delayed-observations', 'observations');
    await observationRequested.promise;
    await page.locator('#observationMini').evaluate(node => { node.dataset.fetchState = 'pending-test'; });
    interception = 'list while observations load';
    await replay(page, identity, 'list-after-observations');
    await page.locator('#workflow').getByText('list while observations load', {exact:true}).waitFor({state:'attached'});
    releaseObservation.release();
    await page.waitForFunction(() => document.querySelector('#observationMini')?.dataset.fetchState === 'ready');

    await page.locator('#nextList').click();
    const row = page.locator('#stockList button[data-symbol]').first();
    await row.click();
    interception = 'older response';
    await replay(page, identity, 'race-earlier');
    await oldRequested.promise;
    const nextRow = page.locator('#stockList button[data-symbol]').nth(1);
    const symbol = await nextRow.getAttribute('data-symbol');
    assert.notEqual(symbol, '601990.SH');
    await nextRow.click();
    interception = 'newer response';
    await replay(page, identity, 'race-later');
    await page.locator('#workflow').getByText('newer response', {exact:true}).waitFor({state:'attached'});
    const delayed = page.waitForResponse(async response => {
      if (new URL(response.url()).pathname !== dayPath) return false;
      return (await response.json()).workflow.some(item => item.label === 'older response');
    });
    releaseOld.release();
    await delayed;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.locator('#workflow').getByText('older response', {exact:true}).count(), 0);
    await waitForState(page, banner, symbol, 2);

    // A mismatched invalidation hint must re-read the catalog and resolve the
    // actual bound revision. The hint itself does not supply replacement data.
    const rebound = page.waitForResponse(r => new URL(r.url()).pathname === dayPath);
    await replay(page, {...identity, generation:'0'.repeat(64)}, 'mismatched-generation');
    assert.equal((await rebound).status(), 200);
    await waitForState(page, banner, symbol, 2);
    const screenshot = process.env.V4_U1_SCREENSHOT;
    if (candidate && screenshot) await page.screenshot({path:screenshot});

    await page.locator('#researchCalendar').fill('2026-12-01');
    await page.waitForFunction(() =>
      document.querySelector('#researchDateStatus')?.textContent.includes('来源 2026-11-30'),
    );
    await page.getByRole('button', {name:'完美图形选股 22', exact:true}).waitFor();
    assert.equal(await page.getByRole('button', {name:'完美图形选股 22', exact:true}).getAttribute('aria-pressed'), 'false');
    assert.match(await page.locator('#listPage').textContent(), /第 1 页/);
    await page.getByRole('button', {name:'完美图形选股 22', exact:true}).click();
    await page.waitForFunction(() => document.querySelector('#listCount')?.textContent.includes('完美图形选股 22只'));
  } finally {
    releaseOld.release();
    releaseIndependent.release();
    releaseObservation.release();
    await browser.close();
  }
});

test('context-only composite SSE reloads pinned companions without replacing owner identity', {timeout:45_000}, async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  const oldContextRequested = deferred();
  const releaseOldContext = deferred();
  const pinA = 'a'.repeat(64);
  const pinB = 'b'.repeat(64);
  const pins = new Set([pinA, pinB]);
  const historyPath = '/api/v4/research/workbench/history';
  const contextPath = dayPath + '/context';
  const reads = [];
  let head = pinA, holdOldContext = false, returnWrongContext = false;
  let unboundUsReads = 0;
  const stamp = (value, revision) => ({...value, revision, composite_publication_id:revision});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(10_000);
    const original = await (await page.request.get(origin + dayPath)).json();
    const pattern = await pinnedPerfectPattern(page.request, origin, original, pins);
    const {generation, input_sha256, source_date} = original;
    const identity = {generation, input_sha256, source_date};
    assert.ok(generation && input_sha256 && source_date);
    assert.ok(!pins.has(generation));
    await installSimulatedStreams(page);
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin || !['GET','HEAD'].includes(request.method())) return route.abort();
      if (await serveCandidate(route, url.pathname)) return;
      if (await pattern.intercept(route,url)) return;
      if (url.pathname === '/api/v4/research/us-market') {
        unboundUsReads++;
        return route.abort();
      }
      if (url.pathname === historyPath) {
        const revision = head;
        const response = await route.fetch();
        const data = await response.json();
        return route.fulfill({response,json:{
          ...data, composite_publication_id:revision,
          days:data.days.map(day=>day.source_date===source_date?{...day,revision,generation}:day),
        }});
      }
      const isDailyCompanion = url.pathname === dayPath ||
        new RegExp('^'+dayPath+'/(context|observations|top200|single-research/[^/]+|company/[^/]+|f10/[^/]+|formula-daily-k/[^/]+)$').test(url.pathname);
      if (!isDailyCompanion) return route.continue();
      const revision = url.searchParams.get('revision');
      reads.push({path:url.pathname,revision});
      if (!pins.has(revision)) return route.fulfill({status:404,json:{detail:'SIMULATED_COMPOSITE_PIN_REQUIRED'}});
      const delayed = url.pathname === contextPath && revision === pinA && holdOldContext;
      if (delayed) holdOldContext = false;
      url.searchParams.set('revision',original.revision);
      const response = await route.fetch({url:url.href});
      if (!response.ok()) return route.fulfill({response});
      const wrong = url.pathname === contextPath && revision === pinB && returnWrongContext;
      if (wrong) returnWrongContext = false;
      const data = stamp(await response.json(),wrong?pinA:revision);
      if (url.pathname === contextPath) {
        data.us_context = {status:'SESSION_BOUND', session_completed:true, capture_research_date:'20261202'};
        data.markets.JP = {schema:'V4_WORKBENCH_JAPAN_V1', status:'DATED_INDEX_OBSERVATION',
          symbol:'JP..N225', observation_date:original.observation_date, change_pct:revision===pinA?1.23:2.34,
          value:revision===pinA?30123:30234, source_asof:'2026-12-02T09:05:00+09:00',
          source_time_beijing:'08:05', recorded_at:'2026-12-02T08:06:00+08:00',
          summary:wrong?'不应显示的错误总版本':revision===pinA?'模拟日经 A +1.23%':'模拟日经 B +2.34%'};
        if (delayed) {
          oldContextRequested.release();
          await releaseOldContext.promise;
          data.markets.JP.summary = '不应显示的旧日经 A';
        }
      }
      if (url.pathname === observationPath && data.latest) {
        assert.equal(data.latest.source_generation, generation);
        assert.equal(data.latest.parent_admission_sha256, generation);
        data.latest = stamp(data.latest, revision);
      }
      await route.fulfill({response,json:data});
    });
    const url = origin + '/research-panel/workbench.html?source_date=2026-12-01&observation_date=2026-12-02&symbol=600674.SH';
    await page.goto(url,{waitUntil:'domcontentloaded'});
    await page.locator('#marketCards').getByText('模拟日经 A +1.23%',{exact:true}).waitFor();
    await page.locator('#formulaDailyChart canvas').waitFor();
    assert.match(await page.locator('#formulaDailyChart canvas').getAttribute('aria-label'), /600674\.SH/);
    await page.waitForFunction(() => document.querySelector('#observationMini')?.dataset.fetchState === 'ready');
    await page.getByRole('button',{name:banner,exact:true}).click();
    await page.locator('#stockList [data-symbol="601990.SH"]').click();
    await waitForState(page,banner,'601990.SH',1);

    holdOldContext = true;
    await replay(page,{...identity,composite_publication_id:pinA},'old-context','context');
    await oldContextRequested.promise;
    head = pinB;
    await replay(page,{...identity,composite_publication_id:pinB},'new-context','context');
    await page.locator('#marketCards').getByText('模拟日经 B +2.34%',{exact:true}).waitFor();
    await waitForState(page,banner,'601990.SH',1);
    await page.waitForFunction(() => document.querySelector('#observationMini')?.dataset.fetchState === 'ready');
    const late = page.waitForResponse(response => new URL(response.url()).pathname === contextPath &&
      new URL(response.url()).searchParams.get('revision') === pinA);
    releaseOldContext.release();
    await late;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.locator('#marketCards').getByText('不应显示的旧日经 A',{exact:true}).count(),0);
    assert.equal(await page.locator('#marketCards').getByText('模拟日经 B +2.34%',{exact:true}).count(),1);
    assert.equal(unboundUsReads,0);
    assert.ok(reads.length && reads.every(read=>pins.has(read.revision)));
    for (const revision of pins) {
      const seen = new Set(reads.filter(read=>read.revision===revision).map(read=>read.path));
      for (const required of [dayPath,contextPath,observationPath,dayPath+'/top200']) assert.ok(seen.has(required),required);
      assert.deepEqual(new Set(pattern.reads.filter(read=>read.revision===revision).map(read=>read.kind)),new Set(['manifest','result']));
    }
    assert.ok(pattern.reads.every(read=>pins.has(read.revision)));
    assert.ok(reads.some(read=>read.path===dayPath+'/single-research/600674.SH'&&read.revision===pinA));
    assert.ok(reads.some(read=>read.path===dayPath+'/formula-daily-k/600674.SH'&&read.revision===pinA));

    returnWrongContext = true;
    await replay(page,{...identity,composite_publication_id:pinB},'wrong-context-response','context');
    await page.locator('#marketCards').getByText(/SOURCE_CONTEXT_IDENTITY_CONFLICT/).first().waitFor({state:'attached'});
    assert.equal(await page.locator('#marketCards').getByText('不应显示的错误总版本',{exact:true}).count(),0);
    await waitForState(page,banner,'601990.SH',1);
  } finally {
    releaseOldContext.release();
    await browser.close();
  }
});
