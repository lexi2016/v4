// @vitest-environment node
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {afterEach,test,vi} from 'vitest';
import {JSDOM} from 'jsdom';
import {bindExplicitArchiveDay, entryUrl, requestedEntry, resolveCatalogRequest, requestedSelectionFromSearch, resolveRequestedSelection} from '../public/research-panel/workbench-host/entry-date.mjs';

const row = (source_date, observation_date, revision='a'.repeat(64)) => ({source_date, observation_date, revision});
const beforeSundayUtc = new Date('2026-12-05T16:01:00Z');
const current = requestedEntry('?mode=current');
const calendar = (date,status) => ({date,status,calendar_sha256:'b'.repeat(64)});
const native = (source, observation) => ({...row(source,observation),
  observation_date_basis:'PINNED_NATIVE_SESSION_INPUT', generation:'c'.repeat(64)});

test('uses the last published source on a Shanghai weekend without reading a future source', () => {
  const last = row('2026-12-04','2026-12-07');
  const publication = resolveCatalogRequest(current, [
    row('2026-12-07','2026-12-08'), row('2026-12-03','2026-12-04'), last, row('2026-12-05','2026-12-08',''),
  ], beforeSundayUtc);
  assert.equal(publication.entry, last);
  assert.equal(publication.fallback, 'NONTRADING_WEEKEND');
  assert.equal(publication.intent.observation_date, '2026-12-06');
  assert.equal(entryUrl('http://localhost/workbench.html?symbol=600060.SH', publication.intent),
    'http://localhost/workbench.html?symbol=600060.SH&mode=current');
});

test('uses same-date closure evidence on weekdays and remains open-day fail-closed', () => {
  const holiday = '2026-10-01';
  const instant = new Date('2026-09-30T16:01:00Z');
  const last = row('2026-09-30','2026-10-08');
  const open = resolveCatalogRequest(current,[last],instant,calendar(holiday,'OPEN'));
  assert.equal(open.entry,null);
  assert.equal(open.status,'CURRENT_DAY_NOT_MATERIALIZED');
  assert.equal(resolveCatalogRequest(current,[last],instant,calendar('2026-10-02','CLOSED')).entry,null);
  assert.equal(resolveCatalogRequest(current,[last],instant,{date:holiday,status:'CLOSED'}).entry,null);
  const result = resolveCatalogRequest(current,[last],instant,calendar(holiday,'CLOSED'));
  assert.equal(result.entry,last);
  assert.equal(result.fallback,'NONTRADING_HOLIDAY');
  assert.equal(resolveCatalogRequest(current,[last],beforeSundayUtc,calendar('2026-12-06','OPEN')).entry,null);
});

test('preserves exact source and observation and leaves ambiguous current observations unbound', () => {
  const last = row('2026-12-04','2026-12-07');
  assert.equal(resolveCatalogRequest(requestedEntry('?source_date=2026-12-04&observation_date=2026-12-07'),
    [last],beforeSundayUtc).entry,last);
  assert.equal(resolveCatalogRequest(requestedEntry('?observation_date=2026-12-06'),[last],beforeSundayUtc).entry,null);
  assert.equal(resolveCatalogRequest(requestedEntry('?source_date=2026-12-06'),[last],beforeSundayUtc).entry,null);
  const ambiguous = resolveCatalogRequest(current,[
    row('2026-12-03','2026-12-06'), row('2026-12-04','2026-12-06'), last,
  ],beforeSundayUtc);
  assert.equal(ambiguous.entry,null);
  assert.equal(ambiguous.status,'AMBIGUOUS_OBSERVATION_DATE');
});

test('uses the authoritative same-day close for the default and current routes after publication', () => {
  const now = new Date('2026-12-07T12:45:00Z');
  const old = native('2026-12-04','2026-12-07');
  const close = native('2026-12-07','2026-12-08');
  const future = native('2026-12-08','2026-12-09');
  const open = calendar('2026-12-07','OPEN');
  const entries = [future,old,close];
  for(const intent of [current,requestedEntry('')]){
    const result = resolveCatalogRequest(intent,entries,now,open);
    assert.equal(result.entry,close);
    assert.deepEqual(result.intent,{mode:'current',observation_date:'2026-12-07'});
  }
  assert.equal(resolveCatalogRequest(current,[old],now,open).entry,old);
  for(const query of ['?date=2026-12-04','?source_date=2026-12-04&observation_date=2026-12-07','?observation_date=2026-12-07']){
    assert.equal(resolveCatalogRequest(requestedEntry(query),entries,now,open).entry,old);
  }
  assert.equal(resolveCatalogRequest(requestedEntry('?mode=latest'),entries,now,open).entry,future);
});

