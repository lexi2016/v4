import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App.vue";

const blockedPool = { data_status: "DATA_BLOCKED_EMPTY", trade_date: "20260730", rows: [], blocking_reasons: ["missing"] };
const referenceStage = {
  ok: true,
  trade_date: "20260730",
  stage: {
    stage_id: "STAGE_0925",
    label: "09:20/09:25竞价参考",
    window: "09:20-09:25",
    status: "DATA_PARTIAL_OBSERVE_ONLY",
    display_status: "09:25 竞价落盘：候选仅供观察",
  },
  markets: {
    A: { label: "A股", candidate_count: 0, source_rows: 1, requested_rows: 159, data_level: "L1_TREND_ANALYSIS" },
    HK: { label: "港股通", candidate_count: 2, source_rows: 100, data_level: "AUCTION_SECOND_FILTER_READY" },
  },
  unified_rows: [
    {
      market: "HK",
      code: "HK.01357",
      name: "美图公司",
      rank: 1,
      score: 82,
      d1_change_pct: 13.0653,
      stage_display_decision: "09:30初步筛选",
      next_validation_time: "09:35",
      support_primary_price: 4.02,
      pressure_price: 4.18,
      invalidation_price: 3.96,
      cannot_confirm: ["CANNOT_CONFIRM_SUPPORT_INVALIDATION_LINE"],
      data_level: "AUCTION_SECOND_FILTER_READY",
      recommendation_status: "WATCH_ONLY",
    },
    {
      market: "HK",
      code: "HK.09903",
      name: "天数智芯",
      rank: 2,
      score: 80.59,
      d1_change_pct: -13.5029,
      stage_display_decision: "09:30初步筛选",
      next_validation_time: "09:35",
      cannot_confirm: [],
      data_level: "AUCTION_SECOND_FILTER_READY",
      recommendation_status: "WATCH_ONLY",
    },
  ],
  selected_a_rows: 0,
  selected_hk_rows: 2,
  selected_total_rows: 2,
  selection_mode: "MIGRATED_REFERENCE_WORKBENCH",
  response_source: "V3_5_MIGRATED_REFERENCE_SNAPSHOT",
  reference_snapshot: true,
  recommendation_status: "WATCH_ONLY_BACKTEST_GATED",
  production_allowed: false,
  buy_gate_updated: false,
  orders_sent: false,
};
const jsonResponse = (payload: unknown) => {
  if (payload && typeof payload === "object" && !Array.isArray(payload)) {
    const record = payload as Record<string, unknown>;
    if ("stage" in record && typeof record.trade_date === "string") {
      payload = {
        RESEARCH_ONLY: true,
        write_performed: false,
        production_allowed: false,
        buy_gate_updated: false,
        orders_sent: false,
        ...record,
      };
    } else if ("data_status" in record) {
      payload = {
        write_policy: "read_only",
        production_allowed: false,
        buy_gate_updated: false,
        orders_sent: false,
        ...record,
      };
    }
  }
  return { ok: true, json: async () => payload };
};
const poolRequestUrl = (date: string, offset = 0) =>
  `/api/v4/preselection-pools?date=${date}&limit=200&offset=${offset}`;
function expectPoolRequest(date: string, offset = 0) {
  expect(vi.mocked(fetch)).toHaveBeenCalledWith(
    poolRequestUrl(date, offset),
    expect.objectContaining({ signal: expect.anything() }),
  );
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((accept) => { resolve = accept; });
  return { promise, resolve };
}
function exactMissingStageReceipt(date: string, stageId: string) {
  return {
    trade_date: date,
    stage_id: stageId,
    status: "CANNOT_CONFIRM",
    stage: { stage_id: stageId, status: "CANNOT_CONFIRM", display_status: "CANNOT_CONFIRM" },
    markets: {
      A: { status: "CANNOT_CONFIRM", display_mode: "CANNOT_CONFIRM", candidate_count: null },
      HK: { status: "CANNOT_CONFIRM", display_mode: "CANNOT_CONFIRM", candidate_count: null },
    },
    selection_markets: {
      A_SHARE: {
        market: "A_SHARE", status: "CANNOT_CONFIRM", selection_status: "CANNOT_CONFIRM",
        source_status: "CANNOT_CONFIRM", requested_rows: null, source_rows: null, selected_rows: null,
        coverage_ratio: null, rows: null, source_evidence: [],
        cannot_confirm: ["SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID"],
        selection_manifest_receipt_verified: false,
      },
      HK_CONNECT: {
        market: "HK_CONNECT", status: "CANNOT_CONFIRM", selection_status: "CANNOT_CONFIRM",
        source_status: "CANNOT_CONFIRM", requested_rows: null, source_rows: null, selected_rows: null,
        coverage_ratio: null, rows: null, source_evidence: [],
        cannot_confirm: ["SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID"],
        selection_manifest_receipt_verified: false,
      },
    },
    execution_evidence: {
      trade_date: date,
      stage_id: stageId,
      status: "EXECUTION_RECEIPT_MISSING",
      execution_verified: false,
      natural_verified: false,
      write_performed: false,
      cannot_confirm: ["EXACT_DATE_STAGE_RECEIPT_MISSING"],
    },
    cannot_confirm_codes: [
      "A:SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID",
      "HK:SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID",
      "SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID",
    ],
    unified_rows: [],
    selected_a_rows: 0,
    selected_hk_rows: null,
    selected_total_rows: null,
    selection_mode: "SHARED_STAGE_CENTER_READ_ONLY",
  };
}
function missingArtifact0925Stage(date: string) {
  const payload: any = exactMissingStageReceipt(date, "STAGE_0925");
  const unavailable = [
    "SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID",
    "A:SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID",
    "HK:SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID",
  ];
  payload.stage = { ...payload.stage, window: "09:20-09:25", cannot_confirm: unavailable };
  payload.cannot_confirm = unavailable;
  payload.markets = {
    A: {
      market: "A_SHARE", status: "CANNOT_CONFIRM", selection_status: "CANNOT_CONFIRM",
      source_status: "CANNOT_CONFIRM", requested_rows: null, source_rows: null, selected_rows: null,
      candidate_count: 0, rows: [], cannot_confirm: ["SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID"],
    },
    HK: {
      market: "HK_CONNECT", status: "CANNOT_CONFIRM", selection_status: "CANNOT_CONFIRM",
      source_status: "CANNOT_CONFIRM", requested_rows: null, source_rows: null, selected_rows: null,
      candidate_count: null, display_mode: "CANNOT_CONFIRM", observation_count: null, rows: [],
      cannot_confirm: ["SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID"],
    },
  };
  payload.market_summaries = structuredClone(payload.markets);
  payload.selection_markets.A_SHARE.rows = [];
  delete payload.selection_markets.A_SHARE.selection_manifest_receipt_verified;
  payload.selection_markets.HK_CONNECT.rows = [];
  delete payload.selection_markets.HK_CONNECT.selection_manifest_receipt_verified;
  return payload;
}
const taskStatus = {
  logical_workload_count: 3,
  active_owner_count: 1,
  alias_count: 2,
  retired_owner_count: 6,
  task_registration_count: 1,
  groups: {
    logical: [{
      workload_id: "hourly_research", status: "CANNOT_CONFIRM",
      last_run: null, next_due: "07:00", duration_ms: null,
      result_code: "EXECUTION_RECEIPT_MISSING", freshness: "NOT_OBSERVED", receipt_path: null,
    }],
    active_owners: [{ owner_id: "v35_dispatcher.hourly_research", workload_id: "hourly_research", status: "ACTIVE" }],
    aliases: [
      { alias: "hourly_research_delta", workload_id: "hourly_research", status: "ALIAS_ONLY" },
      { alias: "v3_hourly_research_delta_0730_1530", workload_id: "hourly_research", status: "ALIAS_ONLY" },
    ],
    retired: [{ owner_id: "OpeningAdvisorHourlyResearch", replacement_workload_id: "hourly_research", status: "RETIRED_DISABLED" }],
    registrations: [{
      graph_task_spec_id: "task_spec:OpeningAdvisorV3_0755_StartupEnsure",
      legacy_task_id: "OpeningAdvisorV3_0755_StartupEnsure",
      timeline_node_ids: ["v3_ashare_readiness_0755"],
      legacy_launcher_paths: ["launcher.ps1"],
      actual_windows_task_ids: ["OpeningAdvisorV3_0755_StartupEnsure"],
      enabled: false,
      execution_allowed: false,
      status: "CANNOT_CONFIRM",
      disposition: "USER_APPROVED_DISABLED_CANNOT_CONFIRM",
    }],
  },
  cannot_confirm: ["EXECUTION_RECEIPT_MISSING:hourly_research", "GRAPH_TASK_REGISTRATIONS_CANNOT_CONFIRM:1"],
  production_allowed: false,
  buy_gate_updated: false,
  orders_sent: false,
};
const closeReview = {
  trade_date: "20260730",
  reference_snapshot: false,
  market_reviews: {
    A: {
      status: "READY", headline: "A-share review", market_regime: "CANNOT_CONFIRM", risk_tone: "CANNOT_CONFIRM",
      big_picture: [], mainlines: [], core_stocks: [], observation_pool: [], next_day_trigger_tree: [], quality_gate: [],
      cannot_confirm: ["A_REVIEW_GAP"], production_allowed: false, buy_gate_updated: false, orders_sent: false,
    },
    HK: {
      model_selection_review: {
        schema_version: "v3_5.close_review.v1",
        evidence_mode: "V3_5_NATIVE_PRODUCTION",
        status: "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE",
        trade_date: "20260730",
        primary_kpi: "全港股通收盘涨幅Top20覆盖率",
        models: {
          "0.2_prob_active": { evidence_status: "READY", selected_count: 100, hit_count: 3, coverage_pct: 15, precision_pct: 3 },
        },
        stage_union: { selected_count: 17, hit_count: 2, coverage_pct: 10, precision_pct: 11.765 },
        row_counts: { close_top20: 20, model_0_2: 100, stage_rows: 17 },
        top20_attribution: [{
          rank: 1, code: "HK.00325", name: "布鲁可", pct_chg_close: 15.9343,
          model_0_2_hit: true, stage_union_hit: false, classification: "model_only",
        }],
        close_top20: [{ rank: 1, code: "HK.00325", name: "布鲁可", pct_chg_close: 15.9343 }],
        model_rows: [],
        stage_rows: [],
        missing_stages: ["STAGE_0925"],
        cannot_confirm: ["MISSING_STAGE_0925"],
        production_allowed: false,
        buy_gate_updated: false,
        orders_sent: false,
      },
    },
  },
  production_allowed: false,
  buy_gate_updated: false,
  orders_sent: false,
};

