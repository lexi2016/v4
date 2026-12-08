// @vitest-environment node
import assert from 'node:assert/strict';
import {afterEach, test, vi} from 'vitest';
import {PARTIAL_POSITIVE_QFQ,renderDailyChart,validateDailyChart} from '../public/research-panel/workbench-host/dot/shell/formula-daily-chart.mjs';

afterEach(() => vi.unstubAllGlobals());

test.each([false, true])('retains D35C anchors and viewport readings with complete projection %s', (useProjection) => {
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
    trade_date: new Date(useProjection ? Date.UTC(2026, 11, 7-119+i) : Date.UTC(2026, 0, i+1))
      .toISOString().slice(0, 10).replaceAll('-', ''),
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
  if (useProjection) {
    chart.source_date = chart.original_marks.source_date = '2026-12-07';
    chart.input_sha256 = chart.original_marks.input_sha256 =
      '4e2009341fee913bf9c2e946a18a800729fd34a89edc630c9d3fa07a3869b590';
    chart.selector = chart.original_marks.selector = {
      sha256:'b8f78a4d0d57803801d6098e3c4bd5255a4e07b74dd85d3e549970f706e38900',
    };
    chart.original_marks.source_sha256 = 'b'.repeat(64);
    const k = points('58');
    k.at(-1).y = '61';
    chart.original_display = {
      schema:'v4.workbench_bound_original_display.v1',
      sha256:'c17a3e4301ffd2acab3d66f66627d783abcc272342233eb96c279bf2eed9c0c2',
      authority_panel:{
        sha256:'e1983b31819fdc633d79543491868f31d3854726bb64c202a62ca883e7262e06',
        generation:'7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79',
        input_sha256:'20c6196298b7c51455f2947b8950e8821136a3217da6dab579c0c2396357740e',
      },
      prefix_file_sha256:'a'.repeat(64),
      source_sha256:'b'.repeat(64),
      indicators:{BBI:points('10.65'), K:k, D:points('52'), J:points('68')},
    };
  }
  const host = element('section');
  const viewports = [];
  const day = useProjection ? {source_date:chart.source_date,input_sha256:chart.input_sha256,
    source_selector_sha256:chart.selector.sha256,authority_panel:chart.original_display.authority_panel,
    original_display_asset:{sha256:chart.original_display.sha256,schema:chart.original_display.schema}} : null;
  const clear = renderDailyChart(host, chart, count => viewports.push(count), day);
  const [toolbar, markSummary, canvas, status, , marksReadout, kdjReadout, kdjCanvas] = host.children;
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
    if (useProjection) {
      assert.equal(kdjCanvas.attributes['aria-label'], '603345.SH 原公式 KDJ，数据截至 2026-12-07');
      assert.ok(strokes.includes('#71B8FF'));
      assert.ok(strokes.includes('#E3A2FF'));
      assert.match(marksReadout.textContent, /BBI 10\.65/);
      assert.match(kdjReadout.textContent, /K 61\.00 \/ D 52\.00 \/ J 68\.00/);
    } else assert.equal(kdjCanvas, undefined);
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
  if (useProjection) assert.match(kdjReadout.textContent, /K 58\.00 \/ D 52\.00 \/ J 68\.00/);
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

test.each([
  ['600060.SH',7119,2959,'2009-09-30',
    'ba0a68bc62ff5fda868e2d9769cc6019c70c847caddc7c20555816fbad437ebe',
    'fbdc1b7a6e1b3d7653cbb2b061882c1abf4afb36ffda171295c0e09522a33f91',
    '5f0e7984078cc0160c5af11834fab8136eae7770ff0b3f4f97614dd3320d5c0c',
    '27.11939606435397348927248888','27.06235767543859645614035088'],
  ['600827.SH',7798,1115,'1998-08-19',
    '8ad0466515e3220acd10c6a57896432216f2f8af9b4debf3323ab9277a2add85',
    '8fd1987955c79fbfe09697c9a1d6ba0337f6b2ff335c14584fef134a96b8aa8c',
    'a0282c56faec26042048eba7daec47f8c2808e73aa09aeb031b3f23ffa9dcec5',
    '7.418986528652128426649841304','7.574213659147869664317042608'],
])('truncated %s viewport admits only its full signed D35C overlay', (
  symbol,count,discarded,lastNonpositive,member,enginePrefix,sidecar,white,yellow,
) => {
  const digest = 'a'.repeat(64);
  const ref = {path:'v4_core://fixture',sha256:digest};
  const authority = {
    sha256:'e1983b31819fdc633d79543491868f31d3854726bb64c202a62ca883e7262e06',
    generation:'c'.repeat(64),input_sha256:'d'.repeat(64),
  };
  const day = {
    source_date:'2026-12-07',generation:digest,
    input_sha256:'4e2009341fee913bf9c2e946a18a800729fd34a89edc630c9d3fa07a3869b590',
    numeric_manifest:ref,source_selector_sha256:digest,source_close_reference:{selector:ref,snapshot:ref},
    formula_groups:{artifact:{sha256:digest}},authority_panel:authority,
  };
  const prefix = {
    rows:count,sha256:member,prefix_sha256:enginePrefix,
  };
  const chart = {
    ...day,schema:'V4_WORKBENCH_DAILY_K_V1',symbol,selector:ref,snapshot:ref,
    formula_group_sha256:digest,price_basis:'QFQ_ASOF_20261207',volume_basis:'QFQ_EVENT_VOLUME',
    historical_PIT:false,RESEARCH_ONLY:true,production_allowed:false,buy_gate_updated:false,orders_sent:false,
    rows:[{trade_date:'20261207',open:27,high:29,low:26,close:28.54,volume:1}],
    status:PARTIAL_POSITIVE_QFQ,cannot_confirm:['WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE'],
    d35c_coverage:{status:'CANNOT_CONFIRM'},
    truncation:{prefix,discarded_rows:discarded,positive_suffix_rows:count-discarded,last_nonpositive_date:lastNonpositive,
      authority_panel:authority},
  };
  const marks = {
    ...day,symbol:chart.symbol,selector:ref,snapshot:ref,formula_group_sha256:digest,
    price_basis:chart.price_basis,volume_basis:chart.volume_basis,
    schema:'V4_WORKBENCH_ORIGINAL_D35C_MARKS_V1',
    formula_sha256:'d35c9a30d7133420272ee5a2014f67ce64c0c7cd5a5ef9c16b846c025e2a05ac',
    engine_sha256:'ae4243ec9582055fb6f2ee796978ad20e17f9dee7a56388063cbdbcb56ef0d1c',
    status:'READY',sidecar:{sha256:sidecar},
    source_sha256:prefix.prefix_sha256,unresolved_conditions:0,marks:[],
    lines:{白线:[{trade_date:'20261207',y:white}],
      黄线:[{trade_date:'20261207',y:yellow}]},
  };
  const exact = {...chart,original_marks:marks};
  assert.equal(validateDailyChart(exact, day, chart.symbol), exact);
  assert.throws(() => validateDailyChart({...exact, original_display:{sha256:'0'.repeat(64),indicators:{}}},
                                        day, chart.symbol));
  for (const key of ['source_sha256','engine_sha256','formula_sha256']) {
    assert.throws(() => validateDailyChart({...chart,original_marks:{...marks,[key]:digest}}, day, chart.symbol));
  }
  assert.throws(() => validateDailyChart({...chart,original_marks:{...marks,sidecar:ref}}, day, chart.symbol));
  const otherSymbol = symbol === '600060.SH' ? '600827.SH' : '600060.SH';
  for (const changed of [otherSymbol,'600004.SH']) {
    assert.throws(() => validateDailyChart({...chart,symbol:changed,original_marks:{...marks,symbol:changed}},
                                         day, changed));
  }
  assert.throws(() => validateDailyChart({...chart,original_marks:{...marks,lines:{...marks.lines,白线:[]}}},
                                       day, chart.symbol));
});
