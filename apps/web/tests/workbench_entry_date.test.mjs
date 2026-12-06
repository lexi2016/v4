// @vitest-environment node
import assert from 'node:assert/strict';
import {test} from 'vitest';
import {entryUrl, requestedEntry, resolveCatalogRequest} from '../public/research-panel/workbench-host/entry-date.mjs';

const row = (source_date, observation_date, revision='a'.repeat(64)) => ({source_date, observation_date, revision});
const beforeSundayUtc = new Date('2026-12-05T16:01:00Z');
const current = requestedEntry('?mode=current');
const calendar = (date,status) => ({date,status,calendar_sha256:'b'.repeat(64)});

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