describe("V4 legacy-compatible stage workbench", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?date=20260730&stage=STAGE_0925");
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/tasks/status")) return jsonResponse(taskStatus);
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse(blockedPool);
    }));
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("restores the old V3 header controls and nineteen-node timeline", async () => {
    render(App);
    expect(await screen.findByRole("heading", { level: 1, name: "V4 阶段选股" })).toBeTruthy();
    const dateInput = screen.getByLabelText("交易日（日历选择）");
    expect(dateInput.getAttribute("type")).toBe("date");
    expect(screen.queryByRole("button", { name: "经理选股工作台" })).toBeNull();
    expect(dateInput.hasAttribute("list")).toBe(false);
    expect(document.querySelector("datalist")).toBeNull();
    expect(screen.getByRole("combobox", { name: "阶段" })).toBeTruthy();
    for (const name of ["刷新快照", "阶段选股", "D-1 预选池", "研报决策台", "任务状态", "A股复盘"]) {
      expect(screen.getByRole("button", { name })).toBeTruthy();
    }
    expect(within(screen.getByRole("region", { name: "阶段上下文" })).getAllByRole("button")).toHaveLength(20);
    expect(screen.getByText("9A. 15:00 A股收盘：全池 / 七阶段 Top200")).toBeTruthy();
    expect(screen.getByText("19. 21:15 8873 页面与接口验收")).toBeTruthy();
  }, 10_000);

  it("opens the UI-only A-share pool Top200 panel from node 9A without a task receipt", async () => {
    const top200ReadOnly = {
      schema_version: "v4.research.a_share_pool_top200.v1",
      requested_date: "20260730",
      latest_available_date: "20260730",
      dates: [{
        date: "20260730",
        status: "PARTIAL",
        reason: "PARTIAL_POOL_OR_STAGE_COVERAGE",
        stage_coverage: { available: 3, total: 7, missing_stages: ["STAGE_0925"] },
        seven_stage: {
          status: "PARTIAL_STAGE_COVERAGE",
          selected_count: 29, hit_count: 7, top_count: 200,
          top200_coverage_pct: 3.5, selection_hit_rate_pct: 24.14, stages: {},
        },
        a_pool: {
          status: "PARTIAL_POOL_COVERAGE",
          reason: "MISSING_OR_PARTIAL_MANDATORY_POOLS",
          materialized: true,
          evaluable: true,
          selected_count: 531,
          hit_count: 49,
          top_count: 200,
          top200_coverage_pct: 24.5,
          selection_hit_rate_pct: 9.23,
          pool_count: 6,
          materialized_pool_count: 2,
          partial_pool_ids: [],
          missing_pool_ids: ["a_d1_fupan_watchlist_pool", "a_d1_stage7_fenshi_review_pool"],
          missing_mandatory_pool_ids: ["a_d1_fupan_watchlist_pool", "a_d1_stage7_fenshi_review_pool"],
          partial_mandatory_pool_ids: [],
          pools: [],
        },
        top200: { top_count: 200, min_change_pct: 3.3967, source: "STORED_TOP200_ARTIFACT" },
      }],
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/tasks/status")) return jsonResponse(taskStatus);
      if (url === "/api/v4/review?date=20260730") return jsonResponse(closeReview);
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      if (url === "/api/v4/research/a-share/top200-hit?date=20260730") return jsonResponse(top200ReadOnly);
      return jsonResponse(blockedPool);
    }));

    render(App);
    await screen.findByText("美图公司");
    const node = screen.getByTestId("closing-a_share_seven_stage_top200");
    expect(node.textContent).toContain("READ_ONLY");
    expect(node.textContent).toContain("UI_ONLY · 无调度回执");
    expect(node.textContent).not.toContain("CANNOT_CONFIRM");

    await fireEvent.click(node);
    expect(await screen.findByTestId("a-top200-card-pool")).toBeTruthy();
    expect(screen.getByTestId("a-top200-card-pool").textContent).toContain("49 / 200");
    expect(screen.getByTestId("a-top200-card-seven").textContent).toContain("7 / 200");
    await fireEvent.click(screen.getByTestId("a-top200-close"));
    await waitFor(() => expect(screen.queryByTestId("a-top200-panel")).toBeNull());

    await fireEvent.click(node);
    expect(await screen.findByTestId("a-top200-card-pool")).toBeTruthy();
    await fireEvent.click(screen.getByRole("button", { name: "A股复盘" }));
    await waitFor(() => expect(screen.queryByTestId("a-top200-panel")).toBeNull());
    expect(await screen.findByRole("heading", { name: "收盘复盘" })).toBeTruthy();
  });

  it("shows verified Stage backfill provenance and keeps missing runner receipt explicit", async () => {
    const recovered = {
      ...referenceStage,
      reference_snapshot: false,
      response_source: "SHARED_STAGE_CENTER",
      selected_a_rows: 1,
      selected_total_rows: 3,
      unified_rows: [
        ...referenceStage.unified_rows,
        { market: "A", code: "A.000001", name: "回补候选", rank: 1 },
      ],
      markets: {
        ...referenceStage.markets,
        A: {
          ...referenceStage.markets.A,
          selection_mode: "BACKFILL",
          backfill_run_id: "recovery-r3",
          backfill_run_ids: ["recovery-r3", "recovery-r3-copy"],
          selection_manifest_receipt_verified: true,
          runner_receipt_verified: false,
          runner_receipt_status: "CANNOT_CONFIRM",
          cannot_confirm: ["BACKFILL_NAMESPACE_CONFLICT"],
        },
      },
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/tasks/status")) return jsonResponse(taskStatus);
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(recovered);
      return jsonResponse(blockedPool);
    }));

    render(App);

    expect(await screen.findByText(/历史回补 BACKFILL · recovery-r3/)).toBeTruthy();
    expect(screen.getByText(/selection manifest\/receipt 已验证/)).toBeTruthy();
    expect(screen.getByText(/runner receipt CANNOT_CONFIRM/)).toBeTruthy();
    expect(screen.getByText("回补候选")).toBeTruthy();
    expect(screen.getAllByText(/BACKFILL_NAMESPACE_CONFLICT/).length).toBeGreaterThanOrEqual(1);
  });

  it("routes the selected date to the internal research review entry", async () => {
    render(App);

    const entry = await screen.findByRole("button", { name: "研究复盘" });
    expect(entry.classList.contains("entry-nav-link")).toBe(true);
    expect(screen.queryByRole("link", { name: /8910/ })).toBeNull();
  });

  it("binds the HK100 card to the selected publication even across same-day refreshes", async () => {
    const oldPin = "a".repeat(64);
    const newPin = "b".repeat(64);
    let currentPin = oldPin;
    let oldSignal: AbortSignal | null | undefined;
    const oldStatus = deferred<ReturnType<typeof jsonResponse>>();
    function cache(targetDate: string) {
      return {
        status: "READY", source_date: "2026-07-30", signal_date: "2026-07-30",
        target_date: targetDate, row_count: 100, role: "HK_CONNECT_D1_TOP100_0_2",
        available_at: "2026-07-30T17:33:36+08:00", cache_sha256: "c".repeat(64),
      };
    }
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const search = new URL(url, window.location.origin).searchParams;
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({
          system_date: "20260730", default_date: "20260730", stage_dates: ["20260730"],
          future_target_dates: [], publication_id: currentPin,
        });
      }
      if (url.startsWith("/api/v4/tasks/status")) {
        if (search.get("publication_id") === oldPin) {
          oldSignal = init?.signal;
          return oldStatus.promise;
        }
        return jsonResponse({
          ...taskStatus, business_date: "2026-07-30", publication_id: newPin,
          close_products: { hk100: cache("2026-07-31") },
        });
      }
      if (url.startsWith("/api/v4/workbench/stage")) {
        return jsonResponse({ ...referenceStage, publication_id: search.get("publication_id") });
      }
      return jsonResponse({ ...blockedPool, publication_id: currentPin });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);
    await screen.findByText("美图公司");

    currentPin = newPin;
    await fireEvent.click(screen.getByTestId("go-today"));
    const close = await screen.findByRole("button", { name: /港股通收盘后缓存/ });
    expect(close.textContent).toContain("目标 2026-07-31");
    expect(oldSignal?.aborted).toBe(true);

    oldStatus.resolve(jsonResponse({
      ...taskStatus, business_date: "2026-07-30", publication_id: oldPin,
      close_products: { hk100: cache("2026-08-03") },
    }));
    await oldStatus.promise;
    expect(close.textContent).toContain("目标 2026-07-31");
    expect(fetchMock.mock.calls.some(([url]) => url.includes("tasks/status") && url.includes(newPin))).toBe(true);
  });

  it("opens an unpinned weekend on the latest committed trading date", async () => {
    window.history.replaceState({}, "", "/");
    const pin = "a".repeat(64);
    const fetchMock = vi.fn(async (value: string) => {
      const { pathname, searchParams } = new URL(value, "http://localhost");
      if (pathname === "/api/v1/runs/date-list") return jsonResponse({
        publication_id: pin, source_scope: "COMMITTED_PUBLICATION_REFERENCES",
        default_date: "20260730", system_date: "20260801", navigation_date: "20260801",
        stage_dates: ["20260730"], future_target_dates: ["20260803"],
      });
      if (pathname.startsWith("/api/v4/workbench/stage")) {
        return jsonResponse({ ...referenceStage, publication_id: pin });
      }
      if (pathname === "/api/v4/preselection-pools" && searchParams.get("date") === "20260730") {
        return jsonResponse({ ...blockedPool, publication_id: pin });
      }
      return new Response(null, { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);
    expect(await screen.findByText("最近已发布交易日：2026-07-30")).toBeTruthy();
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) =>
      url.startsWith("/api/v4/preselection-pools?") && url.includes("date=20260730"))).toBe(true));
    expect(fetchMock.mock.calls.some(([url]) =>
      url.startsWith("/api/v4/workbench/stage?") && url.includes("date=20260730"))).toBe(true);
    expect(fetchMock.mock.calls.some(([url]) => url.includes("date=20260801"))).toBe(false);
    expect(screen.getByRole("button", { name: /未来|次日预选池.*2026-08-03/ })).toBeTruthy();
    expect(new URLSearchParams(window.location.search).has("date")).toBe(false);
  });

  it("uses the published default on a weekend across research and trading views", async () => {
    window.history.replaceState({}, "", "/?view=research");
    const pin = "a".repeat(64);
    const fetchMock = vi.fn(async (value: string) => {
      const { pathname, searchParams } = new URL(value, "http://localhost");
      if (pathname === "/api/v1/runs/date-list") return jsonResponse({
        publication_id: pin, source_scope: "COMMITTED_PUBLICATION_REFERENCES",
        default_date: "20261204", system_date: "20261206", navigation_date: "20261206",
        stage_dates: ["20261204"], future_target_dates: ["20261207"], research_dates: ["20261204"],
      });
      const date = searchParams.get("date") || searchParams.get("research_date");
      if (pathname === "/api/v4/research/lane") return jsonResponse({
        schema_version: "v3_5.research_lane.v1", publication_id: pin, status: "NOT_MATERIALIZED",
        endpoint_mode: "EXACT", research_date: date, write_policy: "read_only",
        recommendation_status: "RESEARCH_ONLY", production_allowed: false, buy_gate_updated: false, orders_sent: false,
      });
      if (pathname.startsWith("/api/v4/workbench/stage") && date === "20261204") {
        return jsonResponse({ ...referenceStage, publication_id: pin });
      }
      if (pathname === "/api/v4/preselection-pools" && date === "20261204") {
        return jsonResponse({ ...blockedPool, publication_id: pin });
      }
      return new Response(null, { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);
    const currentDate = () => (screen.getByRole("navigation", { name: "功能入口" }).closest("main")
      ?.querySelector('input[type="date"]') as HTMLInputElement).value;
    await waitFor(() => expect(currentDate()).toBe("2026-12-04"));
    await fireEvent.click(screen.getByRole("button", { name: "阶段选股" }));
    await waitFor(() => expect(currentDate()).toBe("2026-12-04"));
    expect(fetchMock.mock.calls.some(([url]) =>
      url.startsWith("/api/v4/workbench/stage?") && url.includes("date=20261204"))).toBe(true);
    expect(fetchMock.mock.calls.some(([url]) =>
      (url.startsWith("/api/v4/workbench/stage?") || url.startsWith("/api/v4/preselection-pools?"))
      && url.includes("date=20261206"))).toBe(false);
    expect(new URLSearchParams(window.location.search).has("date")).toBe(false);
    await fireEvent.click(screen.getByRole("button", { name: "研报决策台" }));
    await waitFor(() => expect(currentDate()).toBe("2026-12-04"));
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) =>
      url.startsWith("/api/v4/research/lane?") && url.includes("research_date=20261204")).length).toBeGreaterThanOrEqual(2));
    expect(fetchMock.mock.calls.some(([url]) => url.includes("date=20261206"))).toBe(false);
    expect(new URLSearchParams(window.location.search).get("view")).toBe("research");
    expect(new URLSearchParams(window.location.search).has("date")).toBe(false);
  });

  it("uses pinned latest without dated follow-up requests when only a Sunday research archive exists", async () => {
    window.history.replaceState({}, "", "/?view=research");
    const pin = "a".repeat(64);
    const fetchMock = vi.fn(async (value: string) => {
      const { pathname, searchParams } = new URL(value, "http://localhost");
      if (pathname === "/api/v1/runs/date-list") return jsonResponse({
        publication_id: pin, source_scope: "COMMITTED_PUBLICATION_REFERENCES", default_date: "20261204",
        system_date: "20261206", navigation_date: "20261206", stage_dates: ["20261204"],
        future_target_dates: ["20261207"], research_dates: ["20261206"],
      });
      if (pathname === "/api/v4/research/lane" && !searchParams.has("research_date")) return jsonResponse({
        schema_version: "v3_5.research_lane.v1", publication_id: pin, status: "NOT_MATERIALIZED",
        endpoint_mode: "LATEST", research_date: "20261206", reason: "NO_RESEARCH_ARCHIVE_LATEST", write_policy: "read_only",
        recommendation_status: "RESEARCH_ONLY", production_allowed: false, buy_gate_updated: false, orders_sent: false,
      });
      return new Response(null, { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);
    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-12-04"));
    expect(await screen.findByText("20261204 研报归档未发布")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/lane?publication_id=" + pin,
      expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(fetchMock.mock.calls.some(([url]) => url.includes("date=20261206"))).toBe(false);
  });

  it("waits for the committed date catalogue when changing views during a Sunday boot", async () => {
    window.history.replaceState({}, "", "/");
    const dateCatalogue = deferred<ReturnType<typeof jsonResponse>>();
    const pin = "a".repeat(64);
    const fetchMock = vi.fn(async (value: string) => {
      const { pathname, searchParams } = new URL(value, "http://localhost");
      if (pathname === "/api/v1/runs/date-list") return dateCatalogue.promise;
      if (pathname === "/api/v4/research/lane" && searchParams.get("research_date") === "20261204") {
        return jsonResponse({
          schema_version: "v3_5.research_lane.v1", publication_id: pin, status: "NOT_MATERIALIZED",
          endpoint_mode: "EXACT", research_date: "20261204", write_policy: "read_only",
          recommendation_status: "RESEARCH_ONLY", production_allowed: false, buy_gate_updated: false, orders_sent: false,
        });
      }
      return new Response(null, { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);
    const requestedResearchDates = () => fetchMock.mock.calls
      .map(([url]) => new URL(url, "http://localhost"))
      .filter(url => url.pathname === "/api/v4/research/lane")
      .map(url => url.searchParams.get("research_date"));
    await fireEvent.click(screen.getByRole("button", { name: "研报决策台" }));
    expect(requestedResearchDates()).toEqual([]);
    dateCatalogue.resolve(jsonResponse({
      publication_id: pin, source_scope: "COMMITTED_PUBLICATION_REFERENCES", default_date: "20261204",
      system_date: "20261206", navigation_date: "20261206", stage_dates: ["20261204"],
      future_target_dates: ["20261207"], research_dates: ["20261204"],
    }));
    await waitFor(() => expect(requestedResearchDates()).toEqual(["20261204"]));
    expect(screen.getByRole("heading", { level: 1, name: "V4 研报决策台" })).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => url.includes("date=20261206"))).toBe(false);
  });

  it("opens the research desk on the selected exact date without an implicit latest request", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({
          default_date: "20260730",
          stage_dates: ["20260730"],
          research_dates: ["20260729"],
          future_target_dates: [],
        });
      }
      if (url === "/api/v4/research/lane?research_date=20260730") {
        return jsonResponse({
          schema_version: "v3_5.research_lane.v1",
          status: "NOT_MATERIALIZED",
          endpoint_mode: "EXACT",
          research_date: "20260730",
          reason: "RESEARCH_LANE_SNAPSHOT_NOT_FOUND",
          write_policy: "read_only",
          recommendation_status: "RESEARCH_ONLY",
          production_allowed: false,
          buy_gate_updated: false,
          orders_sent: false,
        });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse(blockedPool);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);
    await screen.findByText("美图公司");

    await fireEvent.click(screen.getByRole("button", { name: "研报决策台" }));

    expect(await screen.findByRole("region", { name: "研报决策台" })).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1, name: "V4 研报决策台" })).toBeTruthy();
    expect(await screen.findByText("20260730 研报归档未发布")).toBeTruthy();
    expect(screen.getByRole("button", { name: "公众号" }).getAttribute("aria-pressed")).toBe("false");
    expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/lane?research_date=20260730", expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(fetchMock.mock.calls.some(([url]) => url === "/api/v4/research/lane")).toBe(false);
  }, 15_000);

  it("opens the real task status view and returns to the stage workbench", async () => {
    render(App);
    await screen.findByText("美图公司");

    await fireEvent.click(screen.getByRole("button", { name: "任务状态" }));
    expect((await screen.findByRole("alert")).textContent).toContain("EXECUTION_RECEIPT_MISSING:hourly_research");
    expect(screen.getByRole("region", { name: "任务状态" })).toBeTruthy();
    expect(screen.queryByText("美图公司")).toBeNull();

    await fireEvent.click(screen.getByRole("button", { name: "阶段选股" }));

    await waitFor(() => expect(screen.getByText("美图公司")).toBeTruthy());
    expect(screen.queryByRole("region", { name: "任务状态" })).toBeNull();
  }, 10_000);

  it("opens the sector disclosure without changing the structured A/HK candidate columns", async () => {
    render(App);
    expect(await screen.findByText("美图公司")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "美股收盘板块涨跌幅" })).toBeNull();
    const mapPanel = screen.getByText("全球行业参考地图").closest("details")!;
    mapPanel.open = true;
    await fireEvent(mapPanel, new Event("toggle"));
    expect(await screen.findByRole("region", { name: "美股收盘板块涨跌幅" })).toBeTruthy();
    await waitFor(() => expect(document.querySelectorAll("[data-theme-row]")).toHaveLength(24));
    expect(screen.getByText("HK.01357 · 排名 1")).toBeTruthy();
    expect(screen.getByText("82")).toBeTruthy();
    expect(screen.getByText("13.065%")).toBeTruthy();
    expect(screen.getAllByText("09:30初步筛选").length).toBeGreaterThan(0);
    expect(screen.getAllByText("09:35").length).toBeGreaterThan(0);
    expect(screen.getByText("参考快照 · WATCH_ONLY")).toBeTruthy();
    // The static safety note is rendered only after the API payload passes
    // its exact-date, canonical-map and safety-flag validation.  This
    // workbench fixture has no US snapshot directory, so the map must keep
    // its CANNOT_CONFIRM state without presenting a validated guarantee.
    expect(screen.queryByText(/RESEARCH_ONLY=true/)).toBeNull();
    expect(screen.getByText(/只读观察，不打开 BUY gate/)).toBeTruthy();
    expect(screen.getByText("A股选股结果待确认")).toBeTruthy();
    expect(screen.getByText("港股通09:20 / A股09:25竞价选股 阶段 · source rows 1 / requested 159")).toBeTruthy();
    expect(screen.getByRole("region", { name: "A股候选" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "港股通候选" })).toBeTruthy();
    expect(screen.queryByText("支撑位")).toBeNull();
    expect(screen.queryByText("压力位")).toBeNull();
    expect(screen.queryByText("失效位")).toBeNull();
  });

  function aEmptyStage(overrides: Record<string, unknown> = {}) {
    return {
      ...structuredClone(referenceStage),
      status: "PARTIAL_WITH_ROWS",
      stage: { ...referenceStage.stage, display_status: "PARTIAL_WITH_ROWS" },
      markets: {
        A: {
          status: "CANNOT_CONFIRM", source_status: "CANNOT_CONFIRM", selection_status: "CANNOT_CONFIRM",
          requested_rows: null, source_rows: null, selected_rows: null, candidate_count: 0,
          selection_artifact_sha256: null, selection_manifest_receipt_verified: false,
          cannot_confirm: ["SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID"], ...overrides,
        },
        HK: { status: "PARTIAL_WITH_ROWS", source_status: "READY", selected_rows: 10 },
      },
      selected_a_rows: 0, selected_hk_rows: 10, selected_total_rows: 10,
      unified_rows: Array.from({ length: 10 }, (_, index) => ({
        ...referenceStage.unified_rows[0], code: `HK.${String(index + 1).padStart(5, "0")}`,
        name: `港股观察${index + 1}`, rank: index + 1,
      })),
    };
  }
  function useAEmptyStage(payload: unknown) {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(payload);
      return jsonResponse(blockedPool);
    }));
  }

  it("keeps A unknown/null independent from ten partial HK rows", async () => {
    useAEmptyStage(aEmptyStage());
    render(App);
    await screen.findByText("港股观察10");
    const region = screen.getByRole("region", { name: "A股候选" });
    expect(region.textContent).toContain("A股选股结果待确认");
    expect(region.textContent).toContain("缺少有效输入或产物");
    expect(region.textContent).toContain("CANNOT_CONFIRM");
    expect(region.textContent).toContain("SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID");
    expect(region.textContent).not.toContain("PARTIAL_WITH_ROWS");
    expect(region.textContent).not.toContain("A股无主表候选");
    expect(region.textContent).not.toContain("本阶段无入选");
    expect(region.textContent).not.toContain("Futu");
    expect(screen.getByRole("region", { name: "港股通候选" }).querySelectorAll(".candidate-card")).toHaveLength(10);
  });

  it("shows each market's source gaps alongside its partial stage rows", async () => {
    const payload = {
      ...structuredClone(referenceStage),
      status: "PARTIAL_WITH_ROWS",
      selection_mode: "SHARED_STAGE_CENTER_READ_ONLY",
      markets: {
        A: {
          status: "PARTIAL_WITH_ROWS", display_mode: "PARTIAL_WITH_ROWS", source_status: "PARTIAL",
          candidate_count: 1, cannot_confirm: ["NON_FUTU_PUBLIC_QUOTE_FALLBACK_NO_FUTU_L1"],
        },
        HK: {
          status: "PARTIAL_WITH_ROWS", display_mode: "PARTIAL_WITH_ROWS", source_status: "PARTIAL",
          candidate_count: 2,
          cannot_confirm: ["STAGE_RAW_TEMPORAL_CUTOFF_UNVERIFIED", "STAGE_RAW_COVERAGE_OR_SELECTION_COUNTS_UNVERIFIED"],
        },
      },
      selected_a_rows: 1, selected_hk_rows: 2, selected_total_rows: 3,
      unified_rows: [...referenceStage.unified_rows, { market: "A", code: "600004.SH", name: "白云机场" }],
    };
    useAEmptyStage(payload);
    render(App);

    const aMarket = screen.getByRole("region", { name: "A股候选" });
    const hkMarket = screen.getByRole("region", { name: "港股通候选" });
    await within(aMarket).findByText("白云机场");
    expect(within(hkMarket).getByText("美图公司")).toBeTruthy();
    expect(within(aMarket).getByText(/^来源缺口：NON_FUTU_PUBLIC_QUOTE_FALLBACK_NO_FUTU_L1$/)).toBeTruthy();
    expect(within(hkMarket).getByText(/^来源缺口：STAGE_RAW_TEMPORAL_CUTOFF_UNVERIFIED、STAGE_RAW_COVERAGE_OR_SELECTION_COUNTS_UNVERIFIED$/)).toBeTruthy();
    expect(aMarket.textContent).not.toContain("STAGE_RAW_TEMPORAL_CUTOFF_UNVERIFIED");
    expect(hkMarket.textContent).not.toContain("NON_FUTU_PUBLIC_QUOTE_FALLBACK_NO_FUTU_L1");
  });

  const readyZeroA = {
    status: "READY", source_status: "READY", selection_status: "READY",
    requested_rows: 20, source_rows: 20, selected_rows: 0,
    selection_artifact_sha256: "a".repeat(64), selection_manifest_receipt_verified: true, cannot_confirm: [],
  };
  it("confirms A empty selection only for a valid READY zero result", async () => {
    useAEmptyStage(aEmptyStage(readyZeroA));
    render(App);
    await screen.findByText("港股观察10");
    const region = screen.getByRole("region", { name: "A股候选" });
    expect(region.textContent).toContain("A股本阶段无入选");
    expect(region.textContent).not.toContain("A股选股结果待确认");
    expect(region.textContent).not.toContain("PARTIAL_WITH_ROWS");
  });
  it.each([
    { selected_rows: null }, { source_rows: null }, { requested_rows: null },
    { source_status: "CANNOT_CONFIRM" }, { selection_status: "CANNOT_CONFIRM" },
    { selection_artifact_sha256: null }, { selection_manifest_receipt_verified: false },
  ])("does not turn incomplete A receipt/counts into zero: %j", async (gap) => {
    useAEmptyStage(aEmptyStage({ ...readyZeroA, ...gap }));
    render(App);
    await screen.findByText("港股观察10");
    const region = screen.getByRole("region", { name: "A股候选" });
    expect(region.textContent).toContain("A股选股结果待确认");
    expect(region.textContent).toContain("缺少有效输入或产物");
    expect(region.textContent).not.toContain("本阶段无入选");
    expect(region.textContent).not.toContain("Futu");
  });
  it("prioritizes the missing receipt above A empty-result labels", async () => {
    useAEmptyStage(exactMissingStageReceipt("20260730", "STAGE_0925"));
    render(App);
    await screen.findByText("阶段执行回执缺失");
    const region = screen.getByRole("region", { name: "A股候选" });
    expect(region.textContent).toContain("EXACT_DATE_STAGE_RECEIPT_MISSING");
    expect(region.textContent).toContain("行数待确认");
    expect(region.textContent).not.toContain("A股选股结果待确认");
    expect(region.textContent).not.toContain("本阶段无入选");
  });
  it("keeps existing A observation cards when their source remains unconfirmed", async () => {
    const payload = aEmptyStage();
    payload.unified_rows.push({ ...referenceStage.unified_rows[0], market: "A", code: "SH.600000", name: "A股观察样本", stage_display_decision: "观察" });
    useAEmptyStage(payload);
    render(App);
    await screen.findByText("A股观察样本");
    const region = screen.getByRole("region", { name: "A股候选" });
    expect(region.querySelectorAll(".candidate-card")).toHaveLength(1);
    expect(region.textContent).toContain("观察");
    expect(region.querySelector(".empty-card")).toBeNull();
  });

  it("renders the exact D-1/09:20 business state without a missing-evidence placeholder", async () => {
    const d1ReferenceStage = structuredClone(referenceStage) as any;
    d1ReferenceStage.unified_rows = [{
      market: "HK",
      code: "HK.00325",
      name: "布鲁可",
      rank: 1,
      score: 0.836328,
      status: "WAITING_0920_SECOND_FILTER",
      source_mode: "HK_CONNECT_D1_PRESELECT_REFERENCE",
      next_validation_time: "09:20:05",
      trade_status: "WATCH_ONLY",
    }];
    d1ReferenceStage.selected_hk_rows = 1;
    d1ReferenceStage.selected_total_rows = 1;
    d1ReferenceStage.markets.HK.candidate_count = 1;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(d1ReferenceStage);
      return jsonResponse(blockedPool);
    }));

    const { container } = render(App);

    await screen.findByText("布鲁可");
    const hkRegion = await screen.findByRole("region", { name: "港股通候选" });
    expect(within(hkRegion).getByText("D-1参考，待09:20二筛")).toBeTruthy();
    expect(within(hkRegion).getByText("D-1参考分")).toBeTruthy();
    expect(within(hkRegion).getByText("0.836")).toBeTruthy();
    expect(within(hkRegion).queryByText("支撑位")).toBeNull();
    expect(within(hkRegion).queryByText("压力位")).toBeNull();
    expect(within(hkRegion).queryByText("失效位")).toBeNull();
    expect(container.textContent).not.toContain("缺证");
  });

  it("projects exact-date A-share news and research quality scores and D-1 pool provenance", async () => {
    window.history.replaceState({}, "", "/?date=20260730&stage=STAGE_0930_0935");
    const postOpenStage = structuredClone(referenceStage) as any;
    postOpenStage.stage = {
      stage_id: "STAGE_0930_0935",
      label: "09:30-09:35",
      window: "09:30-09:35",
      status: "PARTIAL_WITH_ROWS",
      display_status: "PARTIAL_WITH_ROWS",
    };
    const scoredRow = {
      market: "A",
      code: "A.002353",
      name: "杰瑞股份",
      rank: 1,
      score: 104.090674,
      current_change_pct: 3.3031,
      news_quality_score: 0,
      research_quality_score: 84,
      latest_research_slot: "0900",
      next_validation_time: "09:35:05",
      support_primary_price: 147.74,
      pressure_price: 153.22,
      invalidation_price: 147.74,
      trade_date: "20260730",
      stage_id: "STAGE_0930_0935",
      trade_status: "WATCH_ONLY",
    };
    postOpenStage.unified_rows = [
      scoredRow,
      { ...scoredRow, code: "A.000001", name: "已核无匹配", rank: 2,
        news_quality_score: null, news_evidence_status: "VERIFIED_NO_MATCH",
        news_missing_reason: "截至该阶段的新闻正文未匹配到该股票" },
      { ...scoredRow, code: "A.000002", name: "来源待核样本", rank: 3,
        news_quality_score: null, news_evidence_status: "CANNOT_CONFIRM",
        news_missing_reason: "STAGE_NEWS_SOURCE_OR_NAME_UNVERIFIED" },
      { ...scoredRow, code: "A.000004", name: "补关联样本", rank: 4,
        news_quality_score: null, news_evidence_status: "VERIFIED_READ_ONLY_SUPPLEMENT",
        news_link: { score: 42, article_count: 1 } },
    ];
    postOpenStage.selected_a_rows = 4;
    postOpenStage.selected_hk_rows = 0;
    postOpenStage.selected_total_rows = 4;
    postOpenStage.markets.A.candidate_count = 4;
    postOpenStage.markets.HK.candidate_count = 0;
    const poolWithProvenance = {
      data_status: "PARTIAL_WITH_ROWS",
      trade_date: "20260730",
      market_totals: { A: 1, HK: 0 },
      pools: [{
        pool_id: "a_share_baimao_research_map",
        display_name: "白毛卡点研究池",
        status: "BAIMAO_RESEARCH_MAP_READY",
        pool_size: 1,
        rows: [{ market: "A", symbol: "A.688025", stock_name: "仕佳光子", source_date: "20260729" }],
      }],
      a_all_pool_rows: [],
      rows: [],
      blocking_reasons: [],
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(postOpenStage);
      return jsonResponse(poolWithProvenance);
    }));

    const { container } = render(App);

    await screen.findByText("杰瑞股份");
    const aRegion = await screen.findByRole("region", { name: "A股候选" });
    const scoredCard = screen.getByText("杰瑞股份").closest("article")!;
    expect(within(scoredCard).getByText("新闻分").nextElementSibling?.textContent).toBe("0");
    expect(within(scoredCard).getByText("研报分").nextElementSibling?.textContent).toBe("84");
    expect(within(aRegion).getByText("未匹配相关新闻")).toBeTruthy();
    expect(within(aRegion).getByText("新闻证据待核")).toBeTruthy();
    expect(within(aRegion).getByText("42 · 补关联（1篇）")).toBeTruthy();
    expect(aRegion.textContent).not.toContain("STAGE_NEWS_SOURCE_OR_NAME_UNVERIFIED");
    const baimaoRegion = screen.getByRole("region", { name: "白毛卡点研究池" });
    expect(within(baimaoRegion).getByText("20260729")).toBeTruthy();
    expect(container.textContent).not.toContain("缺证");
  });

  it("loads every stage snapshot into the timeline and explains an empty HK stage", async () => {
    const stageById: Record<string, any> = {};
    const stageIds = [
      "STAGE_0925",
      "STAGE_0930_0935",
      "STAGE_0935_0940",
      "STAGE_0940_0945",
      "STAGE_0945_1030",
      "STAGE_1300_1315",
      "STAGE_1445_1500",
      "STAGE_1545_1555",
    ];
    stageIds.forEach((stageId, index) => {
      const snapshot = structuredClone(referenceStage) as any;
      snapshot.trade_date = "20260730";
      snapshot.stage.stage_id = stageId;
      snapshot.stage.status = index === 0 ? "CANNOT_CONFIRM" : `READY_STAGE_${index + 1}`;
      snapshot.stage.display_status = `真实状态 ${index + 1}`;
      snapshot.selected_a_rows = index === 0 ? 0 : index + 1;
      snapshot.selected_hk_rows = index === 0 ? 0 : index + 2;
      snapshot.selected_total_rows = snapshot.selected_a_rows + snapshot.selected_hk_rows;
      snapshot.markets.A.candidate_count = snapshot.selected_a_rows;
      snapshot.markets.HK.candidate_count = snapshot.selected_hk_rows;
      snapshot.unified_rows = [];
      stageById[stageId] = snapshot;
    });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage-batch?")) {
        return jsonResponse({ schema_version: "v4.stage_timeline_batch.v1", trade_date: "20260730",
          RESEARCH_ONLY: true, production_allowed: false, buy_gate_updated: false, orders_sent: false,
          write_performed: false, stages: stageById });
      }
      if (url.startsWith("/api/v4/workbench/stage")) {
        const stageId = new URL(url, window.location.origin).searchParams.get("stage") || "STAGE_0925";
        return jsonResponse(stageById[stageId]);
      }
      return jsonResponse(blockedPool);
    }));

    render(App);

    expect(await screen.findByText("港股通该阶段无可确认候选")).toBeTruthy();
    const timeline = screen.getByRole("region", { name: "阶段上下文" });
    await waitFor(() => {
      expect(within(timeline).getByText("READY_STAGE_2")).toBeTruthy();
      expect(within(timeline).getByText("A 3 条 / HK 4 条")).toBeTruthy();
      expect(within(timeline).getByText("READY_STAGE_8")).toBeTruthy();
    });
    const stageButtons = within(timeline).getAllByRole("button").slice(0, 8);
    expect(stageButtons.every((button) => !button.textContent?.includes("未加载"))).toBe(true);
    expect(screen.queryByText("港股通候选未加载")).toBeNull();
  });

  it("shows the frozen v1.1 identity and separate A/HK auction refresh times", async () => {
    const v11Stage = structuredClone(referenceStage) as any;
    v11Stage.selection_mode = "V1_1_CHAMPION_DUAL_MARKET";
    v11Stage.response_source = "V3_5_NATIVE_STAGE_SNAPSHOT_WITH_V1_1_CHAMPION";
    v11Stage.reference_snapshot = false;
    v11Stage.opening_second_filter = {
      model_id: "hkconnect_opening_second_filter_v1_1",
      model_version: "1.1",
      champion_contract: "old_v3_rule_guardrail_with_hardcap_and_0920_reference_layer",
      markets: {
        A: { refresh_time: "09:25", strategy: "a_share_v1_1_price_volume_adapter", row_count: 0 },
        HK: { refresh_time: "09:20", strategy: "v1_1_champion", row_count: 20 },
      },
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(v11Stage);
      return jsonResponse(blockedPool);
    }));

    render(App);

    expect(await screen.findByText("v1.1 竞价二筛")).toBeTruthy();
    expect(screen.getByText("hkconnect_opening_second_filter_v1_1")).toBeTruthy();
    expect(screen.getByText("港股 09:20 刷新 · A股 09:25 刷新")).toBeTruthy();
    expect(screen.getByText(/上游预选 159 \/ 同截点证据 1 \/ 阶段候选 0 \/ 入选 0/)).toBeTruthy();
    expect(screen.queryByText(/上游预选 147 \/ 同截点证据 0/)).toBeNull();
    expect(screen.queryByText("参考快照 · WATCH_ONLY")).toBeNull();
  });

  it("keeps exact same-origin date and stage requests", async () => {
    const fetchMock = vi.mocked(fetch);
    render(App);
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith("/api/v1/runs/date-list");
      expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/dates");
      expectPoolRequest("20260730");
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v4/workbench/stage?date=20260730&stage=STAGE_0925&limit=50",
        expect.objectContaining({ cache: "no-store" }),
      );
    });

    await fireEvent.update(screen.getByRole("combobox", { name: "阶段" }), "STAGE_0930_0935");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/api/v4/workbench/stage?date=20260730&stage=STAGE_0930_0935&limit=50",
      expect.objectContaining({ cache: "no-store" }),
    ));
  });

  it("keeps the 50-row A total while rendering the V3 12-card preview", async () => {
    const native0925 = structuredClone(referenceStage) as any;
    native0925.selection_mode = "V3_5_NATIVE_STAGE_SCORE_V1";
    native0925.response_source = "V3_5_NATIVE_STAGE_SNAPSHOT";
    native0925.reference_snapshot = false;
    native0925.markets.A = {
      label: "A股", candidate_count: 50, source_rows: 146, requested_rows: 147,
      source_status: "CANNOT_CONFIRM", data_level: "WATCH_ONLY",
    };
    native0925.unified_rows = Array.from({ length: 50 }, (_unused, index) => ({
      market: "A", symbol: `A.${String(index).padStart(6, "0")}`,
      stock_name: `A-stage-${index + 1}`, stage_rank: String(index + 1),
      stage_score: 200 - index, recommendation_status: "WATCH_ONLY",
    }));
    native0925.selected_a_rows = 50;
    native0925.selected_hk_rows = 0;
    native0925.selected_total_rows = 50;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(native0925);
      return jsonResponse(blockedPool);
    }));

    render(App);

    expect(await screen.findByText("A-stage-1")).toBeTruthy();
    expect(document.querySelectorAll('[aria-label="A股候选"] .candidate-card')).toHaveLength(12);
    expect(screen.queryByText("A-stage-13")).toBeNull();
    expect(screen.queryByText("A股无主表候选")).toBeNull();
    expect(within(screen.getByRole("region", { name: "A股候选" })).getByText("50 条")).toBeTruthy();
    expect(vi.mocked(fetch)).toHaveBeenCalledWith(
      "/api/v4/workbench/stage?date=20260730&stage=STAGE_0925&limit=50",
      expect.objectContaining({ cache: "no-store" }),
    );
  });

  it("does not present post-open level fields as missing evidence during the 09:20 screen", async () => {
    render(App);
    expect(await screen.findByText("美图公司")).toBeTruthy();
    expect(screen.queryByText("支撑位")).toBeNull();
    expect(screen.queryByText("压力位")).toBeNull();
    expect(screen.queryByText("失效位")).toBeNull();
    expect(screen.queryByText(/缺证 6 项/)).toBeNull();
    expect(screen.getByText("09:20阶段只做初筛；支撑/压力/失效位从09:30后阶段生成。")).toBeTruthy();
  });

  it("does not label replay boundary notes as missing fields after 09:30", async () => {
    const replayStage = structuredClone(referenceStage);
    replayStage.stage.stage_id = "STAGE_0930_0935";
    replayStage.unified_rows.forEach((row: any) => {
      row.cannot_confirm = Array(6).fill("REPLAY_BOUNDARY_NOTE");
    });
    delete (replayStage.unified_rows[1] as any).d1_change_pct;
    Object.assign(replayStage.unified_rows[1] as any, {
      current_change_pct: 0.3431,
      support_primary_price: 116.6,
      pressure_price: 117.1,
      invalidation_price: 116.6,
    });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) {
        const stage = structuredClone(replayStage);
        stage.stage.stage_id = new URL(url, window.location.origin).searchParams.get("stage") || "STAGE_0925";
        return jsonResponse(stage);
      }
      return jsonResponse(blockedPool);
    }));
    render(App);
    expect(await screen.findByText("美图公司")).toBeTruthy();
    await fireEvent.update(screen.getByRole("combobox", { name: "阶段" }), "STAGE_0930_0935");
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalledWith(
      "/api/v4/workbench/stage?date=20260730&stage=STAGE_0930_0935&limit=50",
      expect.objectContaining({ cache: "no-store" }),
    ));
    expect(screen.queryByText(/缺证 6 项/)).toBeNull();
    await waitFor(() => expect(screen.getAllByText("支撑位").length).toBeGreaterThan(0));
    expect(screen.getAllByText("压力位").length).toBeGreaterThan(0);
    expect(screen.getAllByText("失效位").length).toBeGreaterThan(0);
    expect(screen.getByText("0.343%")).toBeTruthy();
    expect(screen.queryByText(/待补字段/)).toBeNull();
  });

  it("renders the old V3 A-share post-open fields from the migrated workbench", async () => {
    window.history.replaceState({}, "", "/?date=20260730&stage=STAGE_0930_0935");
    const postOpenStage = structuredClone(referenceStage);
    postOpenStage.stage.stage_id = "STAGE_0930_0935";
    postOpenStage.unified_rows.unshift({
      market: "A",
      code: "A.603137",
      name: "恒尚节能（选）",
      rank: 3,
      score: 140.312345,
      current_change_pct: 4.113,
      stage_display_decision: "A股回踩确认",
      next_validation_time: "09:40",
      support_primary_price: 22.72,
      pressure_price: 24.83,
      invalidation_price: 22.72,
      cannot_confirm: [],
      data_level: "FUTU_A_SHARE_1MIN_CUTOFF_SAFE",
      recommendation_status: "WATCH_ONLY",
    } as any);
    postOpenStage.selected_a_rows = 1;
    postOpenStage.selected_total_rows = 3;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(postOpenStage);
      return jsonResponse(blockedPool);
    }));

    render(App);

    expect(await screen.findByText("恒尚节能（选）")).toBeTruthy();
    expect(screen.getByText("4.113%")).toBeTruthy();
    expect(screen.getByText("140.312")).toBeTruthy();
    expect(screen.getAllByText("22.72")).toHaveLength(2);
    expect(screen.getByText("24.83")).toBeTruthy();
    expect(screen.getByText("09:40")).toBeTruthy();
  });

  it("renders ordinary A-stage source evidence as a collapsed, read-only disclosure", async () => {
    window.history.replaceState({}, "", "/?date=20260730&stage=STAGE_0930_0935");
    const stage = structuredClone(referenceStage);
    stage.stage.stage_id = "STAGE_0930_0935";
    stage.stage.display_status = "阶段输入部分可确认；仅展示 WATCH_ONLY 观察行。";
    (stage.markets as Record<string, any>).A = {
      label: "A股",
      candidate_count: 1,
      source_rows: 1,
      requested_rows: 1,
      data_level: "WATCH_ONLY",
      source_evidence: [
        "pool_id=a_all_pool_rows",
        "source_sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        "pool_provenance_sha256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "pool_status=CANNOT_CONFIRM",
      ],
      cannot_confirm: ["a_d1_premarket_pool:POOL_ARTIFACT_MISSING"],
    };
    stage.unified_rows.unshift({
      market: "A",
      code: "A.600000",
      name: "浦发银行",
      rank: 1,
      score: 82,
      current_change_pct: 1.25,
      stage_display_decision: "观察",
      next_validation_time: "09:40",
      cannot_confirm: [],
      recommendation_status: "WATCH_ONLY",
    } as any);
    stage.selected_a_rows = 1;
    stage.selected_total_rows = 3;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(stage);
      return jsonResponse(blockedPool);
    }));

    render(App);

    expect(await screen.findByText("浦发银行")).toBeTruthy();
    expect(screen.getByText(stage.stage.display_status)).toBeTruthy();
    expect(screen.getByText("1 条")).toBeTruthy();
    expect(screen.getByText("2 条")).toBeTruthy();
    const aEvidence = screen.getByLabelText("A股候选来源证据") as HTMLDetailsElement;
    expect(aEvidence.open).toBe(false);
    expect(within(aEvidence).getByText(/来源证据 · 已提供/)).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "港股通候选" })).queryByText("pool_id=a_all_pool_rows")).toBeNull();

    await fireEvent.click(within(aEvidence).getByText(/来源证据 · 已提供/));
    for (const line of [
      "pool_id=a_all_pool_rows",
      "source_sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "pool_provenance_sha256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "pool_status=CANNOT_CONFIRM",
      "a_d1_premarket_pool:POOL_ARTIFACT_MISSING",
    ]) expect(within(aEvidence).getByText(line, { exact: true })).toBeTruthy();
    expect(aEvidence.open).toBe(true);
    expect(screen.getByText("浦发银行")).toBeTruthy();
    expect(screen.getByText("1 条")).toBeTruthy();
    expect(screen.getByText("2 条")).toBeTruthy();
  });

  it.each([
    ["absent", undefined],
    ["empty", []],
  ])("shows CANNOT_CONFIRM when ordinary A-stage source evidence is %s", async (_label, sourceEvidence) => {
    window.history.replaceState({}, "", "/?date=20260730&stage=STAGE_0930_0935");
    const stage = structuredClone(referenceStage);
    stage.stage.stage_id = "STAGE_0930_0935";
    (stage.markets as Record<string, any>).A = {
      candidate_count: 0,
      source_evidence: sourceEvidence as string[] | undefined,
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(stage);
      return jsonResponse(blockedPool);
    }));

    render(App);

    const aEvidence = screen.getByLabelText("A股候选来源证据") as HTMLDetailsElement;
    expect(within(aEvidence).getByText("来源证据 · CANNOT_CONFIRM")).toBeTruthy();
    await fireEvent.click(within(aEvidence).getByText("来源证据 · CANNOT_CONFIRM"));
    expect(within(aEvidence).getByText("CANNOT_CONFIRM：A股来源证据缺失或为空。")).toBeTruthy();
  });

  it("adapts native replay fields into a complete A-share candidate card", async () => {
    window.history.replaceState({}, "", "/?date=20260730&stage=STAGE_1445_1500");
    const nativeStage = structuredClone(referenceStage);
    nativeStage.stage = {
      stage_id: "STAGE_1445_1500",
      label: "14:45-15:00",
      window: "14:45-15:00",
      status: "PARTIAL_WITH_WATCH_ROWS",
      display_status: "阶段输入部分可确认；仅展示 WATCH_ONLY 观察行。",
    };
    nativeStage.markets.A = {
      label: "A股", candidate_count: 1, source_rows: 147, requested_rows: 147, data_level: "WATCH_ONLY",
    };
    nativeStage.unified_rows = [{
      market: "A",
      symbol: "A.603137",
      stock_name: "Native A",
      stage_rank: "1",
      stage_score: 222.016688,
      open_price: 23.03,
      last_price: 26.21,
      low_price: 23.03,
      high_price: 26.21,
      source_last_bar_time: "15:00:00",
      data_level: "STAGE_RTDATA_LATE_REPLAY",
      recommendation_status: "WATCH_ONLY",
    } as any];
    nativeStage.selected_a_rows = 1;
    nativeStage.selected_hk_rows = 0;
    nativeStage.selected_total_rows = 1;
    nativeStage.selection_mode = "V3_5_NATIVE_STAGE_SCORE_V1";
    nativeStage.response_source = "V3_5_NATIVE_STAGE_SNAPSHOT";
    nativeStage.reference_snapshot = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(nativeStage);
      return jsonResponse(blockedPool);
    }));

    render(App);

    expect(await screen.findByText("Native A")).toBeTruthy();
    expect(screen.getByText("A.603137 · 排名 1")).toBeTruthy();
    expect(screen.getByText("13.808%")).toBeTruthy();
    expect(screen.getByText("222.017")).toBeTruthy();
    expect(screen.getAllByText("23.03")).toHaveLength(2);
    expect(screen.getByText("26.21")).toBeTruthy();
    expect(screen.getByText("15:00:00")).toBeTruthy();
    expect(screen.queryByText("缺证")).toBeNull();
  });

  it("restores the V3 D-1 group order, tables, source state, and collapse controls", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse({
        data_status: "PARTIAL_WITH_ROWS",
        trade_date: "20260730",
        market_totals: { A: 147, HK: 100 },
        hk_pool_version: "0.2",
        hk_pool_role: "D_MINUS_1_MODEL_TOP100",
        pools: [
          { pool_id: "a_d1_premarket_pool", display_name: "A股 D-1 主预选池", pool_size: 19, rows: [{
            market: "A", symbol: "A.300347", stock_name: "泰格医药", pool_rank: 1, pool_score: 134, signal_date: "20260729",
          }] },
          { pool_id: "a_d1_fupan_watchlist_pool", display_name: "A股 D-1 复盘继续观察池", pool_size: 64, rows: [] },
          { pool_id: "a_d1_stage7_fenshi_review_pool", display_name: "A股 D-1 Stage7/分时复盘池", pool_size: 70, rows: [] },
          { pool_id: "a_share_research_recommendation_pool", display_name: "A股研究推荐池", pool_size: 6, rows: [] },
          { pool_id: "a_share_baimao_research_map", display_name: "白毛卡点研究池", pool_size: 0, status: "CANNOT_CONFIRM", cannot_confirm: ["BAIMAO_RESEARCH_MAP_NOT_FOUND"], rows: [] },
          { pool_id: "hkconnect_d1_top100", display_name: "港股通 0.2 D-1 Top100", pool_size: 100, rows: [{
            market: "HK", symbol: "HK.02685", stock_name: "量化派", pool_rank: 3, pool_score: 0.91, signal_date: "20260729",
          }] },
          { pool_id: "wechat_public_account_v3_preselect", display_name: "公众号股票池", pool_size: 43, status: "WECHAT_V3_PRESELECT_READY", cannot_confirm: [{ reason: "RESEARCH_ONLY_NO_BUY_GATE" }], rows: [{
            market: "WECHAT", symbol: "A.600298", stock_name: "安琪酵母", pool_rank: 1, pool_score: 5.644, signal_date: "20260730",
          }] },
        ],
        a_all_pool_rows: [], rows: [],
        blocking_reasons: [],
      });
    }));
    const { container } = render(App);
    expect(await screen.findByText("泰格医药")).toBeTruthy();
    const selector = screen.getByRole("region", { name: "A股 D-1 主预选池" });
    expect(within(selector).getByText("A.300347")).toBeTruthy();
    expect(within(selector).getByText("134.0000")).toBeTruthy();
    expect(within(selector).getByText("20260729")).toBeTruthy();
    expect(screen.getByText("完整 19 条")).toBeTruthy();
    expect(screen.getByText("完整 64 条")).toBeTruthy();
    expect(screen.getByText("完整 70 条")).toBeTruthy();
    expect(screen.getByText("完整 6 条")).toBeTruthy();
    expect(screen.getByText("当前显示 0 / 共 147 条")).toBeTruthy();
    expect(screen.getByText("未生成/待补齐")).toBeTruthy();
    expect(screen.getByText("完整 100 条")).toBeTruthy();
    expect(screen.getByText("完整 43 条")).toBeTruthy();
    expect(screen.getByText("A股研究推荐池")).toBeTruthy();
    expect(screen.getByText("量化派")).toBeTruthy();
    expect(screen.getByText("安琪酵母")).toBeTruthy();
    expect(Array.from(container.querySelectorAll("#preselectGroups > section")).map((node) => node.id)).toEqual([
      "aPreselectGroup", "hkPreselectGroup", "wechatPreselectGroup", "selectorPreselectGroup",
      "fenshiPreselectGroup", "fupanPreselectGroup", "baimaoPreselectGroup", "researchPreselectGroup",
    ]);
    await fireEvent.click(within(selector).getByRole("button", { name: "收起" }));
    expect(within(selector).queryByText("泰格医药")).toBeNull();
    expect(within(selector).getByRole("button", { name: "展开" })).toBeTruthy();
    const baimao = screen.getByRole("region", { name: "白毛卡点研究池" });
    expect(within(baimao).getByText(/CANNOT_CONFIRM/)).toBeTruthy();
    expect(within(baimao).getByText(/BAIMAO_RESEARCH_MAP_NOT_FOUND/)).toBeTruthy();
    const wechat = screen.getByRole("region", { name: "公众号股票池" });
    expect(within(wechat).getAllByText(/WECHAT_V3_PRESELECT_READY/)).toHaveLength(2);
    expect(within(wechat).getByText(/RESEARCH_ONLY_NO_BUY_GATE/)).toBeTruthy();
    expect(within(wechat).getByText(/有效且可追溯的公众号池行可进入阶段候选/)).toBeTruthy();
    expect(within(wechat).getByRole("button", { name: "打开公众号研究归档" })).toBeTruthy();
  });

  it("does not turn an incomplete zero-row pool into a verified empty pool", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse({
        data_status: "PARTIAL_WITH_ROWS",
        trade_date: "20260730",
        market_totals: { A: 0, HK: 0 },
        pools: [
          {
            pool_id: "a_d1_premarket_pool",
            display_name: "A股 D-1 主预选池",
            market: "A",
            pool_size: 0,
            returned_rows: 0,
            complete: false,
            status: "CANNOT_CONFIRM",
            cannot_confirm: ["A_SHARE_V192_PREMARKET_POOL_V3_NOT_MATERIALIZED"],
            rows: [],
          },
          {
            pool_id: "a_d1_stage7_fenshi_review_pool",
            display_name: "A股 D-1 Stage7/分时复盘池",
            market: "A",
            pool_size: 0,
            returned_rows: 0,
            complete: true,
            status: "READY_EMPTY",
            rows: [],
          },
          {
            pool_id: "hkconnect_d1_top100",
            display_name: "港股通 D-1 预选池",
            market: "HK",
            pool_size: 1,
            returned_rows: 1,
            complete: true,
            status: "READY_WITH_ROWS",
            rows: [{ market: "HK", symbol: "HK.00001", stock_name: "保留的已验证行", pool_rank: 1 }],
          },
        ],
        a_all_pool_rows: [],
        rows: [],
        blocking_reasons: [],
      });
    }));

    render(App);

    const incomplete = await screen.findByRole("region", { name: "A股 D-1 主预选池" });
    expect(within(incomplete).getByText("未生成/待补齐")).toBeTruthy();
    expect(within(incomplete).queryByText("完整 0 条")).toBeNull();

    await waitFor(() => {
      const verifiedEmpty = screen.getByRole("region", { name: "A股 D-1 Stage7/分时复盘池" });
      expect(within(verifiedEmpty).getByText("完整 0 条")).toBeTruthy();
    });

    const retainedRows = screen.getByRole("region", { name: "港股通 D-1 预选池" });
    expect(within(retainedRows).getByText("保留的已验证行")).toBeTruthy();
    expect(within(retainedRows).getByText("完整 1 条")).toBeTruthy();

    const emptyWechat = screen.getByRole("region", { name: "公众号股票池" });
    expect(within(emptyWechat).getByText(/只有有效且可追溯的公众号池行可进入阶段候选/)).toBeTruthy();
    expect(within(emptyWechat).queryByRole("table")).toBeNull();
    expect(within(emptyWechat).getByRole("button", { name: "打开公众号研究归档" })).toBeTruthy();
    const emptyBaimao = screen.getByRole("region", { name: "白毛卡点研究池" });
    expect(within(emptyBaimao).getByText(/暂无已核验行/)).toBeTruthy();
    expect(within(emptyBaimao).queryByRole("table")).toBeNull();
  });

  it("opens the exact-date research archive from an unmaterialized公众号 pool", async () => {
    window.history.replaceState({}, "", "/?date=20260917&stage=STAGE_0925");
    const archiveLane = {
      schema_version: "v3_5.research_lane.v1",
      status: "NOT_MATERIALIZED",
      endpoint_mode: "EXACT",
      research_date: "20260917",
      reason: "RESEARCH_LANE_SNAPSHOT_NOT_FOUND",
      write_policy: "read_only",
      recommendation_status: "RESEARCH_ONLY",
      production_allowed: false,
      buy_gate_updated: false,
      orders_sent: false,
    };
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260917", navigation_date: "20260917", stage_dates: ["20260917"], research_dates: ["20260917"], future_target_dates: [] });
      }
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: ["20260917"] });
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse({ ...referenceStage, trade_date: "20260917" });
      if (url === "/api/v4/research/lane?research_date=20260917") return jsonResponse(archiveLane);
      if (url.startsWith("/api/v4/research/wechat/materials?")) {
        return jsonResponse({
          schema_version: "v4.wechat_materials.stage_a.v1",
          status: "NOT_INDEXED",
          query: { date: "20260917", date_basis: "article", q: "", limit: 20 },
          timezone: "Asia/Shanghai",
          items: [], total: 0, returned: 0, next_cursor: null, index_revision: null,
          RESEARCH_ONLY: true, WATCH_ONLY: true, NO_BUY_GATE: true,
          production_allowed: false, buy_gate_updated: false, orders_sent: false,
        });
      }
      return jsonResponse({
        data_status: "PARTIAL_WITH_ROWS",
        trade_date: "20260917",
        market_totals: { A: 0, HK: 0 },
        pools: [
          { pool_id: "wechat_public_account_v3_preselect", status: "CANNOT_CONFIRM", pool_size: 0, returned_rows: 0, rows: [] },
          { pool_id: "a_share_baimao_research_map", status: "CANNOT_CONFIRM", pool_size: 0, returned_rows: 0, rows: [] },
        ],
        a_all_pool_rows: [], rows: [], blocking_reasons: [],
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(App);
    await screen.findByText("美图公司");
    const wechat = await screen.findByRole("region", { name: "公众号股票池" });
    await fireEvent.click(within(wechat).getByRole("button", { name: "打开公众号研究归档" }));

    await screen.findByRole("region", { name: "研报决策台" });
    await waitFor(() => expect((screen.getByLabelText("交易日（日历选择）") as HTMLInputElement).value).toBe("2026-09-17"));
    expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/lane?research_date=20260917", expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(new URL(window.location.href).searchParams.get("date")).toBe("20260917");
    const archiveTab = await screen.findByRole("button", { name: "公众号" });
    await fireEvent.click(archiveTab);
    const archive = await screen.findByRole("region", { name: "公众号研究归档" });
    expect(archive).toBeTruthy();
    expect(screen.getByRole("button", { name: "公众号" }).getAttribute("aria-pressed")).toBe("true");
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/api/v4/research/wechat/materials?") && String(url).includes("date=20260917"))).toBe(true);

    await fireEvent.click(screen.getByRole("button", { name: "全部" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "公众号" }).getAttribute("aria-pressed")).toBe("false"));
  });

  it("keeps the V3 pool tables complete instead of merging or truncating groups", async () => {
    const aRows = Array.from({ length: 25 }, (_, index) => ({
      market: "A", symbol: `A.${String(index).padStart(6, "0")}`,
      stock_name: `A候选${index}`, pool_rank: index + 1,
    }));
    const hkRows = Array.from({ length: 25 }, (_, index) => ({
      market: "HK", symbol: `HK.${String(index).padStart(5, "0")}`,
      stock_name: `HK候选${index}`, pool_rank: index + 1,
    }));
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/tasks/status")) return jsonResponse(taskStatus);
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse({
        data_status: "PARTIAL_WITH_ROWS",
        trade_date: "20260730",
        market_totals: { A: 25, HK: 25 },
        pools: [
          { pool_id: "a_d1_premarket_pool", market: "A", pool_size: 25, rows: aRows },
          { pool_id: "hkconnect_d1_top100", market: "HK", pool_size: 25, rows: hkRows },
        ],
        a_all_pool_rows: [], rows: [],
        blocking_reasons: [],
      });
    }));
    const { container } = render(App);
    expect(await screen.findByText("A候选0")).toBeTruthy();
    expect(screen.getByText("A候选24")).toBeTruthy();
    expect(screen.getByText("HK候选24")).toBeTruthy();
    expect(container.querySelectorAll(".pool-card")).toHaveLength(0);
    expect(within(screen.getByRole("region", { name: "A股 D-1 主预选池" })).getAllByRole("row")).toHaveLength(26);
    expect(within(screen.getByRole("region", { name: "港股通 D-1 预选池" })).getAllByRole("row")).toHaveLength(26);
  });

  it("paginates the A summary without changing stage inputs and ignores a slower prior page after a date change", async () => {
    window.history.replaceState({}, "", "/?date=20260730&stage=STAGE_0925");
    let resolveOldPage!: (response: ReturnType<typeof jsonResponse>) => void;
    let pageTwoRequests = 0;
    const oldPageResponse = new Promise<ReturnType<typeof jsonResponse>>((resolve) => { resolveOldPage = resolve; });
    const poolPage = (date: string, offset: number) => {
      const returnedRows = offset === 0 ? 200 : 171;
      const rows = Array.from({ length: returnedRows }, (_, index) => ({
        market: "A",
        symbol: `A.${date}.${offset + index}`,
        stock_name: `A候选${offset + index}`,
        pool_rank: offset + index + 1,
      }));
      const hasMore = offset === 0;
      return {
        trade_date: date,
        input_fingerprint: date === "20260730" ? "a".repeat(64) : "b".repeat(64),
        data_status: "PARTIAL_WITH_ROWS",
        market_totals: { A: 371, HK: 100 },
        a_all_pool_row_count: 371,
        a_all_pool_complete: offset > 0,
        a_all_pool_rows: rows,
        pools: [],
        pool_count: 0,
        rows: [],
        blocking_reasons: [],
        pagination: {
          offset,
          limit: 200,
          next_offset: hasMore ? 200 : null,
          has_more: hasMore,
          complete: !hasMore,
          arrays: {
            a_all_pool_rows: {
              total_rows: 371,
              offset,
              limit: 200,
              returned_rows: returnedRows,
              has_more: hasMore,
              next_offset: hasMore ? 200 : null,
              complete: !hasMore,
            },
          },
          pools: {},
        },
      };
    };
    const fetchMock = vi.fn(async (url: string, _options?: RequestInit) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({
          default_date: "20260730",
          stage_dates: ["20260730", "20260731"],
          future_target_dates: [],
        });
      }
      if (url.startsWith("/api/v4/workbench/stage?")) {
        const request = new URL(url, window.location.origin);
        const response = structuredClone(referenceStage) as any;
        response.trade_date = request.searchParams.get("date");
        response.stage.stage_id = request.searchParams.get("stage");
        response.unified_rows = [];
        response.selected_hk_rows = 0;
        response.selected_total_rows = 0;
        return jsonResponse(response);
      }
      if (url.startsWith("/api/v4/preselection-pools?")) {
        const request = new URL(url, window.location.origin);
        const date = request.searchParams.get("date") || "";
        const offset = Number(request.searchParams.get("offset"));
        if (date === "20260730" && offset === 200) {
          pageTwoRequests += 1;
          if (pageTwoRequests > 1) return oldPageResponse;
        }
        return jsonResponse(poolPage(date, offset));
      }
      return jsonResponse({});
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);

    expect((await screen.findByTestId("pool-page-label")).textContent).toContain("第 1 / 2 页 · 本页 200 / 共 371 条");
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.startsWith("/api/v4/workbench/stage-batch?"))).toBe(true));
    expect(fetchMock.mock.calls.filter(([url]) => url.startsWith("/api/v4/workbench/stage?"))).toHaveLength(1);
    const stageCallsBeforePage = fetchMock.mock.calls.filter(([url]) => url.startsWith("/api/v4/workbench/stage?")).length;
    await fireEvent.click(screen.getByTestId("pool-page-next"));
    await waitFor(() => expectPoolRequest("20260730", 200));
    const pageTwoLabel = await screen.findByTestId("pool-page-label");
    expect(pageTwoLabel.textContent).toContain("第 2 / 2 页 · 本页 171 / 共 371 条");
    expect((screen.getByTestId("pool-page-next") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId("pool-page-previous") as HTMLButtonElement).disabled).toBe(false);
    expect(within(screen.getByRole("region", { name: "A股所有预选池汇总" })).getByText("PARTIAL_WITH_ROWS", { selector: "strong" })).toBeTruthy();
    expect(screen.queryByText("完整 371 条")).toBeNull();
    expect(fetchMock.mock.calls.filter(([url]) => url.startsWith("/api/v4/workbench/stage?")).length).toBe(stageCallsBeforePage);
    expect(new URL(fetchMock.mock.calls.find(([url]) => url === poolRequestUrl("20260730", 200))![0], window.location.origin).searchParams.has("stage")).toBe(false);

    await fireEvent.click(screen.getByTestId("pool-page-previous"));
    await waitFor(() => expect(screen.getByTestId("pool-page-label").textContent).toContain("第 1 / 2 页 · 本页 200 / 共 371 条"));
    await fireEvent.click(screen.getByTestId("pool-page-next"));
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === poolRequestUrl("20260730", 200))).toHaveLength(2));

    await fireEvent.change(screen.getByLabelText("交易日（日历选择）"), { target: { value: "2026-07-31" } });
    await waitFor(() => expectPoolRequest("20260731", 0));
    await waitFor(() => expect(screen.getByTestId("pool-page-label").textContent).toContain("第 1 / 2 页 · 本页 200 / 共 371 条"));
    const priorPageCalls = fetchMock.mock.calls.filter(([url]) => url === poolRequestUrl("20260730", 200));
    expect((priorPageCalls.at(-1)?.[1] as RequestInit).signal?.aborted).toBe(true);
    resolveOldPage(jsonResponse(poolPage("20260730", 200)));
    await waitFor(() => expect(screen.getByTestId("selected-date-context").textContent).toContain("2026-07-31"));
    expect(screen.getByTestId("pool-page-label").textContent).toContain("第 1 / 2 页 · 本页 200 / 共 371 条");
    expect(screen.getByText("A候选0")).toBeTruthy();
    expect(screen.queryByText("A候选200")).toBeNull();
    expect(fetchMock.mock.calls.some(([url]) => {
      if (!url.startsWith("/api/v4/workbench/stage?")) return false;
      return new URL(url, window.location.origin).searchParams.has("offset");
    })).toBe(false);
  });

  it("opens one exact-date A/H review without a cross-date request", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url === "/api/v4/review?date=20260730") return jsonResponse(closeReview);
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse(blockedPool);
    }));
    const fetchMock = vi.mocked(fetch);
    const { container } = render(App);
    await screen.findByText("美图公司");
    const dashboard = screen.getByRole("main");
    const poolButton = within(container.querySelector("nav")!).getByRole("button", { name: "D-1 预选池" });
    expect(container.querySelector("#unifiedPreselectPanel")).not.toBeNull();
    expect(dashboard.classList.contains("review-scroll-viewport")).toBe(false);

    const closeButton = screen.getByText("9. 16:10 港股通正式收盘：0.2 × 七阶段 Top20").closest("button")!;
    const openingButton = screen.getByText("1. 港股通09:20 / A股09:25竞价选股").closest("button")!;
    const reviewEntry = within(container.querySelector("nav")!).getByRole("button", { name: "A股复盘" });
    await fireEvent.click(reviewEntry);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/v4/review?date=20260730"));
    expect(container.contains(closeButton)).toBe(false); // Review owns the first screen, not the stage timeline.
    expect(reviewEntry.classList.contains("active")).toBe(true);
    expect(container.contains(openingButton)).toBe(false);
    expect(container.querySelector("#unifiedPreselectPanel")).toBeNull();
    expect(dashboard.classList.contains("review-scroll-viewport")).toBe(true);
    expect(dashboard.tabIndex).toBe(0);
    await waitFor(() => expect(container.querySelector(".review-view")).not.toBeNull());
    const reviewPanel = within(container.querySelector(".review-view")!);
    expect(reviewPanel.getByRole("heading", { name: "收盘复盘" })).toBeTruthy();
    expect(reviewPanel.getByRole("heading", { name: "A股复盘" })).toBeTruthy();
    expect(reviewPanel.getByRole("heading", { name: "HK 收盘复盘" })).toBeTruthy();
    expect(reviewPanel.getByTestId("hk-formal-model-fallback").textContent).toContain("研究观察字段 CANNOT_CONFIRM");
    expect(reviewPanel.getByText("3/20")).toBeTruthy();
    expect(reviewPanel.getByText("七阶段并集")).toBeTruthy();
    expect(reviewPanel.getByText("2/20")).toBeTruthy();
    expect(reviewPanel.getByText("布鲁可")).toBeTruthy();
    expect(reviewPanel.getByText("仅0.2")).toBeTruthy();
    expect(reviewPanel.getByText("A_REVIEW_GAP")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalledWith("/api/v4/review?date=20260729");

    await fireEvent.click(poolButton);
    const pool = await screen.findByRole("region", { name: "统一预选池" });
    await waitFor(() => expect(document.activeElement).toBe(pool));
    expect(container.querySelector(".review-view")).toBeNull();
    expect(dashboard.classList.contains("review-scroll-viewport")).toBe(false);
    expect(dashboard.hasAttribute("tabindex")).toBe(false);
    expect(new URLSearchParams(window.location.search).get("view")).toBeNull();
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260730");
  });

  it("requests HK owner evidence only for the current 18874 date, with the publication pin", async () => {
    const dom = (globalThis as typeof globalThis & { jsdom: { reconfigure(options: { url: string }): void } }).jsdom;
    const previousUrl = window.location.href;
    dom.reconfigure({ url: "http://localhost:18874/?date=20261207&view=review" });
    const pin = "a".repeat(64);
    let ownerReads = 0;
    const fetchMock = vi.fn(async (value: string) => {
      const { pathname, searchParams } = new URL(value, window.location.origin);
      if (pathname === "/api/v1/runs/date-list") return jsonResponse({
        publication_id: pin, source_scope: "COMMITTED_PUBLICATION_REFERENCES",
        default_date: "20261207", system_date: "20261207", navigation_date: "20261207",
        stage_dates: ["20261204", "20261207"], review_dates: ["20261204", "20261207"],
        future_target_dates: [],
      });
      if (pathname === "/api/v4/review") {
        const envelope = { ...closeReview, publication_id: pin, trade_date: searchParams.get("date") };
        if (searchParams.get("owner_live") !== "true") return jsonResponse(envelope);
        return jsonResponse({
          ...envelope,
          market_reviews: {
            ...envelope.market_reviews,
            HK: {
              ...envelope.market_reviews.HK,
              status: "PARTIAL",
              model_selection_review: {
                ...envelope.market_reviews.HK.model_selection_review,
                owner_observation: {
                  scope: "OWNER_CLOSE_READ_ONLY", observed_at: "2026-12-07T16:10:00+08:00",
                  close_snapshot_rows: 467 + ++ownerReads, verified_stage_count: 0, expected_stage_count: 7,
                },
              },
            },
          },
        });
      }
      return jsonResponse({ ...blockedPool, publication_id: pin, trade_date: searchParams.get("date") });
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      const { container } = render(App);
      await waitFor(() => expect(container.querySelector("[data-review-focus=HK]")).not.toBeNull());
      const live = "/api/v4/review?date=20261207&owner_live=true&publication_id=" + pin;
      const historical = "/api/v4/review?date=20261204&publication_id=" + pin;
      const sealed = "/api/v4/review?date=20261207&publication_id=" + pin;
      expect(fetchMock).toHaveBeenCalledWith(live);
      const readReview = () => screen.getByRole("button", { name: "重新读取所选日期复盘" });
      const observation = () => screen.getByTestId("hk-owner-close-observation");
      expect(observation().textContent).toContain("468 行收盘快照");
      await fireEvent.click(readReview());
      await waitFor(() => expect(observation().textContent).toContain("469 行收盘快照"));
      expect(fetchMock.mock.calls.filter(([url]) => url === live)).toHaveLength(2);

      const date = screen.getByLabelText("交易日（日历选择）");
      await fireEvent.change(date, { target: { value: "2026-12-04" } });
      await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(historical));
      await waitFor(() => expect(container.querySelector("[data-review-focus=HK]")).not.toBeNull());
      await fireEvent.click(readReview());
      await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === historical)).toHaveLength(2));
      expect(screen.queryByTestId("hk-owner-close-observation")).toBeNull();
      expect(fetchMock).not.toHaveBeenCalledWith("/api/v4/review?date=20261204&owner_live=true&publication_id=" + pin);

      await fireEvent.change(date, { target: { value: "2026-12-07" } });
      await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === live)).toHaveLength(3));
      await waitFor(() => expect(container.querySelector("[data-review-focus=HK]")).not.toBeNull());
      await fireEvent.click(screen.getByRole("button", { name: "A股复盘" }));
      await waitFor(() => expect(container.querySelector("[data-review-focus=A]")).not.toBeNull());
      expect(fetchMock).toHaveBeenCalledWith(sealed);

      await fireEvent.click(screen.getByRole("button", { name: "研究复盘" }));
      await waitFor(() => expect(container.querySelector("[data-review-focus=research]")).not.toBeNull());
      expect(screen.queryByTestId("hk-owner-close-observation")).toBeNull();
      await fireEvent.click(readReview());
      await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url === sealed)).toHaveLength(2));
      expect(fetchMock.mock.calls.filter(([url]) => url === live)).toHaveLength(3);
    } finally {
      dom.reconfigure({ url: previousUrl });
    }
  });

  it("keeps a missing selected date local instead of falling back", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({
          default_date: "20260730",
          stage_dates: ["20260730"],
          review_dates: ["20260730", "20260729"],
          future_target_dates: [],
        });
      }
      if (url === "/api/v4/review?date=20260730") {
        return jsonResponse({
          trade_date: "20260730",
          market_reviews: { A: {
            status: "NOT_MATERIALIZED", headline: "A-share review", market_regime: "CANNOT_CONFIRM", risk_tone: "CANNOT_CONFIRM",
            big_picture: [], mainlines: [], core_stocks: [], observation_pool: [], next_day_trigger_tree: [], quality_gate: [],
            cannot_confirm: ["A_SHARE_REVIEW_NOT_MATERIALIZED"], production_allowed: false, buy_gate_updated: false, orders_sent: false,
          }, HK: { model_selection_review: {
            status: "BLOCKED_CLOSE_DATA",
            models: {},
            stage_union: { evidence_status: "MISSING" },
            close_top20: [],
            cannot_confirm: ["HKCONNECT_DAILY_REVIEW_NOT_FOUND"],
          } } }, production_allowed: false, buy_gate_updated: false, orders_sent: false,
        });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse(blockedPool);
    }));
    render(App);
    await screen.findByText("美图公司");

    await fireEvent.click(screen.getByText("9. 16:10 港股通正式收盘：0.2 × 七阶段 Top20").closest("button")!);

    expect(await screen.findByText("该交易日复盘尚未生成")).toBeTruthy();
    expect(screen.getByText("A_SHARE_REVIEW_NOT_MATERIALIZED")).toBeTruthy();
    expect(vi.mocked(fetch)).not.toHaveBeenCalledWith("/api/v4/review?date=20260729");
  });

  it("does not let a slow prior-date review overwrite the newly selected date", async () => {
    let resolveOldReview!: (response: ReturnType<typeof jsonResponse>) => void;
    const oldReviewResponse = new Promise<ReturnType<typeof jsonResponse>>((resolve) => { resolveOldReview = resolve; });
    const newerReview = structuredClone(closeReview);
    newerReview.trade_date = "20260729";
    newerReview.market_reviews.A.headline = "D29 exact review";
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260729", "20260730"], future_target_dates: [] });
      }
      if (url === "/api/v4/review?date=20260730") return oldReviewResponse;
      if (url === "/api/v4/review?date=20260729") return jsonResponse(newerReview);
      if (url.includes("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse(blockedPool);
    }));
    render(App);
    await screen.findByText("美图公司");

    void fireEvent.click(screen.getByText("9. 16:10 港股通正式收盘：0.2 × 七阶段 Top20").closest("button")!);
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalledWith("/api/v4/review?date=20260730"));
    await fireEvent.change(screen.getByLabelText("交易日（日历选择）"), { target: { value: "2026-07-29" } });
    expect(await screen.findByText("D29 exact review")).toBeTruthy();

    resolveOldReview(jsonResponse(closeReview));
    await waitFor(() => expect(screen.getByText("D29 exact review")).toBeTruthy());
    expect(screen.queryByText("A-share review")).toBeNull();
  });

  it("matches the old V3 native calendar bounds and keeps all three date classes isolated", async () => {
    const historicalStage = {
      ...structuredClone(referenceStage),
      trade_date: "20260729",
      unified_rows: [{
        ...structuredClone(referenceStage.unified_rows[0]),
        code: "HK.00029",
        name: "仅属于20260729",
      }],
      selected_a_rows: 0,
      selected_hk_rows: 1,
      selected_total_rows: 1,
    };
    const emptyStage = {
      ...structuredClone(referenceStage),
      trade_date: "20260731",
      unified_rows: [],
      selected_a_rows: 0,
      selected_hk_rows: 0,
      selected_total_rows: 0,
      selection_mode: "V3_5_NATIVE_STAGE_SCORE_V1",
      reference_snapshot: false,
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({
          default_date: "20260730",
          stage_dates: ["20260730"],
          review_dates: ["20260729"],
          future_target_dates: ["20260731"],
        });
      }
      if (url.includes("/api/v4/workbench/stage") && url.includes("date=20260730")) {
        return jsonResponse(referenceStage);
      }
      if (url.includes("/api/v4/workbench/stage") && url.includes("date=20260729")) {
        return jsonResponse(historicalStage);
      }
      if (url.includes("/api/v4/workbench/stage")) return jsonResponse(emptyStage);
      return jsonResponse(blockedPool);
    }));
    render(App);

    const dateInput = screen.getByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(dateInput.value).toBe("2026-07-30"));
    expect(dateInput.min).toBe("2026-07-29");
    expect(dateInput.max).toBe("2026-07-31");
    expect(dateInput.hasAttribute("list")).toBe(false);
    expect(document.querySelector("datalist")).toBeNull();

    await fireEvent.change(dateInput, {
      target: { value: "2026-07-29" },
    });
    await waitFor(() => {
      expectPoolRequest("20260729");
      expect(vi.mocked(fetch)).toHaveBeenCalledWith(
        "/api/v4/workbench/stage?date=20260729&stage=STAGE_0925&limit=50",
        expect.objectContaining({ cache: "no-store" }),
      );
      expect(screen.getByText("仅属于20260729")).toBeTruthy();
      expect(screen.queryByText("美图公司")).toBeNull();
    });

    await fireEvent.change(dateInput, {
      target: { value: "2026-07-31" },
    });
    await waitFor(() => {
      expectPoolRequest("20260731");
      expect(vi.mocked(fetch)).toHaveBeenCalledWith(
        "/api/v4/workbench/stage?date=20260731&stage=STAGE_0925&limit=50",
        expect.objectContaining({ cache: "no-store" }),
      );
      expect(screen.queryByText("仅属于20260729")).toBeNull();
      expect(screen.queryByText("美图公司")).toBeNull();
    });

    await fireEvent.change(dateInput, {
      target: { value: "2026-07-28" },
    });
    expect(dateInput.validationMessage).toBe("请选择日历中的有效交易日");
    expect(dateInput.value).toBe("2026-07-31");
    expect(vi.mocked(fetch)).not.toHaveBeenCalledWith(poolRequestUrl("20260728"));
  });

  it("keeps the ensure result visible after reloading the stage snapshot", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string, options?: RequestInit) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({
          default_date: "20260730",
          stage_dates: ["20260730"],
          future_target_dates: [],
        });
      }
      if (options?.method === "POST") {
        return jsonResponse({ ok: true, ensure_status: "ALREADY_COMPLETE" });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse(blockedPool);
    }));
    render(App);
    await screen.findByText("美图公司");

    await fireEvent.click(screen.getByRole("button", { name: "运行 / 恢复当前阶段" }));

    expect(await screen.findByText("最近运行：ALREADY_COMPLETE")).toBeTruthy();
  }, 20_000);

  it("renders V3 source names and truthful truncated A-share summary counts", async () => {
    window.history.replaceState({}, "", "/?date=20260817&stage=STAGE_0925");
    const sourceRow = {
      market: "A",
      symbol: "A.002446",
      stock_name: "盛路通信",
      display_name: "盛路通信（选）",
      source_tag: "V192_SELECTOR",
      source_tags: "（选）",
      source_lanes: "selector_lane",
      pool_rank: 1,
      pool_score: 10.2,
      signal_date: "20260814",
    };
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260817", stage_dates: ["20260817"], future_target_dates: [] });
      }
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [] });
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse({
        data_status: "PARTIAL_WITH_ROWS",
        trade_date: "20260817",
        market_totals: { A: 203, HK: 0 },
        pools: [{
          pool_id: "a_d1_premarket_pool",
          display_name: "A股 D-1 主预选池",
          market: "A",
          pool_size: 1,
          rows: [sourceRow],
        }],
        a_all_pool_rows: [sourceRow],
        rows: [sourceRow],
        blocking_reasons: [],
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(App);

    expect((await screen.findAllByText("盛路通信（选）")).length).toBeGreaterThan(0);
    const summary = await screen.findByRole("region", { name: "A股所有预选池汇总" });
    expect(within(summary).getByText("当前显示 1 / 共 203 条")).toBeTruthy();
    expect(within(summary).getByText("盛路通信（选）")).toBeTruthy();
    const sourceCell = within(summary).getByText("（选）").closest("td");
    expect(sourceCell?.textContent).toBe("（选）");
  });

  it("rejects a preselection response whose date evidence is wrong", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse({ ...blockedPool, trade_date: "20260729" });
    }));

    render(App);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("日期证据错误");
    expect(screen.queryByRole("region", { name: "A股所有预选池汇总" })).toBeNull();
  });

  it("rejects a preselection response with missing date evidence", async () => {
    const missingPool = { ...blockedPool } as Record<string, unknown>;
    delete missingPool.trade_date;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse(missingPool);
    }));

    render(App);

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("日期证据错误");
    expect(screen.queryByRole("region", { name: "A股所有预选池汇总" })).toBeNull();
  });

  it("rejects a close review response whose trade date is wrong", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url === "/api/v4/review?date=20260730") return jsonResponse({ ...closeReview, trade_date: "20260729" });
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse({ ...blockedPool, trade_date: "20260730" });
    }));

    render(App);
    await screen.findByText("美图公司");
    await fireEvent.click(screen.getByRole("button", { name: "A股复盘" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("日期证据错误");
    expect(screen.queryByText("A-share review")).toBeNull();
  });

  it("rejects a close review response with missing trade date", async () => {
    const missingDate = { ...closeReview } as Record<string, unknown>;
    delete missingDate.trade_date;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260730", stage_dates: ["20260730"], future_target_dates: [] });
      }
      if (url === "/api/v4/review?date=20260730") return jsonResponse(missingDate);
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(referenceStage);
      return jsonResponse({ ...blockedPool, trade_date: "20260730" });
    }));

    render(App);
    await screen.findByText("美图公司");
    await fireEvent.click(screen.getByRole("button", { name: "A股复盘" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("日期证据错误");
    expect(screen.queryByText("A-share review")).toBeNull();
  });

  it("keeps an explicit historical date ahead of date_anchor and bypasses the HTTP cache", async () => {
    window.history.replaceState({}, "", "/?date=20260825&stage=STAGE_0925&date_anchor=20260826");
    const exactStage = structuredClone(referenceStage) as any;
    exactStage.trade_date = "20260825";
    exactStage.stage.stage_id = "STAGE_0925";
    exactStage.stage.status = "PARTIAL_WITH_ROWS";
    const fetchMock = vi.fn(async (url: string, _options?: RequestInit) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260826", stage_dates: ["20260826"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(exactStage);
      return jsonResponse({ ...blockedPool, trade_date: "20260825" });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(App);

    const dateInput = screen.getByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(dateInput.value).toBe("2026-08-25"));
    const stageCalls = fetchMock.mock.calls.filter(([url]) => url.startsWith("/api/v4/workbench/stage"));
    expect(stageCalls.length).toBeGreaterThan(0);
    expect(stageCalls.every(([url, options]) => {
      const requestUrl = new URL(url, window.location.origin);
      return requestUrl.searchParams.get("date") === "20260825"
        && requestUrl.searchParams.get("stage") !== "20260826"
        && (options as RequestInit | undefined)?.cache === "no-store";
    })).toBe(true);
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("date_anchor=20260826"))).toBe(false);
  });

  it("lets one same-date revalidation replace an accepted but stale primary snapshot", async () => {
    window.history.replaceState({}, "", "/?date=20260825&stage=STAGE_0925");
    const oldStage = structuredClone(referenceStage) as any;
    oldStage.trade_date = "20260825";
    oldStage.unified_rows = [{ ...oldStage.unified_rows[0], code: "HK.OLD", name: "旧阶段快照" }];
    oldStage.selected_hk_rows = 1;
    oldStage.selected_total_rows = 1;
    oldStage.markets.HK.candidate_count = 1;
    const refreshedStage = structuredClone(oldStage) as any;
    refreshedStage.unified_rows = [{ ...oldStage.unified_rows[0], code: "HK.NEW", name: "同日重验证快照" }];
    let primaryStageCalls = 0;
    let resolveRefresh!: (response: ReturnType<typeof jsonResponse>) => void;
    const refreshResponse = new Promise<ReturnType<typeof jsonResponse>>((resolve) => { resolveRefresh = resolve; });
    const fetchMock = vi.fn(async (url: string, options?: RequestInit) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260825", stage_dates: ["20260825"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) {
        const stageId = new URL(url, window.location.origin).searchParams.get("stage");
        if (stageId === "STAGE_0925") {
          primaryStageCalls += 1;
          if (primaryStageCalls === 1) return jsonResponse(oldStage);
          return refreshResponse;
        }
        const stage = structuredClone(oldStage) as any;
        stage.stage.stage_id = stageId;
        return jsonResponse(stage);
      }
      return jsonResponse({ ...blockedPool, trade_date: "20260825" });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(App);

    expect(await screen.findByText("旧阶段快照")).toBeTruthy();
    expect(primaryStageCalls).toBe(1);
    await fireEvent.click(screen.getByRole("button", { name: "刷新快照" }));
    await waitFor(() => expect(primaryStageCalls).toBe(2));
    resolveRefresh(jsonResponse(refreshedStage));
    expect(await screen.findByText("同日重验证快照")).toBeTruthy();
    expect(screen.queryByText("旧阶段快照")).toBeNull();
  });

  it("settles every timeline cell when the selected stage request fails", async () => {
    window.history.replaceState({}, "", "/?date=20260825&stage=STAGE_0925");
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260825", stage_dates: ["20260825"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return { ok: false, json: async () => ({}) };
      return jsonResponse({ ...blockedPool, trade_date: "20260825" });
    }));

    render(App);

    const timeline = await screen.findByRole("region", { name: "阶段上下文" });
    await screen.findByRole("alert");
    await waitFor(() => {
      const stageButtons = within(timeline).getAllByRole("button").slice(0, 8);
      expect(stageButtons.every((button) => !button.textContent?.includes("读取中"))).toBe(true);
    });
  });

  it("keeps natural and controlled recovery evidence visibly separate", async () => {
    window.history.replaceState({}, "", "/?date=20260825&stage=STAGE_0925");
    const lineageStage = structuredClone(referenceStage) as any;
    lineageStage.trade_date = "20260825";
    lineageStage.stage.stage_id = "STAGE_0925";
    lineageStage.stage_lineage = {
      natural: {
        label: "ORIGINAL_NATURAL_RUN",
        status: "CANNOT_CONFIRM",
        origin: "ORIGINAL_NATURAL_RUN",
        receipt_sha256: "feb1c1c61b0c0608b5ddf73ccaf7a54137994c9d78921d086f9d80ef7042f530",
        write_performed: false,
      },
      recovery: {
        label: "CONTROLLED_RECOVERY",
        status: "PARTIAL_WITH_ROWS",
        origin: "CONTROLLED_RECOVERY",
        receipt_sha256: "recovery-receipt-sha-0925",
        write_performed: false,
        markets: { A: { selected_rows: 10 }, HK: { selected_rows: 10 } },
      },
      cannot_confirm: ["NATURAL_RECEIPT_CANNOT_CONFIRM"],
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20260825", stage_dates: ["20260825"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(lineageStage);
      return jsonResponse({ ...blockedPool, trade_date: "20260825" });
    }));

    render(App);

    expect(await screen.findByText("ORIGINAL_NATURAL_RUN")).toBeTruthy();
    expect(screen.getByText("CONTROLLED_RECOVERY")).toBeTruthy();
    expect(screen.getByText("feb1c1c61b0c0608b5ddf73ccaf7a54137994c9d78921d086f9d80ef7042f530")).toBeTruthy();
    expect(screen.getByText("recovery-receipt-sha-0925")).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "阶段运行血缘" })).getByText("status=CANNOT_CONFIRM")).toBeTruthy();
    expect(within(screen.getByRole("region", { name: "阶段运行血缘" })).getAllByText("write=false")).toHaveLength(2);
  });

  it("shows scoped HK operating evidence separately from four-lane formal qualification", async () => {
    const stage = structuredClone(referenceStage) as any;
    stage.trade_date = "20261014";
    stage.stage.stage_id = "STAGE_0945_1030";
    stage.stage.window = "09:45-10:30";
    stage.unified_rows = [{
      market: "HK", code: "HK.00001", name: "研究观察行", rank: 1,
      source_mode: "HK_CONNECT_FOUR_LANE", formal_eligible: false,
    }];
    stage.execution_evidence = {
      status: "SELECTION_REFERENCES_PARTIALLY_BOUND_EXECUTION_UNVERIFIED",
      trade_date: "20261014", stage_id: "STAGE_0945_1030",
      execution_verified: false, natural_verified: false,
      markets: { HK_CONNECT: { selection_binding: "BOUND_TO_VERIFIED_SELECTION" } },
      selection_artifact_bindings: { HK_CONNECT: { status: "BOUND_TO_VERIFIED_SELECTION_TRIO" } },
      operating_execution_by_market: {
        A_SHARE: { status: "CANNOT_CONFIRM", scope_markets: [], cannot_confirm: ["MARKET_NOT_IN_INDEPENDENT_REVIEW_SCOPE"] },
        HK_CONNECT: { status: "VERIFIED", scope_markets: ["HK_CONNECT"], cannot_confirm: [] },
      },
      cannot_confirm: ["AGGREGATE_EXECUTION_SCOPE_NOT_COVERED"],
      production_allowed: false, buy_gate_updated: false, orders_sent: false,
    };
    window.history.replaceState({}, "", "/?date=20261014&stage=STAGE_0945_1030");
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "20261014", stage_dates: ["20261014"], future_target_dates: [] });
      }
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse(stage);
      return jsonResponse({ ...blockedPool, trade_date: "20261014" });
    }));

    render(App);

    const lineage = await screen.findByRole("region", { name: "阶段运行血缘" });
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).startsWith("/api/v4/workbench/stage"))).toBe(true));
    await waitFor(() => expect(lineage.textContent).toContain("HK_CONNECT独立运行事实"));
    expect(within(lineage).getByText(/HK_CONNECT独立运行事实：VERIFIED；核验范围：HK_CONNECT/)).toBeTruthy();
    expect(within(lineage).getByText(/A_SHARE独立核验缺口：MARKET_NOT_IN_INDEPENDENT_REVIEW_SCOPE/)).toBeTruthy();
    expect(within(lineage).getAllByText("AGGREGATE_EXECUTION_SCOPE_NOT_COVERED").length).toBeGreaterThan(0);
    expect(within(lineage).getAllByText(/四路策略输出属于研究观察；formal_eligible=false 表示正式资格未授予，不代表行情采集失败。/).length).toBeGreaterThan(0);
    expect(within(lineage).getByText("自然时段验收：CANNOT_CONFIRM")).toBeTruthy();
  });
});

