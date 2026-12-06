// @vitest-environment node
import assert from 'node:assert/strict';
import {afterEach, test, vi} from 'vitest';
import {PARTIAL_POSITIVE_QFQ,renderDailyChart,validateDailyChart} from '../public/research-panel/workbench-host/dot/shell/formula-daily-chart.mjs';

afterEach(() => vi.unstubAllGlobals());

test('retains D35C anchors and per-date readings across label modes and candle windows', () => {
  const strokes = [];
  const labels = [];
  let rectangles = 0, dots = 0, triangles = 0, disconnected = false;
  const context = {
    beginPath() {}, moveTo() {}, lineTo() {}, scale() {}, fill() {},
    save() {}, restore() {}, rect() {}, clip() {}, strokeText() {},
    arc() { dots++; },
    closePath() { triangles++; },
    fillText(text) { labels.push(text); },
    measureText(text) { return {width:Array.from(text).length*11}; },
    fillRect() { rectangles++; },
    stroke() { strokes.push(this.strokeStyle); },
  };

  function element(tag) {
    return {
      tag, children: [], attributes: {}, style: {}, dataset: {},
      clientWidth: 850, clientHeight: 340,
      append(...nodes) { this.children.push(...nodes); },
      add(option) { this.append(option); },
      replaceChildren(...nodes) { this.children = nodes; },
      setAttribute(key, value) { this.attributes[key] = value; },
      getContext: () => context,
    };
  }
  const globals = {
    document: {createElement: element},
    Option: class { constructor(text, value) { Object.assign(this, {text, value}); } },
    ResizeObserver: class { observe() {} disconnect() { disconnected = true; } },
    window: {devicePixelRatio: 1},
  };
  for (const [key, value] of Object.entries(globals)) vi.stubGlobal(key, value);

  const rows = Array.from({length:120}, (_, i) => ({
    trade_date: new Date(Date.UTC(2026, 0, i+1)).toISOString().slice(0, 10).replaceAll('-', ''),
    open:10, high:12, low:9, close:11, volume:1000,
  }));
  const points = price => rows.map(({trade_date}) => ({trade_date, y:price}));
  const text = (index, payload, y, id=1) => ({
    trade_date:rows[index].trade_date, id, kind:'DRAWTEXT', payload, y, styles:['COLORGREEN'],
  });
  const icon = (index, payload) => ({
    trade_date:rows[index].trade_date, id:1, kind:'DRAWICON', payload, y:'10.25', styles:[],
  });
  const chart = {
    symbol:'603345.SH', source_date:'2026-04-30', rows, original_marks:{
      status:'READY', schema:'V4_WORKBENCH_ORIGINAL_D35C_MARKS_V1', symbol:'603345.SH', source_date:'2026-04-30',
      formula_sha256:'d35c9a30d7133420272ee5a2014f67ce64c0c7cd5a5ef9c16b846c025e2a05ac',
      engine_sha256:'ae4243ec9582055fb6f2ee796978ad20e17f9dee7a56388063cbdbcb56ef0d1c',
      sidecar:{sha256:'a'.repeat(64)}, unresolved_conditions:0, marks:[
        text(42,'卖点','11.95'), text(50,'B1','9.08'), text(70,'买点','11.32'),
        text(80,'B2','9.20'), text(84,'破前低','9.31'), text(90,'B3','10.71'),
        icon(96,'1'), icon(97,'2'), text(119,'守线','10.57123'), text(119,'买点','10.57123',2),
      ],
      lines:{白线:points('11.2'), 黄线:points('10.1')},
    },
  };
  const host = element('section');
  const viewports = [];
  const clear = renderDailyChart(host, chart, count => viewports.push(count));
  const [toolbar, markSummary, canvas, status, , marksReadout] = host.children;
  const [short, long, dateSelect, mode] = toolbar.children;

  const assertViewport = (count, markerCount) => {
    assert.equal(canvas.width, 850);
    assert.equal(canvas.height, 340);
    assert.equal(host.dataset.visibleRows, String(count));
    assert.match(status.textContent, new RegExp(`^${count}根 · `));
    assert.equal(short.attributes['aria-pressed'], String(count===60));
    assert.equal(long.attributes['aria-pressed'], String(count===120));
    assert.equal(rectangles, 2*count);
    assert.ok(strokes.includes('#FFFFFF'));
    assert.ok(strokes.includes('#FBCD2D'));
    assert.equal(dots+triangles, markerCount, 'every original mark in the window is drawn');
    assert.equal(host.dataset.visibleOriginalMarkCount, String(markerCount));
    assert.match(markSummary.textContent, new RegExp(`^原主图标记 ${markerCount} 个`));
    rectangles = 0;
    dots = 0;
    triangles = 0;
    strokes.length = 0;
  };

  assertViewport(120, 10);
  assert.equal(mode.textContent, '标注：全窗');
  assert.ok(labels.includes('卖点'), 'a visible earlier candle gets its label by default');
  assert.match(markSummary.textContent, /卖点 1.*B1 1.*买点 2.*破前低 1.*▲ 1.*▼ 1/);
  assert.match(marksReadout.textContent, /守线 @10\.57 \/ 买点 @10\.57.*白线 11\.20 \/ 黄线 10\.10/);
  labels.length = 0;
  mode.onclick();
  assertViewport(120, 10);
  assert.equal(mode.textContent, '标注：当前K线');
  assert.ok(!labels.includes('卖点'), 'current candle mode limits labels but keeps earlier anchors');
  assert.ok(labels.includes('守线'));
  short.onclick();
  assertViewport(60, 8);
  assert.doesNotMatch(markSummary.textContent, /卖点|B1/);
  mode.onclick();
  assertViewport(60, 8);
  assert.equal(mode.textContent, '标注：全窗');
  long.onclick();
  assertViewport(120, 10);
  assert.deepEqual(viewports, [120, 60, 120]);
  dateSelect.value = rows[42].trade_date;
  dateSelect.onchange();
  assert.match(marksReadout.textContent, /卖点 @11\.95/);
  clear();
  assert.ok(disconnected);
  assert.deepEqual(host.dataset, {});
  assert.deepEqual(host.children, []);
});

