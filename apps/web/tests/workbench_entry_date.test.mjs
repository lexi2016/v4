// @vitest-environment node
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {test} from 'vitest';
import {entryUrl, requestedEntry, resolveCatalogRequest, requestedSelectionFromSearch, resolveRequestedSelection} from '../public/research-panel/workbench-host/entry-date.mjs';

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
  const request = requestedSelectionFromSearch('?symbol='+symbol);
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
 assert.equal(typeof (await import(dates.href)).requestedSelectionFromSearch, 'function');
});
