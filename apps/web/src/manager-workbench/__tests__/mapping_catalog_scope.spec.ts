import { cleanup, fireEvent, render, screen } from "@testing-library/vue";
import { afterEach, expect, it, vi } from "vitest";
import Workbench from "../Workbench.vue";

const safety = { RESEARCH_ONLY: true, production_allowed: false, buy_gate_updated: false, orders_sent: false };

function envelope(data: unknown, state = "READY", gaps: string[] = []) {
  return { schema_version: "v4.manager_workbench.v1", state, data, gaps, ...safety };
}

async function showCatalog(nativeOnly: boolean) {
  window.history.replaceState(null, "", "/manager-selection/?date=20261207");
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin);
    expect(init?.method ?? "GET").toBe("GET");
    if (url.pathname.endsWith("/date-list")) return Response.json({ default_date: "20261207" });
    if (url.pathname.includes("/recommendations/")) {
      return Response.json(envelope({ snapshot: null, versions: [], stocks: [], counts: {} }));
    }
    if (url.pathname.endsWith("/mapping-catalog")) {
      expect(url.searchParams.get("limit")).toBe("25");
      const size = nativeOnly ? 4 : 667;
      return Response.json(envelope({
        catalog_state: "STRUCTURE_VALID_ONLY",
        query: "",
        research_use: "",
        offset: 0,
        total: size,
        source: nativeOnly ? { source_scope: "DIRECT_ISSUER_OBSERVATIONS_ONLY", is_membership_snapshot: false } : {},
        source_claims: {},
        review_progress: {},
        coverage: { membership_count: size, relation_row_count: size, stocks_with_relations: size },
        items: [{ ordinal: 1, hk_code: "TEST", name: "Test", source_record: {}, relations: [] }],
        safety: { ...safety, prediction_validation: "UNTESTED", historical_PIT: "NOT_VALIDATED" }
      }, nativeOnly ? "PARTIAL" : "READY", nativeOnly ? ["LEGACY_667_STOCK_CATALOG_NOT_BOUND"] : []));
    }
    throw new Error(`Unexpected GET ${url.pathname}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  render(Workbench);
  await fireEvent.click(screen.getByRole("tab", { name: "美股映射资料库" }));
  return fetchMock;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("renders the native-only catalog with its bound scope and declared legacy gap", async () => {
  const fetchMock = await showCatalog(true);
  expect(await screen.findByText(/旧 667 只目录未绑定/)).toBeTruthy();
  expect(screen.getByText(/空查询可浏览当前已绑定的 4 只/)).toBeTruthy();
  expect(screen.getByText(/1 \/ 4 · TEST/)).toBeTruthy();
  expect(screen.queryByText(/SOURCE_REVIEWED.*1003/)).toBeNull();
  expect(fetchMock.mock.calls.filter(([url]) => String(url).includes("mapping-catalog"))).toHaveLength(1);
});

it("keeps the full legacy catalog denominator when that source is bound", async () => {
  await showCatalog(false);
  expect(await screen.findByText(/1 \/ 667 · TEST/)).toBeTruthy();
  expect(screen.getByText(/空查询可浏览当前已绑定的 667 只/)).toBeTruthy();
  expect(screen.queryByText(/旧 667 只目录未绑定/)).toBeNull();
});
