import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/vue";
import { defineComponent, nextTick } from "vue";
import { afterEach, expect, it, vi } from "vitest";

import { useAppShell } from "./useAppShell";

const date = "20261201";
const a = "a".repeat(64);
const b = "b".repeat(64);
const flags = { RESEARCH_ONLY: true, write_performed: false, production_allowed: false, buy_gate_updated: false, orders_sent: false };
const json = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
const missing = { ok: false, status: 404, json: async () => ({ detail: "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE" }) };

function stagedReply() {
  let resolve!: (value: ReturnType<typeof json>) => void;
  const promise = new Promise<ReturnType<typeof json>>((done) => { resolve = done; });
  return { promise, resolve };
}
function catalog(pin: string) {
  return { publication_id: pin, source_scope: "COMMITTED_PUBLICATION_REFERENCES", system_date: date,
    default_date: date, dates: [date], stage_dates: [date], future_target_dates: [] };
}
function pool(pin: string, label: string) {
  return { ...flags, publication_id: pin, trade_date: date, requested_date: date, selected_date: date,
    data_status: "READY", write_policy: "read_only", rows: [{ symbol: "600001.SH", name: label }], blocking_reasons: [] };
}
function stage(pin: string, id: string, label: string) {
  return { ...flags, publication_id: pin, trade_date: date, stage_id: id, status: "READY",
    stage: { stage_id: id, status: "READY", display_status: label },
    unified_rows: [], selected_a_rows: 0, selected_hk_rows: null, selected_total_rows: null };
}
function batch(pin: string, ids: string[]) {
  return { ...flags, publication_id: pin, trade_date: date, schema_version: "v4.stage_timeline_batch.v1",
    stages: Object.fromEntries(ids.map((id) => [id, stage(pin, id, "timeline")])) };
}

const Harness = defineComponent({
  setup: useAppShell,
  template: `<div>
    <button @click="goToday">当前版本</button><button @click="loadCloseReview('A')">收盘复盘</button>
    <output data-testid="pin">{{ viewPublicationId }}</output>
    <output data-testid="pool">{{ pool?.rows[0]?.name || loadError }}</output>
    <output data-testid="stage">{{ stageWorkbench?.stage?.display_status || stageError }}</output>
    <output data-testid="timeline">{{ timelineStageStatus('STAGE_0930_0935') }}</output>
    <output data-testid="review">{{ closeReviewPayload?.trade_date || closeReviewError }}</output>
  </div>`,
});
const text = (id: string) => screen.getByTestId(id).textContent;
const isBusiness = (url: URL) => /preselection-pools|\/stage$|stage-batch|\/review$/.test(url.pathname);

afterEach(() => {
  cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); window.history.replaceState({}, "", "/");
});

it("threads one bootstrap pin through concurrent pool, stage, timeline and review after the server advances", async () => {
  let head = a;
  const held = stagedReply();
  const calls: URL[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const request = new URL(url, window.location.origin);
    calls.push(request);
    const pin = request.searchParams.get("publication_id") ?? head;
    const route = request.pathname;
    if (route.endsWith("/date-list")) return json(catalog(head));
    if (route.endsWith("/preselection-pools")) return json(pool(pin, "预选池 A"));
    if (route.endsWith("/stage")) return held.promise;
    if (route.endsWith("/stage-batch")) return json(batch(pin, request.searchParams.get("stages")!.split(",")));
    if (route.endsWith("/review")) return json({
      ...flags, publication_id: pin, trade_date: date,
      market_reviews: {
        A: { status: "CANNOT_CONFIRM", big_picture: [], mainlines: [], core_stocks: [], observation_pool: [],
          next_day_trigger_tree: [], quality_gate: [] },
        HK: { status: "CANNOT_CONFIRM" },
      },
    });
    return missing;
  }));
  render(Harness);
  await waitFor(() => expect(text("pool")).toBe("预选池 A"));
  await waitFor(() => expect(calls.filter(isBusiness)).toHaveLength(2));
  head = b;
  held.resolve(json(stage(a, "STAGE_0925", "阶段 A")));
  await waitFor(() => expect(text("timeline")).toBe("READY"));
  expect(text("stage")).toBe("阶段 A");
  await fireEvent.click(screen.getByText("收盘复盘"));
  await waitFor(() => expect(text("review")).toBe(date));
  expect(calls.filter(isBusiness).map((url) => url.searchParams.get("publication_id"))).toEqual([a, a, a, a]);
  expect(calls.some((url) => url.pathname === "/api/v4/research/dates")).toBe(false);
});

it("replaces a same-day view together and rejects late responses from an older pin", async () => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  let head = a;
  const oldPool = stagedReply();
  const oldStage = stagedReply();
  const calls: URL[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const request = new URL(url, window.location.origin);
    calls.push(request);
    const pin = request.searchParams.get("publication_id") ?? head;
    if (request.pathname.endsWith("/date-list")) return json(catalog(head));
    if (request.pathname.endsWith("/preselection-pools")) return pin === a ? oldPool.promise : json(pool(b, "预选池 B"));
    if (request.pathname.endsWith("/stage")) return pin === a ? oldStage.promise : json(stage(b, request.searchParams.get("stage")!, "阶段 B"));
    if (request.pathname.endsWith("/stage-batch")) return json(batch(b, request.searchParams.get("stages")!.split(",")));
    return missing;
  }));
  render(Harness);
  await waitFor(() => expect(calls.filter(isBusiness)).toHaveLength(2));
  head = b;
  await fireEvent.click(screen.getByText("当前版本"));
  await waitFor(() => expect(text("pool")).toBe("预选池 B"));
  await waitFor(() => expect(text("timeline")).toBe("READY"));
  oldPool.resolve(json(pool(a, "旧预选池")));
  oldStage.resolve(json(stage(a, "STAGE_0925", "旧阶段")));
  await nextTick();
  expect(text("pool")).toBe("预选池 B");
  expect(text("stage")).toBe("阶段 B");
  expect(text("pin")).toBe(b);
  expect(calls.filter(isBusiness).map((url) => url.searchParams.get("publication_id"))).toEqual([a, a, b, b, b]);
});

it("never retries unpinned after unknown or mismatched exact responses", async () => {
  const calls: URL[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const request = new URL(url, window.location.origin);
    calls.push(request);
    if (request.pathname.endsWith("/date-list")) return json(catalog(a));
    if (request.pathname.endsWith("/preselection-pools")) return json(pool(b, "不应显示"));
    return missing;
  }));
  render(Harness);
  await waitFor(() => expect(text("pool")).toContain("数据发布版本不一致"));
  await waitFor(() => expect(text("stage")).toBe("阶段工作台读取失败。"));
  expect(calls.filter(isBusiness).map((url) => url.searchParams.get("publication_id"))).toEqual([a, a]);
});

it("blocks business requests when the native catalogue declares an invalid pin", async () => {
  const fetcher = vi.fn(async (url: string) => url.includes("date-list") ? json(catalog("wrong")) : missing);
  vi.stubGlobal("fetch", fetcher);
  render(Harness);
  await waitFor(() => expect(text("pool")).toContain("数据发布版本 CANNOT_CONFIRM"));
  expect(fetcher.mock.calls.every(([url]) => !isBusiness(new URL(url, window.location.origin)))).toBe(true);
});