describe("exact navigation day and review focus", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
  function install(date = "20260915", explicit = false) {
    window.history.replaceState({}, "", explicit ? `/?date=${date}` : "/");
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse({ default_date: "20260914", navigation_date: "20260915",
        navigation_timezone: "Asia/Shanghai", dates: ["20260915", "20260914"], stage_dates: ["20260914"], future_target_dates: [] });
      if (url.startsWith("/api/v4/review?")) return jsonResponse({ ...closeReview, trade_date: date });
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse({ ...referenceStage, trade_date: date });
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [], market_snapshot_dates: [] });
      return jsonResponse({ ...blockedPool, trade_date: date });
    }));
  }
  it("uses server Shanghai navigation day without upgrading evidence default", async () => {
    install(); render(App);
    await waitFor(() => expect((screen.getByLabelText("交易日（日历选择）") as HTMLInputElement).value).toBe("2026-09-15"));
    expect(screen.getByRole("heading", {level: 1}).textContent).toBe("V4 阶段选股");
    expect(document.body.textContent).not.toContain("8872");
    expect(screen.queryByRole("link", { name: /8910/ })).toBeNull();
    expect(vi.mocked(fetch).mock.calls.every(([url]) => !String(url).includes(":8910"))).toBe(true);
  });

  it("keeps date input, URL and date-bound requests on one exact date", async () => {
    install();
    render(App);
    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-09-15"));

    await fireEvent.change(input, { target: { value: "2026-09-14" } });
    await waitFor(() => expect(new URLSearchParams(window.location.search).get("date")).toBe("20260914"));
    expect(new URLSearchParams(window.location.search).get("stage")).toBe("STAGE_0925");
    expectPoolRequest("20260914");

    cleanup();
    render(App);
    const reloaded = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(reloaded.value).toBe("2026-09-14"));
  });

  it("follows browser history date changes and issues only the new exact-date requests", async () => {
    install("20260915", true);
    render(App);
    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-09-15"));

    window.history.pushState({}, "", "/?date=20260914");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(input.value).toBe("2026-09-14"));
    await waitFor(() => expectPoolRequest("20260914"));

    window.history.pushState({}, "", "/?date=20260915");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(input.value).toBe("2026-09-15"));
    await waitFor(() => expectPoolRequest("20260915"));
  });

  it("restores the navigation date when browser history removes the date parameter", async () => {
    install("20260914", true);
    render(App);
    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-09-14"));

    window.history.pushState({}, "", "/");
    window.dispatchEvent(new PopStateEvent("popstate"));

    await waitFor(() => expect(input.value).toBe("2026-09-15"));
    expectPoolRequest("20260915");
  });

  it("refreshes the exact-date D-1 pool when research view follows browser history", async () => {
    install("20260914", true);
    render(App);
    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-09-14"));
    await fireEvent.click(screen.getByRole("button", { name: "研报决策台" }));
    await waitFor(() => expect(screen.getByRole("region", { name: "研报决策台" })).toBeTruthy());

    window.history.pushState({}, "", "/?date=20260915");
    window.dispatchEvent(new PopStateEvent("popstate"));

    await waitFor(() => expect(input.value).toBe("2026-09-15"));
    expectPoolRequest("20260915");
  });

  it("preserves explicit earlier date and highlights only the selected review focus", async () => {
    install("20260914", true); render(App);
    await waitFor(() => expect((screen.getByLabelText("交易日（日历选择）") as HTMLInputElement).value).toBe("2026-09-14"));
    const a = screen.getByRole("button", {name:"A股复盘"});
    const research = screen.getByRole("button", {name:"研究复盘"});
    await fireEvent.click(a);
    await waitFor(() => expect(document.querySelector("[data-review-focus='A']")).toBeTruthy());
    expect(a.classList.contains("active")).toBe(true); expect(research.classList.contains("active")).toBe(false);
    expect(screen.queryByRole("region", {name:"美股收盘板块涨跌幅"})).toBeNull();
    await fireEvent.click(research);
    await waitFor(() => expect(document.querySelector("[data-review-focus='research']")).toBeTruthy());
    expect(a.classList.contains("active")).toBe(false); expect(research.classList.contains("active")).toBe(true);
    expect(document.querySelector("[data-review-focus] [data-review-section]")?.getAttribute("data-review-section")).toBe("research");
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).startsWith("/api/v4/review?"))).toHaveLength(1);
  });
});

