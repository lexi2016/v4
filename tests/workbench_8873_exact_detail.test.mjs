import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const sourcePath = process.env.V4_8873_DETAIL_TEST_ASSET;
const dayPath = process.env.V4_8873_DETAIL_TEST_DAY;
const options = { skip: !(sourcePath && dayPath) && "Provide the sealed static asset and exact-day fixture paths" };

async function inputs() {
  const source = await readFile(sourcePath, "utf8");
  const start = source.indexOf("export function requestedSelectionFromSearch");
  const end = source.indexOf("let projections=", start);
  assert.ok(start >= 0 && end > start);
  const selectors = await import("data:text/javascript;base64," + Buffer.from(source.slice(start, end)).toString("base64"));
  return { selectors, day: JSON.parse(await readFile(dayPath, "utf8")) };
}

test("legacy deep links open independently bound details while preserving the actual 56 candidate rows", options, async () => {
  const { selectors, day } = await inputs();
  assert.equal(day.scope_count, 56);
  assert.equal(day.rows.length, 56);
  const originalRows = JSON.stringify(day.rows);
  const details = selectors.boundObservationDetails?.(day) ?? [];
  for (const [symbol, name] of [["600004.SH", "白云机场"], ["600060.SH", "海信视像"]]) {
    const request = selectors.requestedSelectionFromSearch("?mode=current&symbol=" + symbol);
    const result = selectors.resolveRequestedSelection(day.rows, request, details);
    assert.equal(result.status, "EXACT_DETAIL", symbol);
    assert.deepEqual(result.row, { symbol, name });
    assert.equal(result.index, -1);
    assert.deepEqual(selectors.boundObservationDetails(day, name), [{ symbol, name }]);
    assert.deepEqual(selectors.boundObservationDetails(day, symbol.toLowerCase()), [{ symbol, name }]);
  }
  const candidate = selectors.resolveRequestedSelection(day.rows, { status: "REQUESTED", symbol: "600827.SH" }, details);
  assert.equal(candidate.status, "MATCHED");
  assert.equal(candidate.row.symbol, "600827.SH");
  assert.equal(JSON.stringify(day.rows), originalRows);
  assert.equal(details.length, 2);
});

test("the detail directory refuses unbound symbols, invalid names, and missing date data", options, async () => {
  const { selectors, day } = await inputs();
  const details = selectors.boundObservationDetails?.(day) ?? [];
  const unknown = selectors.resolveRequestedSelection(day.rows, { status: "REQUESTED", symbol: "000001.SZ" }, details);
  assert.equal(unknown.status, "NOT_FOUND");
  assert.deepEqual(selectors.boundObservationDetails?.({ ...day, stock_detail_names: null }) ?? [], []);
  assert.deepEqual(selectors.boundObservationDetails?.({ ...day, stock_detail_names: { "600004.SH": "" } }) ?? [], []);
  assert.deepEqual(selectors.boundObservationDetails?.({ ...day, formula_groups: null }) ?? [], []);
});
