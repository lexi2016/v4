import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';

const app = process.argv[2];
const host = resolve(app, 'rollup-workbench-ui/research-panel/workbench-host');
const entry = await import(pathToFileURL(resolve(host, 'entry-date.mjs')));
const bindings = [
  ['bootstrap.mjs', '/context?', 'day'],
  ['bootstrap.mjs', '/f10/', 'day'],
  ['bootstrap.mjs', '/company/', 'identity'],
  ['kb-single-stock.mjs', '/single-research/', 'bound'],
];
const legacy = {source_date: '2026-12-04', generation: 'a'.repeat(64), input_sha256: 'b'.repeat(64)};
const day = {...legacy, source_date: '2026-12-08', revision: 'c'.repeat(64), composite_publication_id: 'c'.repeat(64)};
const identity = {source_date: day.source_date, generation: day.generation, input_sha256: day.input_sha256};

for (const [file, route, input] of bindings) {
  const lines = readFileSync(resolve(host, file), 'utf8').split('\n');
  const at = lines.findIndex(text => text.includes(route) && text.includes('new URLSearchParams({revision'));
  assert.ok(at >= 0, `${file} missing actual ${route} request`);
  let expression = lines[at].match(/new URLSearchParams\(\{revision(?::([^}]+))?\}\)/)?.[1] ?? 'revision';
  if (/^\w+$/.test(expression)) {
    const assignment = new RegExp(`const ${expression}=([^;]+);`);
    expression = lines.slice(Math.max(0, at - 10), at + 1).reverse().map(line => line.match(assignment)?.[1]).find(Boolean);
  }
  assert.ok(expression, `${file} missing revision for ${route}`);
  const revision = new Function('day', 'bound', 'identity', 'activeDay', 'workbenchRequestRevision', `return ${expression}`);
  assert.equal(revision(day, day, identity, day, entry.workbenchRequestRevision), day.revision, `${file} ${route}`);
  assert.equal(revision(legacy, legacy, legacy, legacy, entry.workbenchRequestRevision), legacy.generation, `${input} legacy`);
  if (input === 'identity') {
    assert.equal(revision(day, day, {...identity, input_sha256: '0'.repeat(64)}, day, entry.workbenchRequestRevision), day.generation);
  }
}

console.log('4 installed auxiliary calls use exact compound revision and preserve legacy requests');