describe("weekend research natural-day navigation", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("keeps 0920 research exact while stage navigation returns to 0918", async () => {
    window.history.replaceState({}, "", "/?date=20260918");
    const dateList = {
      default_date: "20260918",
      navigation_date: "20260918",
      navigation_timezone: "Asia/Shanghai",
      dates: ["20260921", "20260918"],
      stage_dates: ["20260918"],
      research_dates: ["20260920", "20260918"],
      future_target_dates: ["20260921"],
    };
    const missingWeekendLane = {
      schema_version: "v3_5.research_lane.v1",
      status: "NOT_MATERIALIZED",
      endpoint_mode: "EXACT",
      research_date: "20260920",
      reason: "RESEARCH_LANE_SNAPSHOT_NOT_FOUND",
      write_policy: "read_only",
      recommendation_status: "RESEARCH_ONLY",
      production_allowed: false,
      buy_gate_updated: false,
      orders_sent: false,
    };
    const fetchMock = vi.fn(async (url: string, _options?: RequestInit) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse(dateList);
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: dateList.research_dates });
      if (url === "/api/v4/research/lane?research_date=20260920") return jsonResponse(missingWeekendLane);
      if (url.startsWith("/api/v4/workbench/stage")) {
        return jsonResponse({ ...referenceStage, trade_date: "20260918" });
      }
      return jsonResponse({ ...blockedPool, trade_date: "20260918" });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(App);
    await screen.findByText("美图公司");
    const input = screen.getByLabelText("交易日（日历选择）") as HTMLInputElement;

    await fireEvent.click(screen.getByRole("button", { name: "研报决策台" }));
    await screen.findByRole("region", { name: "研报决策台" });
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260918");
    expect(new URLSearchParams(window.location.search).get("view")).toBe("research");
    expect(new URLSearchParams(window.location.search).get("stage")).toBe(null);

    await fireEvent.change(input, { target: { value: "2026-09-20" } });

    await waitFor(() => expect(input.value).toBe("2026-09-20"));
    expect(screen.getByText("研究自然日")).toBeTruthy();
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260920");
    expect(new URLSearchParams(window.location.search).get("view")).toBe("research");
    expect(new URLSearchParams(window.location.search).get("stage")).toBe(null);
    expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/lane?research_date=20260920", expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(fetchMock.mock.calls.some(([url]) => String(url) === poolRequestUrl("20260920"))).toBe(false);

    cleanup();
    render(App);
    const reloadedInput = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await screen.findByRole("region", { name: "研报决策台" });
    await waitFor(() => expect(reloadedInput.value).toBe("2026-09-20"));
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260920");
    expect(new URLSearchParams(window.location.search).get("view")).toBe("research");
    expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/lane?research_date=20260920", expect.objectContaining({ signal: expect.any(AbortSignal) }));

    await fireEvent.click(screen.getByRole("button", { name: "阶段选股" }));
    await waitFor(() => expect(reloadedInput.value).toBe("2026-09-18"));
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260918");
    expect(new URLSearchParams(window.location.search).get("view")).toBe(null);
    expect(new URLSearchParams(window.location.search).get("stage")).toBe("STAGE_0925");
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/api/v4/workbench/stage?date=20260920"))).toBe(false);
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/api/v4/workbench/stage?date=20260918"))).toBe(true);
  });

  it("synchronizes research and stage modes in both browser history directions", async () => {
    const dateList = {
      default_date: "20260918",
      navigation_date: "20260918",
      navigation_timezone: "Asia/Shanghai",
      dates: ["20260921", "20260918"],
      stage_dates: ["20260918"],
      research_dates: ["20260920", "20260918"],
      future_target_dates: ["20260921"],
    };
    const missingWeekendLane = {
      schema_version: "v3_5.research_lane.v1",
      status: "NOT_MATERIALIZED",
      endpoint_mode: "EXACT",
      research_date: "20260920",
      reason: "RESEARCH_LANE_SNAPSHOT_NOT_FOUND",
      write_policy: "read_only",
      recommendation_status: "RESEARCH_ONLY",
      production_allowed: false,
      buy_gate_updated: false,
      orders_sent: false,
    };
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse(dateList);
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: dateList.research_dates });
      if (url === "/api/v4/research/lane?research_date=20260920") return jsonResponse(missingWeekendLane);
      if (url.startsWith("/api/v4/workbench/stage")) return jsonResponse({ ...referenceStage, trade_date: "20260918" });
      return jsonResponse({ ...blockedPool, trade_date: "20260918" });
    });
    vi.stubGlobal("fetch", fetchMock);

    window.history.replaceState({}, "", "/?date=20260918&stage=STAGE_0925");
    render(App);
    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-09-18"));
    expect(screen.queryByRole("region", { name: "研报决策台" })).toBeNull();

    window.history.pushState({}, "", "/?date=20260920&view=research");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await screen.findByRole("region", { name: "研报决策台" });
    await waitFor(() => expect(input.value).toBe("2026-09-20"));
    expect(new URLSearchParams(window.location.search).get("view")).toBe("research");
    expect(new URLSearchParams(window.location.search).get("stage")).toBe(null);

    window.history.pushState({}, "", "/?date=20260918&stage=STAGE_0925");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.queryByRole("region", { name: "研报决策台" })).toBeNull());
    await waitFor(() => expect(input.value).toBe("2026-09-18"));
    expect((screen.getByLabelText("阶段") as HTMLSelectElement).value).toBe("STAGE_0925");

    window.history.pushState({}, "", "/?date=20260920&view=research");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await screen.findByRole("region", { name: "研报决策台" });
    await waitFor(() => expect(input.value).toBe("2026-09-20"));

    cleanup();
    window.history.replaceState({}, "", "/?date=20260920&view=research");
    render(App);
    const reloadedInput = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await screen.findByRole("region", { name: "研报决策台" });
    await waitFor(() => expect(reloadedInput.value).toBe("2026-09-20"));
    expect(new URLSearchParams(window.location.search).get("view")).toBe("research");
  });
});

