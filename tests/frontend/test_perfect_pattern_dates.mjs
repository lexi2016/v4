import assert from 'node:assert/strict';
import test from 'node:test';
import {perfectPatternQuery} from '../../apps/web/public/research-panel/workbench-host/dot/shell/perfect-pattern.mjs';

test('perfect pattern stays on the exact selected close or observation session',()=>{
  const today='2026-12-01';
  assert.deepEqual(perfectPatternQuery({entry:{source_date:'2026-11-27'},intent:{mode:'latest'}},today),
    {close_date:'2026-11-27'});
  assert.deepEqual(perfectPatternQuery({entry:null,intent:{mode:'observation',observation_date:today}},today),
    {observation_date:today});
  assert.deepEqual(perfectPatternQuery({entry:null,intent:{mode:'source',source_date:'2026-11-30'}},today),
    {close_date:'2026-11-30'});
  assert.deepEqual(perfectPatternQuery({entry:null,intent:{mode:'current'}},today),{observation_date:today});
  assert.equal(perfectPatternQuery({entry:null,intent:{}},today),null);
});
