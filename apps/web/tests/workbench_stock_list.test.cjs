const assert = require('node:assert/strict');
const test = require('node:test');
const { JSDOM } = require('jsdom');

const panel = '../public/research-panel/workbench-host/';

test('normal candidate refresh keeps the physical click target and invokes the current row action', async () => {
  const { reconcileCandidateButtons } = await import(panel + 'dot/shell/stock-list.mjs');
  const { window } = new JSDOM('<div id="stocks"></div>');
  const list = window.document.getElementById('stocks');
  const clicked = [];
  function candidate(symbol, name, price) {
    const button = window.document.createElement('button');
    button.dataset.symbol = symbol;
    button.dataset.candidateRow = 'true';
    const identity = window.document.createElement('span');
    const label = window.document.createElement('strong');
    label.textContent = name;
    identity.append(label);
    if (price < 8.1) identity.append(window.document.createElement('small'));
    const quote = window.document.createElement('span');
    quote.textContent = String(price);
    button.append(identity, quote);
    button.onclick = () => clicked.push([symbol, price]);
    return button;
  }

  reconcileCandidateButtons(list, [
    candidate('300015.SZ', '爱尔眼科', 9),
    candidate('600827.SH', '百联股份', 8),
  ]);
  const oldButton = list.children[1];
  const pressTarget = oldButton.querySelector('strong');
  const earlierQuote = oldButton.lastElementChild;
  pressTarget.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true }));

  reconcileCandidateButtons(list, [
    candidate('300015.SZ', '爱尔眼科', 9),
    candidate('600827.SH', '百联股份', 8.1),
  ]);

  assert.equal(list.children[1], oldButton);
  assert.equal(list.children[1].querySelector('strong'), pressTarget);
  assert.equal(list.children[1].querySelector('small'), null);
  assert.equal(pressTarget.isConnected, true);
  assert.equal(list.children[1].lastElementChild, earlierQuote);
  assert.equal(earlierQuote.textContent, '8.1');
  pressTarget.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
  assert.deepEqual(clicked, [['600827.SH', 8.1]]);

  reconcileCandidateButtons(list, [candidate('300015.SZ', '爱尔眼科', 9)]);
  assert.equal(oldButton.isConnected, false);
});

test('an explicit stock choice replaces the stale symbol without changing exact date roles', async () => {
  const { stockSelectionUrl, requestedSelectionFromSearch } = await import(panel + 'entry-date.mjs');
  const source = 'https://example.test/research-panel/workbench.html?source_date=2026-11-20&observation_date=2026-11-23&symbol=300015.SZ#chart';
  const next = new URL(stockSelectionUrl(source, '600827.SH'));
  assert.equal(next.searchParams.get('source_date'), '2026-11-20');
  assert.equal(next.searchParams.get('observation_date'), '2026-11-23');
  assert.deepEqual(requestedSelectionFromSearch(next.search), { status: 'REQUESTED', symbol: '600827.SH' });
  assert.equal(next.hash, '#chart');
});