test('does not use a same-day close without full native and open-calendar evidence', () => {
  const day = '2026-12-07';
  const now = new Date('2026-12-07T12:45:00Z');
  const old = native('2026-12-04',day);
  const close = native(day,'2026-12-08');
  const open = calendar(day,'OPEN');
  for(const incomplete of [
    {...close,observation_date_basis:'VERIFIED_OWNER_FORMULA_BINDING'},
    {...close,revision:'bad'}, {...close,generation:null}, {...close,generation:[close.generation]},
    {...close,observation_date:'2026-13-08'}, {...close,observation_date:'2026-12-06'},
    {...close,source_date:'2026-12-08'},
  ])assert.equal(resolveCatalogRequest(current,[old,incomplete],now,open).entry,old);
  for(const evidence of [null,calendar('2026-12-04','OPEN'),calendar(day,'CLOSED'),{...open,calendar_sha256:'x'}]){
    assert.equal(resolveCatalogRequest(current,[old,close],now,evidence).entry,old);
  }
  assert.equal(resolveCatalogRequest(current,[old,native('2026-12-06',day)],beforeSundayUtc,
    calendar('2026-12-06','OPEN')).entry,null);
});


test('keeps explicitly requested exact stock when the visible formula list does not contain it', () => {
 const visible = [{symbol:'300015.SZ'}];
 const outside = {symbol:'600827.SH'};
 const full = [...visible,outside];
 for (const symbol of ['600004.SH','600060.SH','600827.SH']) {
  const url=new URL(entryUrl('http://localhost/research-panel/workbench.html?mode=current&symbol='+symbol,current));
  assert.equal(url.searchParams.get('symbol'),symbol);
  const request = requestedSelectionFromSearch(url.search);
  const exact = resolveRequestedSelection(visible,request,full);
  assert.equal(exact.status,'EXACT_DETAIL');
  assert.equal(exact.symbol,symbol);
  assert.equal(exact.row,symbol===outside.symbol?outside:null);
  assert.equal(exact.index,-1);
 }
 assert.equal(resolveRequestedSelection(visible,requestedSelectionFromSearch('')).row,visible[0]);
 assert.equal(resolveRequestedSelection(visible,requestedSelectionFromSearch('?symbol=300015.SZ')).row,visible[0]);
});


test('a fresh workbench entry selects matching module URLs despite unversioned cached assets', async () => {
 const entry = new URL('../public/research-panel/workbench.html', import.meta.url);
 const html = await readFile(entry, 'utf8');
 const bootstrap = new URL(html.match(/src="(workbench-host\/bootstrap\.mjs\?v=[^"]+)"/)[1], entry);
 const boot = await readFile(bootstrap, 'utf8');
 const shell = new URL(boot.match(/import\('([^']*workbench\.local\.mjs\?v=[^']+)'\)/)[1], bootstrap);
 const source = await readFile(shell, 'utf8');
 const dates = new URL(source.match(/from '([^']*entry-date\.mjs\?v=[^']+)'/)[1], shell);
 assert.ok(bootstrap.search);
 assert.equal(shell.search, bootstrap.search);
 assert.equal(dates.search, bootstrap.search);
 const score = new URL(boot.match(/from '([^']*kb-single-stock\.mjs\?v=[^']+)'/)[1], bootstrap);
 const chart = new URL(source.match(/from '([^']*formula-daily-chart\.mjs\?v=[^']+)'/)[1], shell);
 assert.equal(score.search, bootstrap.search);
 assert.equal(chart.search, bootstrap.search);
 assert.equal(typeof (await import(dates.href)).requestedSelectionFromSearch, 'function');
});


afterEach(() => vi.unstubAllGlobals());

