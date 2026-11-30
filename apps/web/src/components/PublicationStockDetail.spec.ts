import { cleanup, render, screen, within } from "@testing-library/vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import PublicationStockDetail from "./PublicationStockDetail.vue";

const date = "20261130";
const symbol = "920298.BJ";
const publication = "sealed-identity";
const exact = {
  trade_date: date,
  symbol,
  publication_id: publication,
  stage_selection: null,
  research_events: [],
};

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("same-version stock evidence", () => {
  it("shows only bound, valid candles and financial facts", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      ...exact,
      bars: [
        { trade_date: "2026-11-30", open: 91, low: 90, high: 100, close: 95 },
        { trade_date: "2026-12-01", open: 99, low: 98, high: 108, close: 105 },
      ],
      f10: { name: "证据示例", industry: "制造业" },
    }))));
    render(PublicationStockDetail, { props: { date, symbol, publication, standalone: true } });
    const chart = await screen.findByTestId("ssot-stock-chart");
    expect(within(chart).getByRole("img", { name: "同版日 K 蜡烛图" })).toBeTruthy();
    expect(chart.querySelectorAll("rect")).toHaveLength(1);
    expect(within(await screen.findByTestId("ssot-stock-f10")).getByText("制造业")).toBeTruthy();
  });

  it("does not render candles or financial facts on publication mismatch", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      ...exact, publication_id: "other", f10: { name: "另一版本" },
    }))));
    render(PublicationStockDetail, { props: { date, symbol, publication, standalone: true } });
    expect((await screen.findByRole("alert")).textContent).toContain("证据未确认");
    expect(screen.queryByTestId("ssot-stock-f10")).toBeNull();
  });
});
