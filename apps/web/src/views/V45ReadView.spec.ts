import { cleanup, fireEvent, render, screen, within } from "@testing-library/vue";
import { afterEach, describe, expect, it, vi } from "vitest";

import V45ReadView from "./V45ReadView.vue";

const identity = {
  source_date: "2026-12-07", observation_date: "2026-12-08",
  revision: "a".repeat(64), generation: "b".repeat(64), input_sha256: "c".repeat(64),
};
const base = "/api/v4/research/workbench/days/2026-12-07";
const readReply = (payload: unknown) => ({ ok: true, json: async () => payload });
const setUrl = (path: string) => window.history.replaceState({}, "", path);

describe("V4.5 dedicated read surfaces", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    setUrl("/");
  });

  it("keeps the original group and versioned comparison explicit under one publication", async () => {
    setUrl("/v45/selection/?date=20261207");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === base) return readReply({
        ...identity, formula_groups: {
          group_counts: { original: 33, missing: 0, accepted_empty: 0 },
          group_evidence: { original: { status: "READY" }, missing: { status: "CANNOT_CONFIRM" },
            accepted_empty: { status: "READY_EMPTY" } },
        },
      });
      if (url === `${base}/v192?revision=${identity.revision}`) {
        return readReply({ ...identity, status: "CANNOT_CONFIRM", count: 0 });
      }
      throw new Error(url);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(V45ReadView, { props: { surface: "selection" } });
    expect(await screen.findByText("original 33 只")).toBeTruthy();
    expect(screen.getByText("missing CANNOT_CONFIRM · 原件未绑定")).toBeTruthy();
    expect(screen.queryByText("missing 0 只")).toBeNull();
    expect(screen.getByText("accepted_empty 0 只")).toBeTruthy();
    expect(screen.getByText("v1.9.2 · 对照候选").nextElementSibling?.textContent).toContain("CANNOT_CONFIRM");
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([base, `${base}/v192?revision=${identity.revision}`]);
  });

  it("keeps the exact stock, rejects a displaced companion, and links the existing workbench", async () => {
    setUrl("/v45/research/?source_date=2026-12-07&observation_date=2026-12-08&symbol=600004.SH");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === base) return readReply(identity);
      if (url === `${base}/single-research/600004.SH?revision=${identity.revision}`) {
        return readReply({ ...identity, symbol: "600004.SH", status: "MATERIALIZED",
          row: { hold_score: { kb_hold_score: 4, kb_hold_score_status: "COMPLETE" } } });
      }
      if (url === `${base}/f10/600004.SH?revision=${identity.revision}`) {
        return readReply({ ...identity, symbol: "600827.SH", status: "OBSERVED" });
      }
      throw new Error(url);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(V45ReadView, { props: { surface: "stock" } });
    expect(await screen.findByText("4/5")).toBeTruthy();
    expect(screen.getByText("通达信 F10").nextElementSibling?.textContent).toContain("CANNOT_CONFIRM");
    expect(screen.getByRole("link", { name: "查看同源原图与完整研究" }).getAttribute("href")).toBe(
      `/research-panel/workbench.html?source_date=2026-12-07&observation_date=2026-12-08&revision=${identity.revision}&symbol=600004.SH`,
    );
  });

  it("rejects invalid or mismatched dates without falling back to another requested day", async () => {
    setUrl("/v45/review/?date=20260231");
    const fetchMock = vi.fn(async () => readReply({ trade_date: "20261207" }));
    vi.stubGlobal("fetch", fetchMock);
    render(V45ReadView, { props: { surface: "review" } });
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
    await fireEvent.update(screen.getByLabelText("复盘日"), "2026-12-08");
    await fireEvent.click(screen.getByRole("button", { name: "查看已保存资料" }));
    expect((await screen.findByRole("alert")).textContent).toContain("未能确认");
    expect(fetchMock.mock.calls.length).toBe(1);
  });

  it("keeps A/HK reviews separate and gives unbound maturity its own status", async () => {
    setUrl("/v45/review/?date=20261207");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v4/review?date=20261207") return readReply({
        trade_date: "20261207",
        market_reviews: { A: { status: "PARTIAL_REVIEW", headline: "A 股已保存复盘" }, HK: { status: "CANNOT_CONFIRM" } },
      });
      throw new Error(url);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(V45ReadView, { props: { surface: "review" } });
    expect(await screen.findByText("A 股已保存复盘")).toBeTruthy();
    const a = screen.getByRole("heading", { name: "A 股收盘验证" }).parentElement!;
    const hk = screen.getByRole("heading", { name: "港股通收盘验证" }).parentElement!;
    expect(within(a).getByText("PARTIAL_REVIEW")).toBeTruthy();
    expect(within(hk).getByText("CANNOT_CONFIRM")).toBeTruthy();
    expect(within(hk).getByText("D+5 成熟度").nextElementSibling?.textContent).toContain("CANNOT_CONFIRM");
  });
});