test('plans for the same immutable day rebind without discarding in-flight single-stock scores', async () => {
 const panel=new URL('../public/research-panel/',import.meta.url);
 const [html,controllerSource]=await Promise.all([
  readFile(new URL('workbench.html',panel),'utf8'),
  readFile(new URL('workbench-host/kb-single-stock.mjs',panel),'utf8'),
 ]);
 // The daily scoring route does not load the legacy renderer from the release overlay.
 const renderer='const actionPresentation=()=>({flat:"待核",held:"待核",reasons:[]}), HOLD_ITEMS=[];';
 const code=controllerSource.replace(/^import .+;$/gm,'');
 const moduleUrl='data:text/javascript;base64,'+Buffer.from(renderer+'\n'+code).toString('base64');
 const {installSingleResearch}=await import(/* @vite-ignore */ moduleUrl);
 const dom = new JSDOM(html,{url:'http://localhost/research-panel/workbench.html?mode=current&symbol=600060.SH'});
 try {
  const {window}=dom,{document}=window;
  for(const [key,value] of Object.entries({window,document,location:window.location,history:window.history}))
   vi.stubGlobal(key,value);
  const requests=[];
  vi.stubGlobal('fetch',vi.fn((url,{signal})=>new Promise(resolve=>requests.push({
   url,signal,complete: meta=>resolve({ok:true,json:async()=>meta}),
  }))));
  const digest=character=>character.repeat(64);
  const day={
   source_date:'2026-12-07',observation_date:'2026-12-08',revision:digest('a'),
   composite_publication_id:digest('a'),generation:digest('b'),input_sha256:digest('c'),
   numeric_manifest:{path:'v4_core://fixture',sha256:digest('d')},
   formula_groups:{artifact:{sha256:digest('e')}},
  };
  const score=(symbol,value)=>({
   ...day,symbol,status:'MATERIALIZED',schema:'v4.workbench.daily_kb_research.v1',
   historical_PIT:false,RESEARCH_ONLY:true,production_allowed:false,buy_gate_updated:false,orders_sent:false,
   score_row_sha256:digest('f'),action_contract_sha256:digest('1'),
   row:{trade_date:20261207,hold_score:{kb_hold_score:value},cache_identity:{
    rules:{'a_share_kb_action_v1.json':digest('1')},
   }},
  });
  const controller=installSingleResearch(),read=id=>document.getElementById(id).textContent;
  controller.bindDay(day);
  controller.openSymbol('600060.SH','海信视像');
  assert.match(requests[0].url,/single-research\/600060\.SH/);
  controller.bindDay(structuredClone(day));
  assert.equal(requests[0].signal.aborted,false);
  requests[0].complete(score('600060.SH',3));
  await vi.waitFor(()=>assert.equal(read('kbSingleScore'),'持股评分：3/5'));
  assert.equal(window.location.search,'?mode=current&symbol=600060.SH');

  controller.openSymbol('600004.SH','白云机场');
  controller.openSymbol('600827.SH','百联股份');
  assert.equal(requests[1].signal.aborted,true);
  requests[1].complete(score('600004.SH',5));
  requests[2].complete(score('600827.SH',2));
  await vi.waitFor(()=>assert.equal(read('kbSingleScore'),'持股评分：2/5'));
  assert.match(window.location.search,/symbol=600827\.SH/);

  controller.openSymbol('600060.SH','海信视像');
  controller.bindDay({...day,revision:digest('9'),composite_publication_id:digest('9')});
  assert.equal(requests[3].signal.aborted,true);
  requests[3].complete(score('600060.SH',1));
  await new Promise(resolve=>setTimeout(resolve,0));
  assert.equal(read('kbSingleScore'),'');
 } finally {
  dom.window.close();
 }
});

test('exact archive links retain a supplied source revision and never fall back to a different publication', () => {
 const revision='b'.repeat(64),other='c'.repeat(64),source='2026-11-20',observation='2026-11-23';
 const newest=row(source,observation,other),old=row(source,observation,revision);
 const search='?source_date='+source+'&observation_date='+observation+'&revision='+revision;
 const intent=requestedEntry(search);
 const hydrated=resolveCatalogRequest(intent,[newest,old]);
 assert.equal(hydrated.entry,old);
 assert.equal(hydrated.intent.revision,revision);
 const url=new URL(entryUrl('http://localhost/workbench.html',hydrated.intent));
 assert.equal(url.searchParams.get('revision'),revision);
 const restored=requestedEntry(url.search);
 assert.equal(resolveCatalogRequest(restored,[newest,old]).entry,old);
 const noLongerVisible=resolveCatalogRequest(hydrated.intent,[newest]);
 assert.equal(noLongerVisible.entry,null);
 assert.equal(noLongerVisible.intent.revision,revision);
 const liveIntent=requestedEntry('?source_date='+source+'&observation_date='+observation);
 assert.equal(resolveCatalogRequest(liveIntent,[newest]).intent.revision,undefined);
 assert.equal(new URL(entryUrl('http://localhost/workbench.html'+search,{mode:'current'})).searchParams.has('revision'),false);
 assert.throws(()=>requestedEntry('?mode=current&revision='+revision));
});


test('an old explicit revision binds only through an exact safe day product independent of the current catalog', () => {
 const source='2026-12-07',observation='2026-12-08';
 const revision='aae0bc7a0d88b5558889ad8f0fc76883369a0387178df4cf1e73e63ee34f27be';
 const latest='dacb356806b2aa6b71910ab61fd8aca54dd52129f386c476ce2d92efc5250eea';
 const intent=requestedEntry('?source_date='+source+'&observation_date='+observation+'&revision='+revision);
 const exact={schema:'RESEARCH_SYSTEM_DAY_V1',source_date:source,observation_date:observation,revision,
  composite_publication_id:revision,generation:'b'.repeat(64),input_sha256:'c'.repeat(64),
  RESEARCH_ONLY:true,production_allowed:false,buy_gate_updated:false,orders_sent:false};
 assert.equal(resolveCatalogRequest(intent,[row(source,observation,latest)]).entry,null);
 const result=bindExplicitArchiveDay(intent,exact);
 assert.equal(result.entry.revision,revision);
 assert.equal(result.intent.revision,revision);
 for(const mismatch of [null,{...exact,revision:latest},{...exact,composite_publication_id:latest},
  {...exact,source_date:'2026-12-04'},{...exact,observation_date:'2026-12-09'},{...exact,orders_sent:true}]){
  const rejected=bindExplicitArchiveDay(intent,mismatch);
  assert.equal(rejected.entry,null);
  assert.equal(rejected.intent.revision,revision);
 }
});
