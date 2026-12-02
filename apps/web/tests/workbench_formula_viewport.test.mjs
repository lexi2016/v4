import assert from 'node:assert/strict';
import test from 'node:test';
import {renderDailyChart} from '../public/research-panel/workbench-host/dot/shell/formula-daily-chart.mjs';

test('D35C original lines and candle count are repainted and announced for 60 and 120 bars', t => {
  const strokes = [];
  let rectangles = 0, disconnected = false;
  const context = {
    beginPath() {}, moveTo() {}, lineTo() {}, scale() {}, fillText() {},
    save() {}, restore() {}, rect() {}, clip() {},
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
  const original = Object.fromEntries(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, {configurable: true, value});
  t.after(() => {
    for (const [key, descriptor] of Object.entries(original)) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
    }
  });

  const rows = Array.from({length:120}, (_, i) => ({
    trade_date: new Date(Date.UTC(2026, 0, i+1)).toISOString().slice(0, 10).replaceAll('-', ''),
    open:10, high:12, low:9, close:11, volume:1000,
  }));
  const points = price => rows.map(({trade_date}) => ({trade_date, y:price}));
  const chart = {
    symbol:'603345.SH', source_date:'2026-04-30', rows, original_marks:{
      status:'READY', schema:'V4_WORKBENCH_ORIGINAL_D35C_MARKS_V1', symbol:'603345.SH', source_date:'2026-04-30',
      formula_sha256:'d35c9a30d7133420272ee5a2014f67ce64c0c7cd5a5ef9c16b846c025e2a05ac',
      engine_sha256:'ae4243ec9582055fb6f2ee796978ad20e17f9dee7a56388063cbdbcb56ef0d1c',
      sidecar:{sha256:'a'.repeat(64)}, unresolved_conditions:0, marks:[],
      lines:{白线:points('11.2'), 黄线:points('10.1')},
    },
  };
  const host = element('section');
  const viewports = [];
  const clear = renderDailyChart(host, chart, count => viewports.push(count));
  const [toolbar, canvas, status] = host.children;
  const [short, long] = toolbar.children;

  const assertViewport = count => {
    assert.equal(canvas.width, 850);
    assert.equal(canvas.height, 340);
    assert.equal(host.dataset.visibleRows, String(count));
    assert.match(status.textContent, new RegExp(`^${count}根 · `));
    assert.equal(short.attributes['aria-pressed'], String(count===60));
    assert.equal(long.attributes['aria-pressed'], String(count===120));
    assert.equal(rectangles, 2*count);
    assert.ok(strokes.includes('#FFFFFF'));
    assert.ok(strokes.includes('#FBCD2D'));
    rectangles = 0;
    strokes.length = 0;
  };

  assertViewport(120);
  short.onclick();
  assertViewport(60);
  long.onclick();
  assertViewport(120);
  assert.deepEqual(viewports, [120, 60, 120]);
  clear();
  assert.ok(disconnected);
  assert.deepEqual(host.dataset, {});
  assert.deepEqual(host.children, []);
});