describe("empty research catalogs preserve an explicit URL date", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("keeps the requested date and reaches the archive toolbar when both catalogs are empty", async () => {
    window.history.replaceState({}, "", "/?date=20260917&view=research");
    const lane = {
      schema_version: "v3_5.research_lane.v1",
      status: "NOT_MATERIALIZED",
      endpoint_mode: "EXACT",
      research_date: "20260917",
      reason: "RESEARCH_LANE_SNAPSHOT_NOT_FOUND",
      write_policy: "read_only",
      recommendation_status: "RESEARCH_ONLY",
      production_allowed: false,
      buy_gate_updated: false,
      orders_sent: false,
    };
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") {
        return jsonResponse({ default_date: "", navigation_date: "", stage_dates: [], research_dates: [], future_target_dates: [] });
      }
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [] });
      if (url === "/api/v4/research/lane?research_date=20260917") return jsonResponse(lane);
      if (url.startsWith("/api/v4/research/wechat/materials?")) {
        return {
          ok: true,
          headers: new Headers({ "content-type": "application/json" }),
          json: async () => ({
            schema_version: "v4.wechat_materials.stage_a.v1",
            status: "NOT_INDEXED",
            query: { date: "20260917", date_basis: "article", q: "", limit: 20 },
            timezone: "Asia/Shanghai",
            items: [], total: 0, returned: 0, next_cursor: null, index_revision: null,
            RESEARCH_ONLY: true, WATCH_ONLY: true, NO_BUY_GATE: true,
            production_allowed: false, buy_gate_updated: false, orders_sent: false,
          }),
        };
      }
      return jsonResponse(blockedPool);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(App);
    const input = await screen.findByLabelText("交易日（日历选择）");
    await waitFor(() => expect((input as HTMLInputElement).value).toBe("2026-09-17"));
    expect(await screen.findByRole("region", { name: "研报决策台" })).toBeTruthy();
    expect(await screen.findByText("20260917 研报归档未发布")).toBeTruthy();
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260917");

    await fireEvent.click(screen.getByRole("button", { name: "公众号" }));
    expect(await screen.findByTestId("wechat-not-indexed")).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/api/v4/research/wechat/materials?") && String(url).includes("date=20260917"))).toBe(true);
  }, 15_000);
});

