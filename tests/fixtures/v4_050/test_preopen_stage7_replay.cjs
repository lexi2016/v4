const assert = require('node:assert/strict');
const {test} = require('node:test');

// Load the exact patched renderer selected by the release test, not a live page.
const {readFileSync} = require('node:fs');
const Module = require('node:module');
const moduleFile = process.env.V4_EXACT_PREOPEN_RENDERER;
const renderer = new Module(moduleFile, module);
renderer._compile(readFileSync(moduleFile, 'utf8') + '\nmodule.exports.verifyStage7 = verifyStage7;', moduleFile);
const {verifyStage7} = renderer.exports;
const source = '2026-12-09', target = '2026-12-10', pin = 'a'.repeat(64);
const reason = 'D1_STAGE7_SHARED_REPLAY_DISPLAY_ONLY';

function inputs() {
  const source_binding = {
    role: 'VERIFIED_D1_STAGE7_REPLAY', signal_date: source, target_date: target,
    natural_carry_verified: false, stage_selection_eligible: false,
    source_sha256: 'b'.repeat(64), artifact_sha256: 'c'.repeat(64),
    manifest_sha256: 'd'.repeat(64), receipt_sha256: 'e'.repeat(64),
  };
  const entry = {pool_id:'a_d1_stage7_fenshi_review_pool', pool_size:502,
    data_origin:'VERIFIED_SHARED_PRESELECTION_DISPLAY', cannot_confirm:[reason], source_binding,
    rows:[{market:'A', symbol:'000156.SZ', signal_date:source, target_date:target,
      stage_selection_eligible:false}]};
  const snapshot = {publication_id:pin, selected_date:'20261210',
    shared_d1_display:{stage7_native_product_bound:false},
    pools:[entry, {pool_id:'a_share_main_pool',rows:[{}]}]};
  const shown = [];
  const locator = {first:()=>locator, waitFor:async()=>{}, locator:()=>locator,
    getByRole:()=>({count:async()=>0}), getByText:(label)=>{shown.push(label);return locator;}};
  const page = {goto:async()=>{}, getByText:()=>locator};
  const read = async()=>({ok:true, status:200, body_base64:Buffer.from(JSON.stringify(snapshot)).toString('base64')});
  return {entry, snapshot, page, read, shown};
}

test('authentic replay remains visible without certifying a natural Stage7 carry', async()=>{
  const {page,read,shown}=inputs();
  const result = await verifyStage7(page,read,source,target,pin);
  assert.equal(result.status, 'GAP_ONLY');
  assert.equal(result.reason, reason);
  assert.equal(result.rows, 502);
  assert.ok(shown.includes('000156'));
});

test('wrong market, date, seal, or native marker cannot be labeled a verified replay', async()=>{
  for(const corrupt of [
    ({entry})=>entry.rows[0].market='HK',
    ({entry})=>entry.source_binding.signal_date='2026-12-08',
    ({entry})=>entry.source_binding.receipt_sha256='unknown',
    ({snapshot})=>snapshot.shared_d1_display.stage7_native_product_bound=true,
  ]) {
    const fixture=inputs();
    corrupt(fixture);
    await assert.rejects(verifyStage7(fixture.page,fixture.read,source,target,pin), /D1_STAGE7_SOURCE_BINDING_INVALID/);
  }
});

test('explicitly unbound native marker cannot be promoted by raw-looking row fields', async()=>{
  const {entry,page,read} = inputs();
  entry.source_binding.role='A_SHARE_1MIN_STAGE_1445_1500';
  entry.rows[0].data_cutoff=source+'T14:55:00+08:00';
  await assert.rejects(verifyStage7(page,read,source,target,pin), /D1_STAGE7_SOURCE_BINDING_INVALID/);
});
