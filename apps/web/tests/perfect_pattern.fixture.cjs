const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');

const shaPattern = /^[0-9a-f]{64}$/;
const artifacts = ['report', 'result', 'script'];
const manifestPath = '/api/v4/research/workbench/perfect-pattern';
const hash = data => createHash('sha256').update(data).digest('hex');
const canonical = value => value !== null && typeof value === 'object'
  ? '{' + Object.keys(value).sort().map(key => `${JSON.stringify(key)}: ${canonical(value[key])}`).join(', ') + '}'
  : JSON.stringify(value);

// Seed only from the published, already authorized 82-stock source. A browser
// fixture may stamp a simulated workbench pin, never alter the originals.
async function pinnedPerfectPattern(request, origin, day, pins) {
  const close = day.source_date, observation = day.observation_date;
  assert.equal(close, '2026-12-01');
  assert.equal(observation, '2026-12-02');
  assert.ok(shaPattern.test(day.revision));
  const originalBase = `/api/v4/research/workbench/days/${close}/perfect-pattern/original`;
  const realPath = new URL(manifestPath, origin);
  realPath.search = new URLSearchParams({close_date: close, observation_date: observation, revision: day.revision});
  const response = await request.get(realPath.href, {maxRedirects: 0});
  assert.ok(response.ok(), `Fixture manifest ${response.status()}`);
  const manifest = await response.json();
  assert.ok(['READY', 'PARTIAL'].includes(manifest.status));
  assert.equal(manifest.close_date, close);
  assert.equal(manifest.observation_date, observation);
  assert.ok(manifest.RESEARCH_ONLY && manifest.NO_GO && manifest.FIT === 0 && manifest.orders === 0);
  const files = manifest.files;
  assert.deepEqual(Object.keys(files).sort(), artifacts);
  const upstream = manifest.original_base ?? `${manifestPath}/${close}/original`;
  assert.ok([originalBase, `${manifestPath}/${close}/original`].includes(upstream));
  const originals = new Map(await Promise.all(artifacts.map(async kind => {
    const {sha256, bytes} = files[kind];
    assert.ok(shaPattern.test(sha256) && Number.isSafeInteger(bytes) && bytes > 0 && bytes <= 9_000_000);
    const url = new URL(`${upstream}/${kind}`, origin);
    url.search = new URLSearchParams({sha256, revision: day.revision});
    const exact = await request.get(url.href, {maxRedirects: 0});
    assert.ok(exact.ok(), `Fixture ${kind} ${exact.status()}`);
    const body = await exact.body();
    assert.equal(body.length, bytes);
    assert.equal(hash(body), sha256);
    return [kind, body];
  })));
  const raw = JSON.parse(originals.get('result'));
  assert.equal(raw.used_date, '20261201');
  assert.equal(raw.source.next_trading_session, '20261202');
  assert.equal(raw.source.generation_id, manifest.source_generation);
  assert.equal(raw.source.input_sha256, manifest.input_sha256);
  assert.equal(raw.date_fallback, false);
  assert.equal(raw.groups.matches.length + raw.groups.unknown.length, 82);
  const publication_version = hash(canonical(files) + '\n');
  if (manifest.publication_version !== undefined) assert.equal(manifest.publication_version, publication_version);

  const reads = [];
  const fixture = {reads, responseRevision: null, async intercept(route, url) {
    const kind = url.pathname.startsWith(originalBase + '/') ? url.pathname.slice(originalBase.length + 1) : null;
    const legacy = url.pathname.startsWith(`${manifestPath}/${close}/original/`);
    if (kind === null && !legacy && url.pathname !== manifestPath) return false;
    const revision = url.searchParams.get('revision');
    reads.push({kind: kind ?? 'manifest', revision});
    if (legacy || !pins.has(revision)) {
      await route.fulfill({status: 404, json: {detail: 'SIMULATED_PERFECT_PATTERN_PIN_REQUIRED'}});
    } else if (kind === null) {
      assert.equal(url.searchParams.get('close_date'), close);
      assert.equal(url.searchParams.get('observation_date'), observation);
      await route.fulfill({json: {...manifest, original_base: originalBase, publication_version,
        revision: fixture.responseRevision ?? revision}});
    } else if (!originals.has(kind) || url.searchParams.get('sha256') !== files[kind].sha256) {
      await route.fulfill({status: 412, json: {detail: 'SIMULATED_PERFECT_PATTERN_ORIGINAL_PIN_MISMATCH'}});
    } else {
      await route.fulfill({contentType: 'application/octet-stream', body: originals.get(kind)});
    }
    return true;
  }};
  return fixture;
}

module.exports = {pinnedPerfectPattern};
