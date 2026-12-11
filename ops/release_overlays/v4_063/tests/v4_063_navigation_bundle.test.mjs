import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { createContext, runInContext } from "node:vm";

const bundlePath = process.env.V4_063_NAVIGATION_OVERLAY;
const firstDay = {
  navigation_date: "20261211",
  default_date: "20261211",
  publication_id: "a",
  calendar_generation: "calendar-before",
  display_generation: "display-before",
};

async function shell(fixed = false) {
  const bundle = await readFile(bundlePath, "utf8");
  const start = bundle.indexOf("let v=!1,X=0,Ke=!1;async function In(");
  const end = bundle.indexOf("return fs(async()=>", start);
  assert.ok(start >= 0 && end > start);
  const calls = { refreshes: 0, fetches: 0, sleeps: [] };
  const dateData = { value: firstDay };
  const selected = { value: firstDay.default_date };
  let result = firstDay;
  let now = Date.parse("2026-12-11T15:59:59.940Z");
  const context = createContext({
    Date: { now: () => now },
    setTimeout: (handler, delay) => {
      calls.sleeps.push({ handler, delay });
      return calls.sleeps.length;
    },
    D: dateData,
    R: { get value() { return dateData.value.publication_id; } },
    g: { value: fixed },
    _: selected,
    ue: 0,
    se: { value: false },
    ve: { get value() { return dateData.value.default_date; } },
    is: (value) => value.publication_id,
    Et: () => {},
    ut: () => { calls.refreshes += 1; },
    document: { visibilityState: "visible" },
    fetch: async (url, options) => {
      assert.equal(url, "/api/v1/runs/date-list");
      assert.equal(options.cache, "no-store");
      calls.fetches += 1;
      return { ok: true, json: async () => result };
    },
  });
  runInContext(`${bundle.slice(start, end)}\nKe=true;scheduleNavigationRefresh();`, context);
  return {
    calls, selected, dateData,
    async tick(next) {
      result = next;
      const scheduled = calls.sleeps.shift();
      now += scheduled.delay;
      scheduled.handler();
      await new Promise(setImmediate);
    },
  };
}

test("owner overlay follows the authoritative BJT day and same-day generation", { skip: !bundlePath }, async () => {
  const ui = await shell();
  assert.equal(ui.calls.sleeps[0].delay, 60);
  // No new committed day yet. The calendar advances, while Friday is still the effective published selection.
  const midnight = { ...firstDay, navigation_date: "20261212", calendar_generation: "after-midnight" };
  await ui.tick(midnight);
  assert.equal(ui.dateData.value.navigation_date, "20261212");
  assert.equal(ui.selected.value, "20261211");
  assert.equal(ui.calls.refreshes, 1);
  const advanced = { ...midnight, default_date: "20261212", publication_id: "b",
                     calendar_generation: "new-publication" };
  await ui.tick(advanced);
  assert.equal(ui.selected.value, "20261212");
  assert.equal(ui.calls.refreshes, 2);
  await ui.tick({ ...advanced, display_generation: "new-display" });
  assert.equal(ui.selected.value, "20261212");
  assert.equal(ui.calls.refreshes, 3);
});

test("owner overlay preserves an explicitly selected date", { skip: !bundlePath }, async () => {
  const ui = await shell(true);
  await ui.tick({ ...firstDay, navigation_date: "20261212", default_date: "20261212" });
  assert.equal(ui.selected.value, "20261211");
  assert.equal(ui.calls.fetches, 0);
  assert.equal(ui.calls.refreshes, 0);
});