describe("future target date navigation", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  const dateList = {
    default_date: "20260928",
    navigation_date: "20260928",
    navigation_timezone: "Asia/Shanghai",
    dates: ["20260928"],
    stage_dates: ["20260928"],
    future_target_dates: ["20260929"],
  };

  function installFutureDateApi() {
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse(dateList);
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [] });
      if (url.startsWith("/api/v4/workbench/stage?")) {
        const requestUrl = new URL(url, "http://localhost");
        const requestedDate = requestUrl.searchParams.get("date") || "";
        const requestedStage = requestUrl.searchParams.get("stage") || "STAGE_0925";
        return jsonResponse({
          ...structuredClone(referenceStage),
          trade_date: requestedDate,
          stage: {
            ...referenceStage.stage,
            stage_id: requestedStage,
            status: requestedDate === "20260929" ? "NOT_DUE" : "READY",
            display_status: requestedDate === "20260929" ? "未到执行时点" : "阶段材料已读取",
          },
        });
      }
      if (url.startsWith("/api/v4/preselection-pools?")) {
        const requestUrl = new URL(url, "http://localhost");
        const requestedDate = requestUrl.searchParams.get("date") || "";
        const futureRow = {
          market: "A",
          code: "A.600001",
          stock_name: requestedDate === "20260929" ? "次日预选候选" : "当日预选候选",
          signal_date: "20260928",
        };
        return jsonResponse({
          data_status: "READY",
          trade_date: requestedDate,
          rows: [futureRow],
          a_all_pool_rows: [futureRow],
          a_all_pool_complete: true,
          market_totals: { A: 1, HK: 0 },
          pools: [],
        });
      }
      if (url.startsWith("/api/v4/review?")) {
        const requestUrl = new URL(url, "http://localhost");
        return jsonResponse({ ...closeReview, trade_date: requestUrl.searchParams.get("date") });
      }
      return jsonResponse(blockedPool);
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("selects the exact future date, loads only that date, and preserves it across review tabs", async () => {
    const fetchMock = installFutureDateApi();
    window.history.replaceState({}, "", "/?date=20260928&stage=STAGE_0925");
    render(App);

    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-09-28"));
    expect(input.min).toBe("2026-09-28");
    expect(input.max).toBe("2026-09-29");

    const beforeSelection = fetchMock.mock.calls.length;
    await fireEvent.change(input, { target: { value: "2026-09-29" } });
    await waitFor(() => expect(input.value).toBe("2026-09-29"));
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260929");
    expect(await screen.findByText("次日预选候选")).toBeTruthy();
    expect(screen.getByTestId("selected-date-context").textContent)
      .toContain("当前查看目标日：2026-09-29 · 次日预选池准备（未开盘）");
    await waitFor(() => expect(screen.getAllByText(/NOT_DUE/).length).toBeGreaterThan(0));
    expectPoolRequest("20260929");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v4/workbench/stage?date=20260929&stage=STAGE_0925&limit=50",
      expect.objectContaining({ cache: "no-store" }),
    );
    const selectedDateRequests = fetchMock.mock.calls.slice(beforeSelection)
      .map(([url]) => String(url))
      .filter((url) => url.startsWith("/api/v4/preselection-pools?") || url.startsWith("/api/v4/workbench/stage?"));
    expect(selectedDateRequests.length).toBeGreaterThan(1);
    expect(selectedDateRequests.every((url) => url.includes("date=20260929"))).toBe(true);

    await fireEvent.click(screen.getByRole("button", { name: "A股复盘" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/v4/review?date=20260929"));
    expect(input.value).toBe("2026-09-29");

    await fireEvent.click(screen.getByRole("button", { name: "阶段选股" }));
    await waitFor(() => expect(input.value).toBe("2026-09-29"));
    await waitFor(() => expect(screen.getAllByText(/NOT_DUE/).length).toBeGreaterThan(0));
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260929");
  });

  it("opens the API-listed next target through the same exact-date path", async () => {
    const fetchMock = installFutureDateApi();
    window.history.replaceState({}, "", "/?date=20260928&stage=STAGE_0925");
    render(App);

    const input = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("2026-09-28"));
    await fireEvent.click(screen.getByRole("button", { name: "查看次日预选池：2026-09-29" }));

    await waitFor(() => expect(input.value).toBe("2026-09-29"));
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20260929");
    expect(new URLSearchParams(window.location.search).get("stage")).toBe("STAGE_0925");
    expect(screen.getByTestId("selected-date-context").textContent)
      .toContain("当前查看目标日：2026-09-29");
    expect(await screen.findByText("次日预选候选")).toBeTruthy();
    await waitFor(() => expect(screen.getAllByText(/NOT_DUE/).length).toBeGreaterThan(0));
    expectPoolRequest("20260929");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v4/workbench/stage?date=20260929&stage=STAGE_0925&limit=50",
      expect.objectContaining({ cache: "no-store" }),
    );
  });
});