test('accepts only fresh positive bound rows for truncated QFQ display', () => {
  const digest = 'a'.repeat(64);
  const ref = {path:'v4_core://fixture',sha256:digest};
  const authority = {sha256:'b'.repeat(64),generation:'c'.repeat(64),input_sha256:'d'.repeat(64)};
  const day = {
    source_date:'2026-12-04', generation:digest, input_sha256:digest, numeric_manifest:ref,
    source_selector_sha256:digest, source_close_reference:{selector:ref,snapshot:ref},
    formula_groups:{artifact:{sha256:digest}}, authority_panel:authority,
  };
  const chart = {
    ...day, schema:'V4_WORKBENCH_DAILY_K_V1', symbol:'600060.SH', selector:ref, snapshot:ref,
    formula_group_sha256:digest, price_basis:'QFQ_ASOF_20261204',volume_basis:'QFQ_EVENT_VOLUME',
    historical_PIT:false, RESEARCH_ONLY:true, production_allowed:false,buy_gate_updated:false,orders_sent:false,
    rows:[{trade_date:'20261204',open:27,high:28,low:26,close:27.36,volume:1}],
    status:PARTIAL_POSITIVE_QFQ,
    cannot_confirm:['WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE'],
    d35c_coverage:{status:'CANNOT_CONFIRM'},
    truncation:{prefix:{rows:3,sha256:digest,prefix_sha256:digest},discarded_rows:2,positive_suffix_rows:1,
      last_nonpositive_date:'2026-12-03',authority_panel:{...authority}},
  };
  assert.equal(validateDailyChart(chart, day, chart.symbol), chart);
  assert.throws(() => validateDailyChart({...chart, rows:[{...chart.rows[0],low:0}]}, day, chart.symbol));
  assert.throws(() => validateDailyChart({...chart, original_marks:{}}, day, chart.symbol));
  assert.throws(() => validateDailyChart({...chart, truncation:{...chart.truncation,discarded_rows:1}}, day, chart.symbol));
  for (const key of ['sha256', 'generation', 'input_sha256']) {
    const truncation = {...chart.truncation, authority_panel:{...authority,[key]:'e'.repeat(64)}};
    assert.throws(() => validateDailyChart({...chart,truncation}, day, chart.symbol));
  }
  assert.throws(() => validateDailyChart(chart, {...day,authority_panel:undefined}, chart.symbol));
});
