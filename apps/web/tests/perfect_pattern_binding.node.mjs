import assert from 'node:assert/strict';
import {test} from 'node:test';
import {loadPerfectPattern} from '../public/research-panel/workbench-host/dot/shell/perfect-pattern-left.mjs';

const base = '/api/v4/research/workbench';
const close = '2026-12-01';
const observation = '2026-12-02';
const revision = 'a'.repeat(64);
const version = 'b'.repeat(64);
const hashes = {report: 'c'.repeat(64), result: 'd'.repeat(64), script: 'e'.repeat(64)};
const owner = '1'.repeat(64), input = '2'.repeat(64);
const day = {source_date: close, observation_date: observation};
const view = {
  status: 'READY', close_date: close, observation_date: observation,
  source_generation: owner, input_sha256: input, RESEARCH_ONLY: true, NO_GO: true, FIT: 0, orders: 0,
  files: Object.fromEntries(Object.entries(hashes).map(([kind, sha256]) => [kind, {sha256}])),
  counts: {core: 1, reserve: 0, risk_unknown: 0},
};
const original = {
  used_date: '20261201', date_fallback: false,
  source: {next_trading_session: '20261202', generation_id: owner, input_sha256: input},
  groups: {matches: [{code: '600001.SH', name: '样本', tier: 'CORE_LE35', risk_status: 'CLEAR', close: 10,
    close_change: 0.02}], unknown: []},
};

function useResponses(manifest) {
  const seen = [];
  return {seen, async load(url) {
    seen.push(new URL(url, 'https://test.invalid'));
    return seen.length === 1 ? manifest : original;
  }};
}

test('bound left list and three exact original URLs retain the day pin', async () => {
  const original_base = `${base}/days/${close}/perfect-pattern/original`;
  const {seen, load} = useResponses({...view, original_base, revision, publication_version: version});
  const result = await loadPerfectPattern(base, {...day, composite_publication_id: revision}, load);
  assert.equal(result.rows[0].symbol, '600001.SH');
  assert.equal(seen[0].searchParams.get('close_date'), close);
  assert.equal(seen[0].searchParams.get('observation_date'), observation);
  assert.equal(seen[0].searchParams.get('revision'), revision);
  assert.equal(seen[1].searchParams.get('revision'), revision);
  assert.deepEqual(result.links.map(([, url]) => {
    const target = new URL(url, 'https://test.invalid');
    return [target.pathname.split('/').at(-1), target.searchParams.get('sha256'), target.searchParams.get('revision')];
  }), Object.entries(hashes).map(([kind, sha256]) => [kind, sha256, revision]));
});

test('a moved or unbound manifest is rejected before the original is fetched', async () => {
  for (const manifest of [view, {...view, revision: version, publication_version: version}]) {
    const {seen, load} = useResponses(manifest);
    await assert.rejects(loadPerfectPattern(base, {...day, composite_publication_id: revision}, load),
      /PERFECT_PATTERN_REVISION_UNBOUND/);
    assert.equal(seen.length, 1);
  }
});

test('the deliberate unpinned legacy reader retains its established URL family', async () => {
  const {seen, load} = useResponses(view);
  const result = await loadPerfectPattern(base, day, load);
  assert.equal(result.rows.length, 1);
  assert.equal(seen[0].searchParams.has('revision'), false);
  assert.equal(seen[1].pathname, `${base}/perfect-pattern/${close}/original/result`);
  assert.equal(seen[1].searchParams.has('revision'), false);
});