describe("exact-date stage receipt and fast navigation", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  const dateList = {
    default_date: "20261013",
    navigation_date: "20261013",
    dates: ["20261012", "20261013"],
    stage_dates: ["20261012", "20261013"],
    future_target_dates: [],
  };
  const stageResponse = (date: string, stageId: string, displayStatus = `已读取 ${date} ${stageId}`) => ({
    ...structuredClone(referenceStage),
    trade_date: date,
    status: "PARTIAL_WITH_ROWS",
    stage: { ...referenceStage.stage, stage_id: stageId, status: "PARTIAL_WITH_ROWS", display_status: displayStatus },
    unified_rows: [],
  });

  it("renders the exact missing receipt reason and leaves unexecuted counts unassessed", async () => {
    window.history.replaceState({}, "", "/?date=20261013&stage=STAGE_1445_1500");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse(dateList);
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [] });
      if (url.startsWith("/api/v4/workbench/stage?")) {
        const request = new URL(url, window.location.origin);
        const date = request.searchParams.get("date") || "";
        const stageId = request.searchParams.get("stage") || "";
        return jsonResponse(date === "20261013" && stageId === "STAGE_1445_1500"
          ? exactMissingStageReceipt(date, stageId)
          : stageResponse(date, stageId));
      }
      if (url.startsWith("/api/v4/preselection-pools?")) {
        const date = new URL(url, window.location.origin).searchParams.get("date") || "";
        return jsonResponse({ ...blockedPool, trade_date: date });
      }
      return jsonResponse(blockedPool);
    });
    vi.stubGlobal("fetch", fetchMock);

    const { container } = render(App);

    const blocker = await screen.findByRole("alert");
    expect(blocker.textContent).toContain("20261013 / STAGE_1445_1500");
    expect(blocker.textContent).toContain("EXECUTION_RECEIPT_MISSING");
    expect(blocker.textContent).toContain("EXACT_DATE_STAGE_RECEIPT_MISSING");
    expect(blocker.textContent).toContain("不按 0 条显示");
    expect(screen.queryByText("阶段工作台读取失败。")).toBeNull();

    const aRegion = screen.getByRole("region", { name: "A股候选" });
    expect(aRegion.textContent).toContain("待确认");
    expect(aRegion.textContent).not.toContain("0 条");
    expect(container.textContent).not.toContain("A 0 / HK");
    expect(new URLSearchParams(window.location.search).get("date")).toBe("20261013");
    expect(new URLSearchParams(window.location.search).get("stage")).toBe("STAGE_1445_1500");
  });

  it("shows the live 09:25 artifact gap with its date and stage without counting A zero", async () => {
    window.history.replaceState({}, "", "/?date=20261013&stage=STAGE_0925");
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse(dateList);
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [] });
      if (url.startsWith("/api/v4/workbench/stage?")) {
        const request = new URL(url, window.location.origin);
        const date = request.searchParams.get("date") || "";
        const stageId = request.searchParams.get("stage") || "";
        return jsonResponse(date === "20261013" && stageId === "STAGE_0925"
          ? missingArtifact0925Stage(date)
          : stageResponse(date, stageId));
      }
      if (url.startsWith("/api/v4/preselection-pools?")) {
        const date = new URL(url, window.location.origin).searchParams.get("date") || "";
        return jsonResponse({ ...blockedPool, trade_date: date });
      }
      return jsonResponse(blockedPool);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(App);

    const blocker = await screen.findByRole("alert");
    expect(blocker.textContent).toContain("20261013 / STAGE_0925");
    expect(blocker.textContent).toContain("EXECUTION_RECEIPT_MISSING");
    expect(blocker.textContent).toContain("SELECTION_ARTIFACT_UNAVAILABLE_OR_INVALID");
    const aRegion = screen.getByRole("region", { name: "A股候选" });
    expect(aRegion.textContent).toContain("待确认");
    expect(aRegion.textContent).toContain("阶段执行回执缺失");
    expect(aRegion.textContent).not.toContain("0 条");
    const timeline = screen.getByRole("region", { name: "阶段上下文" });
    const auction = within(timeline).getAllByRole("button")[0];
    expect(auction.textContent).toContain("港股通09:20 / A股09:25竞价选股");
    expect(auction.textContent).not.toMatch(/A 0|HK 0/);
    expect(screen.queryByText("阶段工作台读取失败。")).toBeNull();
  });

  it("preserves a stage choice made before the mount date catalog finishes", async () => {
    window.history.replaceState({}, "", "/?date=20261013&stage=STAGE_1445_1500");
    const dateCatalog = deferred<ReturnType<typeof jsonResponse>>();
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return dateCatalog.promise;
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [] });
      if (url.startsWith("/api/v4/workbench/stage?")) {
        const request = new URL(url, window.location.origin);
        return jsonResponse(stageResponse(
          request.searchParams.get("date") || "",
          request.searchParams.get("stage") || "",
        ));
      }
      if (url.startsWith("/api/v4/preselection-pools?")) {
        const date = new URL(url, window.location.origin).searchParams.get("date") || "";
        return jsonResponse({ ...blockedPool, trade_date: date });
      }
      return jsonResponse(blockedPool);
    });
    vi.stubGlobal("fetch", fetchMock);

    const mounted = render(App);
    const stageSelect = screen.getByRole("combobox", { name: "阶段" }) as HTMLSelectElement;
    await fireEvent.update(stageSelect, "STAGE_1545_1555");
    expect(stageSelect.value).toBe("STAGE_1545_1555");

    dateCatalog.resolve(jsonResponse(dateList));
    const dateInput = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(dateInput.value).toBe("2026-10-13"));
    expect(stageSelect.value).toBe("STAGE_1545_1555");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v4/workbench/stage?date=20261013&stage=STAGE_1545_1555&limit=50",
      expect.objectContaining({ cache: "no-store" }),
    );
    await waitFor(() => expect(new URLSearchParams(window.location.search).get("date")).toBe("20261013"));
    await waitFor(() => expect(new URLSearchParams(window.location.search).get("stage")).toBe("STAGE_1545_1555"));

    mounted.unmount();
    fetchMock.mockClear();
    render(App);
    const refreshedStageSelect = await screen.findByRole("combobox", { name: "阶段" }) as HTMLSelectElement;
    await waitFor(() => expect(refreshedStageSelect.value).toBe("STAGE_1545_1555"));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v4/workbench/stage?date=20261013&stage=STAGE_1545_1555&limit=50",
      expect.objectContaining({ cache: "no-store" }),
    );
  });

  it("keeps the latest date and stage when an older stage request resolves last", async () => {
    window.history.replaceState({}, "", "/?date=20261013&stage=STAGE_1445_1500");
    const staleStage = deferred<ReturnType<typeof jsonResponse>>();
    let deferInitialStage = true;
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v1/runs/date-list") return jsonResponse(dateList);
      if (url === "/api/v4/research/dates") return jsonResponse({ research_dates: [] });
      if (url.startsWith("/api/v4/workbench/stage?")) {
        const request = new URL(url, window.location.origin);
        const date = request.searchParams.get("date") || "";
        const stageId = request.searchParams.get("stage") || "";
        if (deferInitialStage && date === "20261013" && stageId === "STAGE_1445_1500") {
          deferInitialStage = false;
          return staleStage.promise;
        }
        return jsonResponse(stageResponse(date, stageId));
      }
      if (url.startsWith("/api/v4/preselection-pools?")) {
        const date = new URL(url, window.location.origin).searchParams.get("date") || "";
        return jsonResponse({ ...blockedPool, trade_date: date });
      }
      return jsonResponse(blockedPool);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(App);
    const dateInput = await screen.findByLabelText("交易日（日历选择）") as HTMLInputElement;
    await waitFor(() => expect(dateInput.value).toBe("2026-10-13"));
    await fireEvent.change(dateInput, { target: { value: "2026-10-12" } });
    const timeline = screen.getByRole("region", { name: "阶段上下文" });
    const timelineButtons = within(timeline).getAllByRole("button");
    await fireEvent.click(timelineButtons[7]);

    await waitFor(() => expect(new URLSearchParams(window.location.search).get("date")).toBe("20261012"));
    await waitFor(() => expect(new URLSearchParams(window.location.search).get("stage")).toBe("STAGE_1545_1555"));
    await waitFor(() => expect(document.querySelector(".stage-display-status")?.textContent)
      .toBe("已读取 20261012 STAGE_1545_1555"));

    staleStage.resolve(jsonResponse(stageResponse("20261013", "STAGE_1445_1500", "迟到的旧阶段")));
    await waitFor(() => expect(document.querySelector(".stage-display-status")?.textContent)
      .toBe("已读取 20261012 STAGE_1545_1555"));
    expect(screen.queryByText("迟到的旧阶段")).toBeNull();
    expect(dateInput.value).toBe("2026-10-12");
    expect(timelineButtons[7].classList.contains("current")).toBe(true);
  });
});
