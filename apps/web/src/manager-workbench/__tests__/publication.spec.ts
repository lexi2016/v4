import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/vue";
import { defineComponent } from "vue";
import { createWorkbenchApi } from "../api";
import { useWorkbench } from "../useWorkbench";

const oldPin = "a".repeat(64);
const newPin = "b".repeat(64);
const catalogPath = "/api/v1/runs/date-list";
const defaultCatalogPath = catalogPath + "?date=20261201&manager_run_id=";
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const catalog = (publication_id: string) => json({ publication_id, source_scope: "COMMITTED_PUBLICATION_REFERENCES" });
function business(publication_id: string) {
  return json({ schema_version: "v4.manager_workbench.v1", state: "CANNOT_CONFIRM", data: null, gaps: [],
    RESEARCH_ONLY: true, production_allowed: false, buy_gate_updated: false, orders_sent: false, publication_id });
}
function mount(path = "/manager-selection/?date=20261201") {
  window.history.replaceState({}, "", path);
  let view!: ReturnType<typeof useWorkbench>;
  render(defineComponent({
    setup() { view = useWorkbench(); return view; },
    template: '<span data-testid="day">{{ day?.publication_id }}{{ dayError }}</span>',
  }));
  return view;
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("pins parallel recommendation and history views even when the head changes after capture", async () => {
  let release!: (response: Response) => void;
  let head = oldPin;
  const pending = new Promise<Response>((resolve) => { release = resolve; });
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    calls.push(path);
    if (path === defaultCatalogPath) return pending;
    const url = new URL(path, window.location.origin);
    return business(url.searchParams.get("publication_id") || head);
  }));
  const view = mount();
  const history = view.loadHistory();
  expect(calls).toEqual([defaultCatalogPath]);
  release(catalog(oldPin));
  head = newPin;
  await history;
  await waitFor(() => expect(screen.getByTestId("day").textContent).toBe(oldPin));
  expect(view.history.value?.publication_id).toBe(oldPin);
  expect(calls.slice(1).map((path) => {
    const url = new URL(path, window.location.origin);
    expect(url.searchParams.get("publication_id")).toBe(oldPin);
    return url.pathname.split("/").pop();
  }).sort()).toEqual(["US_MAPPING", "history"]);
});

it("rejects a body from a different generation and makes no unpinned data retry", async () => {
  const mock = vi.fn(async (input: RequestInfo | URL) =>
    String(input) === defaultCatalogPath ? catalog(oldPin) : business(newPin));
  vi.stubGlobal("fetch", mock);
  mount();
  await waitFor(() => expect(screen.getByTestId("day").textContent).toContain("数据发布版本不一致"));
  expect(mock.mock.calls).toHaveLength(2);
  expect(String(mock.mock.calls[1][0])).toContain("publication_id=" + oldPin);
});

it("keeps the exact historical run selector and fails closed when that selector is unavailable", async () => {
  const runId = "c".repeat(64);
  const mock = vi.fn(async (_input: RequestInfo | URL) => json({ detail: "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE" }, 404));
  vi.stubGlobal("fetch", mock);
  const view = mount("/manager-selection/?date=20261201&run_id=" + runId);
  await waitFor(() => expect(view.dayError.value).toContain("数据发布版本目录读取失败"));
  expect(mock.mock.calls.map(([path]) => String(path))).toEqual([catalogPath + "?date=20261201&manager_run_id=" + runId]);
});

it("pins a 32-character saved run to the exact saved publication from the catalog", async () => {
  const runId = "c".repeat(32);
  const selectorPath = catalogPath + "?date=20261204&manager_run_id=" + runId;
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    calls.push(path);
    if (path === selectorPath) {
      return json({ publication_id: oldPin, source_scope: "VERIFIED_HISTORICAL_MANAGER" });
    }
    return business(oldPin);
  }));
  mount("/manager-selection/?date=20261204&run_id=" + runId);
  await waitFor(() => expect(screen.getByTestId("day").textContent).toBe(oldPin));
  expect(calls).toHaveLength(2);
  expect(calls[0]).toBe(selectorPath);
  const dataUrl = new URL(calls[1], window.location.origin);
  expect(dataUrl.pathname).toContain("/days/20261204/recommendations/");
  expect(dataUrl.searchParams.get("run_id")).toBe(runId);
  expect(dataUrl.searchParams.get("publication_id")).toBe(oldPin);
});

it("bootstraps the manager owner product and keeps its pin through pagination and history", async () => {
  const paths: string[] = [];
  let currentManagerProduct = oldPin;
  const transport = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    paths.push(path);
    const url = new URL(path, window.location.origin);
    if (url.pathname === catalogPath) {
      expect(url.searchParams.get("manager_owner")).toBe("true");
      return json({ default_date: "20261207", publication_id: currentManagerProduct,
        source_scope: "VERIFIED_CURRENT_OWNER_MANAGER" });
    }
    return business(url.searchParams.get("publication_id") || currentManagerProduct);
  });
  const api = createWorkbenchApi(transport);
  const { date, pin } = await api.getDefaultDate();
  expect(date).toBe("20261207");
  expect(pin).toBe(oldPin);
  const query = { date, lane: "US_MAPPING" as const, offset: 0, limit: 50 };
  await api.getRecommendations(query, undefined, pin);
  currentManagerProduct = newPin;
  await api.getRecommendations({ ...query, offset: 50 }, undefined, pin);
  await api.getHistory(date, undefined, pin);
  expect(paths.slice(1).map((url) => new URL(url, window.location.origin).searchParams.get("publication_id")))
    .toEqual([oldPin, oldPin, oldPin]);
});

it("keeps native-only panels on the companion pin after manager bootstrap", async () => {
  const calls: URL[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), window.location.origin);
    calls.push(url);
    if (url.pathname === catalogPath) {
      return json({ default_date: "20261207", publication_id: oldPin, native_companion_publication_id: newPin,
        source_scope: "VERIFIED_CURRENT_OWNER_MANAGER" });
    }
    return business(url.searchParams.get("publication_id") || "");
  }));
  const view = mount("/manager-selection/");
  await waitFor(() => expect(screen.getByTestId("day").textContent).toBe(oldPin));
  expect(view.viewNativePublicationId.value).toBe(newPin);
  await view.loadCatalog();
  expect(calls.find(url => url.pathname.endsWith("/mapping-catalog"))?.searchParams.get("publication_id")).toBe(newPin);
  expect(calls.find(url => url.pathname.endsWith("/recommendations/US_MAPPING"))?.searchParams.get("publication_id"))
    .toBe(oldPin);
});
