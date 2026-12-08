const assert = require('node:assert/strict');
const test = require('node:test');
const { JSDOM } = require('jsdom');
const { readFile } = require('node:fs/promises');
const { resolve } = require('node:path');

const panel = resolve(__dirname, '../public/research-panel');
const hash = character => character.repeat(64);
const source = '2026-11-20';
const observation = '2026-11-23';
const revision = hash('a');
const generation = hash('b');
const safe = { RESEARCH_ONLY: true, production_allowed: false, buy_gate_updated: false, orders_sent: false };
const identity = {
  ...safe, source_date: source, observation_date: observation,
  generation, revision, composite_publication_id: revision, input_sha256: hash('c'),
};
const stripe = {
  ...identity, numeric_manifest: { sha256: hash('d') },
  rows: [{ symbol: '600827.SH', eligible_candidate: true, enriched_display_name: '百联股份' }],
  source_close_reference: {
    ...identity, quote_role: 'SOURCE_DATE_CLOSE_REFERENCE',
    rows: { '600827.SH': { price: 9.05 } },
  },
};
const closed = { ...identity, symbol: '600827.SH', status: 'MATERIALIZED' };

async function visit(t, params, stock = closed, archive = stripe) {
  const root = process.env.V4_LEGACY_ARCHIVE_BASELINE_DIR ?? panel;
  const [html, program] = await Promise.all([
    readFile(resolve(root, 'legacy-daily.html'), 'utf8'),
    readFile(resolve(root, 'legacy-daily.mjs'), 'utf8'),
  ]);
  const { window } = new JSDOM(html, {
    url: 'http://127.0.0.1:18874/research-panel/legacy-daily.html?' + params,
    runScripts: 'outside-only',
  });
  const urls = [];
  window.fetch = async (path, options) => {
    urls.push({ url: new URL(path, window.location.href), options });
    return { ok: true, json: async () => (path.includes('single-research/') ? stock : archive) };
  };
  t.after(() => window.close());
  window.eval(program);
  await new Promise(resolve => setTimeout(resolve, 0));
  return { get: id => window.document.getElementById(id), urls, window };
}

test('archive GETs and return charts use the exact composite revision and date roles', async t => {
  const { get, urls, window } = await visit(t, 'date=' + source + '&revision=' + revision);
  assert.equal(urls.length, 2);
  assert.ok(urls[0].url.pathname.endsWith('/days/' + source));
  assert.equal(urls[0].url.searchParams.get('revision'), revision);
  assert.ok(urls[1].url.pathname.endsWith('/single-research/600827.SH'));
  assert.equal(urls[1].url.searchParams.get('revision'), revision);
  assert.equal(get('archiveName').textContent, '600827.SH · 百联股份');
  assert.match(get('archiveStockStatus').textContent, /已物化/);
  assert.match(get('archiveQuote').textContent, /9.05/);
  const chart = new URL(get('archiveChart').href, window.location.href);
  assert.equal(chart.searchParams.get('source_date'), source);
  assert.equal(chart.searchParams.get('observation_date'), observation);
  assert.equal(chart.searchParams.get('revision'), revision);
  assert.equal(chart.searchParams.get('symbol'), '600827.SH');
});

test('archive rejects a returned record from a different revision', async t => {
  const { get } = await visit(t, 'date=' + source, { ...closed, revision: hash('e'), composite_publication_id: hash('e') });
  assert.match(get('archiveStockStatus').textContent, /CANNOT_CONFIRM/);
  assert.equal(get('archiveQuote').textContent, '');
});

test('malformed or multiple date pins fail before any request', async t => {
  const { get, urls } = await visit(t, 'date=' + source + '&revision=' + revision + '&revision=' + hash('e'));
  assert.equal(urls.length, 0);
  assert.match(get('archiveStatus').textContent, /CANNOT_CONFIRM/);
});
