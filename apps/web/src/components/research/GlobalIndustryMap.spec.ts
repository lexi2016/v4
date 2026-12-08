import { cleanup, render, screen } from "@testing-library/vue";
import { afterEach, describe, expect, it, vi } from "vitest";

import GlobalIndustryMap from "./GlobalIndustryMap.vue";
import {
  FUTU_US_NATIVE_BOARD_REGISTRY,
  FUTU_US_NATIVE_BOARD_REGISTRY_SHA256,
  FUTU_US_NATIVE_BOARD_REGISTRY_VERSION,
  GLOBAL_INDUSTRY_MAPPINGS,
  GLOBAL_INDUSTRY_MAPPING_VERSION,
  GLOBAL_INDUSTRY_OFFICIAL_BOARD_MAP,
} from "../../contracts/globalIndustries";

const response = (payload: unknown) => ({ ok: true, json: async () => payload });

type FreshnessFixture = {
  state: "RECENT_BOUND_CAPTURE" | "STALE_CLOCK_WINDOW" | "STALE_EXCHANGE_SESSION" | "CANNOT_CONFIRM";
  observed_at: string;
  captured_at: string;
  exchange_calendar_status: string;
  latest_exchange_session_verified: boolean;
  new_capture_performed: false;
  cannot_confirm: string[];
};

type SnapshotOptions = {
  sourceDate?: string;
  status?: "READY" | "PARTIAL" | "CANNOT_CONFIRM";
  providerSessionDates?: string[];
  displayStatus?: "READY" | "PARTIAL" | "STALE" | "CANNOT_CONFIRM";
  freshness?: FreshnessFixture;
};

function recentFreshness(sourceDate: string, observedAt: string): FreshnessFixture {
  const capturedAt = `${sourceDate.slice(0, 4)}-${sourceDate.slice(4, 6)}-${sourceDate.slice(6)}T20:18:00Z`;
  return {
    state: "RECENT_BOUND_CAPTURE",
    observed_at: observedAt,
    captured_at: capturedAt,
    exchange_calendar_status: "CANNOT_CONFIRM",
    latest_exchange_session_verified: false,
    new_capture_performed: false,
    cannot_confirm: [],
  };
}

function snapshot(date: string, options: SnapshotOptions = {}) {
  const sourceDate = options.sourceDate ?? date;
  const status = options.status ?? "READY";
  const providerSessionDates = options.providerSessionDates ?? [sourceDate];
  const capturedDate = sourceDate || date;
  const updateTime = `${sourceDate.slice(0, 4)}-${sourceDate.slice(4, 6)}-${sourceDate.slice(6)} 16:00:00`;
  return {
    schema_version: "v3_5.global_industries.v2",
    status,
    ...(options.displayStatus ? { display_status: options.displayStatus } : {}),
    ...(options.freshness ? { freshness: options.freshness } : {}),
    target_date: date,
    research_date: date,
    source_date: sourceDate,
    capture_session_date: sourceDate,
    provider: "Futu OpenD",
    legacy_proxy_provider: "Tencent qt.gtimg.cn",
    legacy_proxy_status: "READY",
    provider_session_dates: providerSessionDates,
    provider_session_times: [updateTime],
    capture_phase: "POST_CLOSE",
    captured_at: `${capturedDate.slice(0, 4)}-${capturedDate.slice(4, 6)}-${capturedDate.slice(6)}T20:18:00Z`,
    generated_at: `${date.slice(0, 4)}-${date.slice(4, 6)}-${date.slice(6)}T20:18:01Z`,
    mapping_version: GLOBAL_INDUSTRY_MAPPING_VERSION,
    requested_symbol_count: 24,
    available_symbol_count: status === "CANNOT_CONFIRM" ? 0 : 12,
    requested_board_count: 24,
    available_board_count: status === "CANNOT_CONFIRM" ? 0 : 12,
    proxy_requested_symbol_count: 33,
    proxy_available_symbol_count: 33,
    proxy_provider_session_dates: [sourceDate],
    proxy_provider_session_times: ["16:00:01"],
    source_response_sha256: "d".repeat(64),
    proxy_source_response_sha256: "e".repeat(64),
    quotes: [],
    proxy_quotes: [],
    futu_board_snapshot: {
      schema_version: "v3_5.futu_us_industry_snapshot.v1",
      status,
      provider: "Futu OpenD",
      market: "US",
      timezone: "America/New_York",
      capture_session_date: sourceDate,
      source_response_sha256: "d".repeat(64),
      cannot_confirm: status === "CANNOT_CONFIRM" ? ["FUTU_BOARD_CAPTURE_FAILED"] : ["FUTU_BOARD_MATCH_UNCONFIRMED"],
    },
    relation_evidence: {
      status: "READY",
      evidence_path: "v4/manager_research/us_mapping_relation_evidence_20261011.json",
      evidence_sha256: "a".repeat(64),
      review_path: "v4/manager_research/us_mapping_relation_evidence_review_20261011.json",
      review_sha256: "b".repeat(64),
      reviewed_at: "2026-10-11T10:33:23+08:00",
      reviewer_identity: "fixture",
      limitations: ["Target-date eligibility CANNOT_CONFIRM"],
      cannot_confirm: [],
      target_date_eligibility: "CANNOT_CONFIRM",
    },
    hk_relation_status: "READY",
    a_share_relation_status: "NO_REVIEWED_A_SHARE_RELATION_EVIDENCE",
    a_share_relations: [],
    target_date_eligibility: "CANNOT_CONFIRM",
    rows: GLOBAL_INDUSTRY_MAPPINGS.map((mapping, index) => {
      const futu = GLOBAL_INDUSTRY_OFFICIAL_BOARD_MAP[index];
      const matched = futu.board_name !== null && status !== "CANNOT_CONFIRM";
      const change = mapping.label === "云计算" ? 0.70035 : index % 2 ? -0.25 : 0.25;
      const rowStatus = matched ? "READY" : "CANNOT_CONFIRM";
      const boardName = matched ? futu.board_name : null;
      const relation = mapping.label === "云计算" && matched ? [{
        us_symbol: "NVDA",
        hk_symbol: "HK.00992",
        relationship_type: "NAMED_TECHNOLOGY_INTEGRATION_CUSTOMER",
        direction: "HK_CUSTOMER_OR_INTEGRATOR_OF_US_TECHNOLOGY_PROVIDER",
        sources: [{ url: "https://example.test/source", title: "Evidence", published_at: "2025-10-21" }],
        limitations: ["Target-date eligibility CANNOT_CONFIRM"],
      }] : [];
      return {
        ...mapping,
        proxy_symbols: [...mapping.proxy_symbols],
        available_symbols: [],
        missing_symbols: [],
        requested_symbol_count: 0,
        available_symbol_count: 0,
        coverage: { available: 0, requested: 0 },
        coverage_pct: null,
        metric_kind: "OFFICIAL_BOARD",
        change_pct: matched ? change : null,
        pct_change: matched ? change : null,
        direction: !matched ? "CANNOT_CONFIRM" : change > 0 ? "UP" : "DOWN",
        status: rowStatus,
        quote_session_dates: matched ? [sourceDate] : [],
        quote_session_times: matched ? [updateTime] : [],
        official_board: {
          metric_kind: "OFFICIAL_BOARD",
          market: "US",
          plate_type: futu.plate_type,
          expected_board_name: futu.board_name,
          board_name: boardName,
          board_code: matched ? `US.LIST${2000 + index}` : null,
          update_time: matched ? updateTime : null,
          session_date: matched ? sourceDate : null,
          timezone: "America/New_York",
          last: matched ? 100 + change : null,
          previous_close: matched ? 100 : null,
          change_pct: matched ? change : null,
          plate_valid: matched ? true : null,
          rise_count: matched ? 15 : null,
          fall_count: matched ? 5 : null,
          equal_count: matched ? 0 : null,
          member_count: matched ? 1 : null,
          relation_constituents: relation.length ? ["NVDA"] : [],
          membership_status: matched ? "READY" : "CANNOT_CONFIRM",
          relations: relation,
          relation_status: relation.length ? "READY" : matched ? "NO_REVIEWED_RELATION_INTERSECTION" : "CANNOT_CONFIRM",
          relation_cannot_confirm: [],
          target_date_eligibility: "CANNOT_CONFIRM",
          cannot_confirm: matched ? [] : ["FUTU_BOARD_MATCH_UNCONFIRMED"],
        },
        proxy_reference: {
          metric_kind: mapping.mapping_type.includes("basket") ? "STOCK_BASKET_REFERENCE" : "ETF_REFERENCE",
          provider: "Tencent qt.gtimg.cn",
          mapping_type: mapping.mapping_type,
          proxy_symbols: [...mapping.proxy_symbols],
          available_symbols: [...mapping.proxy_symbols],
          missing_symbols: [],
          requested_symbol_count: mapping.proxy_symbols.length,
          available_symbol_count: mapping.proxy_symbols.length,
          coverage: { available: mapping.proxy_symbols.length, requested: mapping.proxy_symbols.length },
          coverage_pct: 100,
          change_pct: mapping.label === "云计算" ? 2.216066 : 0.35,
          direction: "UP",
          status: "READY",
          quote_session_dates: [sourceDate],
          quote_session_times: ["16:00:01"],
          cannot_confirm: [],
        },
        cannot_confirm: matched ? [] : ["FUTU_BOARD_MATCH_UNCONFIRMED"],
      };
    }),
    cannot_confirm: [],
    artifact: null,
    manifest: null,
    receipt: null,
    write_policy: "read_only",
    recommendation_status: "RESEARCH_ONLY",
    RESEARCH_ONLY: true,
    production_allowed: false,
    buy_gate_updated: false,
    orders_sent: false,
  };
}

describe("GlobalIndustryMap", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it.each([false, true])("renders the original 05:15 sector archive with 06:30 availability %s", async (withBenchmarks) => {
    const target = "20261208";
    const source = "20261207";
    const pin = "c".repeat(64);
    const safety = { RESEARCH_ONLY: true, production_allowed: false, buy_gate_updated: false, orders_sent: false };
    const rows = FUTU_US_NATIVE_BOARD_REGISTRY.map((board) => ({
      ...board, metric_kind: "OFFICIAL_BOARD", expected_board_name: board.board_name, market: "US",
      timezone: "America/New_York", session_date: source, update_time: "2026-12-07 16:00:00",
      last: 99.5, previous_close: 100, change_pct: -0.5, plate_valid: true, rise_count: 1, fall_count: 3,
      equal_count: 0, status: "READY", cannot_confirm: [], membership_status: "READY", member_count: 4,
      membership_sha256: "b".repeat(64), membership_cannot_confirm: [],
    }));
    const fetchMock = vi.fn(async (url: string) => {
      const request = new URL(url, "http://test.invalid");
      if (request.pathname.endsWith("/dates")) return response({ publication_id: pin, market_snapshot_dates: [target] });
      if (request.pathname.endsWith("/us-market")) return response({
        publication_id: pin, schema_version: "v4.native_us_close_evidence.v1", status: withBenchmarks ? "PARTIAL" : "CANNOT_CONFIRM",
        research_date: target, target_date: target, source_date: withBenchmarks ? source : null,
        checkpoint_publication_id: withBenchmarks ? "f".repeat(64) : undefined,
        rows: [], quotes: withBenchmarks ? [".DJI", ".SPX", ".IXIC"].map((symbol) => ({
          symbol, session_date: source, provider: "Futunn", exchange: "US", last: 101, previous_close: 100, change_pct: 1,
        })) : [],
        legacy_sector_snapshot: {
          ...safety, schema_version: "v4.legacy_us_0515_sector_snapshot.v1", research_date: target,
          source_date: source, captured_at: "2026-12-07T21:15:05Z", capture_phase: "POST_CLOSE",
          capture_origin: "ORIGINAL_TIME_CAPTURE",
          source_binding: { artifact: { sha256: "d".repeat(64) }, receipt: { sha256: "e".repeat(64) } },
          native_board_snapshot: {
            ...safety, schema_version: "v3_5.futu_us_native_board_snapshot.v2", registry_version: FUTU_US_NATIVE_BOARD_REGISTRY_VERSION,
            registry_sha256: FUTU_US_NATIVE_BOARD_REGISTRY_SHA256, source_response_sha256: "a".repeat(64), rows,
            available_board_count: 24, requested_board_count: 24, status: "READY", capture_session_date: source,
            provider: "Futu OpenD", market: "US", timezone: "America/New_York",
          },
        },
      });
      throw new Error(`unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(GlobalIndustryMap, { props: { targetDate: target, publicationId: pin } });

    expect(await screen.findByText("05:15 行业板块原始快照")).toBeTruthy();
    if (withBenchmarks) {
      expect(screen.getByText("06:30 基准")).toBeTruthy();
      expect(screen.getByText(".SPX")).toBeTruthy();
    } else {
      expect(screen.getByText(/06:30 基准欠缺/)).toBeTruthy();
    }
    expect(screen.getByText("半导体")).toBeTruthy();
    expect(screen.getByText("24/24")).toBeTruthy();
    expect(fetchMock.mock.calls.every(([url]) => new URL(url, "http://test.invalid").searchParams.get("owner_live") === "true")).toBe(true);
  });

  it("accepts a PARTIAL close from the immediate previous calendar date", async () => {
    const targetDate = "20260909";
    const sourceDate = "20260908";
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v4/research/dates") {
        return response({ market_snapshot_dates: [targetDate] });
      }
      if (url === `/api/v4/research/us-market?research_date=${targetDate}`) {
        return response(snapshot(targetDate, { sourceDate, status: "PARTIAL" }));
      }
      throw new Error(`unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(GlobalIndustryMap, { props: { targetDate } });

    expect(await screen.findByLabelText("来源日期和板块覆盖")).toBeTruthy();
    expect(screen.getByText("目标阶段日").nextElementSibling?.textContent).toBe("2026-09-09");
    expect(screen.getByText("读取快照日").nextElementSibling?.textContent).toBe("2026-09-09");
    expect(screen.getByText("板块来源日").nextElementSibling?.textContent).toBe("2026-09-08");
    expect(screen.getByText("旧主题官方板块质量").parentElement?.textContent).toContain("PARTIAL");
    expect(document.querySelectorAll("[data-theme-row]")).toHaveLength(24);
    const numericGroups = [...document.querySelectorAll('[data-theme-group="up"],[data-theme-group="down"]')];
    const changeValues = numericGroups.flatMap(group => [...group.querySelectorAll("[data-theme-row] b")])
      .map(element => element.textContent || "");
    expect(changeValues).toHaveLength(12);
    expect(changeValues.every(value => /[+-]\d+\.\d{3}%$/.test(value))).toBe(true);
    expect(screen.getByLabelText("待匹配主题")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/v4/research/us-market?research_date=${targetDate}`,
      expect.objectContaining({ cache: "no-store" }),
    );
  });

  it("keeps unconfirmed directional breadth distinct from a measured zero", async () => {
    const date = "20260909";
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v4/research/dates") return response({ market_snapshot_dates: [date] });
      if (url === `/api/v4/research/us-market?research_date=${date}`) {
        return response(snapshot(date, { status: "CANNOT_CONFIRM", providerSessionDates: [] }));
      }
      throw new Error(`unexpected URL: ${url}`);
    }));

    render(GlobalIndustryMap, { props: { targetDate: date } });

    const overview = await screen.findByLabelText("板块涨跌概览");
    expect(overview.querySelector(".us-industry-overview-up strong")?.textContent).toBe("待核");
    expect(overview.querySelector(".us-industry-overview-down strong")?.textContent).toBe("待核");
    expect(screen.queryByLabelText("涨幅前三")).toBeNull();
  });

  it("accepts a same-date close", async () => {
    const date = "20260808";
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v4/research/dates") return response({ market_snapshot_dates: [date] });
      if (url === `/api/v4/research/us-market?research_date=${date}`) return response(snapshot(date, { freshness: recentFreshness(date, "2026-08-08T20:30:00Z") }));
      throw new Error(`unexpected URL: ${url}`);
    }));

    render(GlobalIndustryMap, { props: { targetDate: date } });

    expect((await screen.findByText("旧主题官方板块质量")).parentElement?.textContent).toContain("READY");
    expect(screen.getByText("目标阶段日").nextElementSibling?.textContent).toBe("2026-08-08");
    expect(screen.getByText("读取快照日").nextElementSibling?.textContent).toBe("2026-08-08");
    expect(screen.getByText("板块来源日").nextElementSibling?.textContent).toBe("2026-08-08");
    expect(document.querySelectorAll("[data-theme-row]")).toHaveLength(24);
  });

  it("uses the newest materialized market snapshot when the stage target is historical", async () => {
    const stageTargetDate = "20260901";
    const latestSnapshotDate = "20260909";
    const sourceDate = "20260908";
    const fetchMock = vi.fn(async (url: string) => {
      if (url === "/api/v4/research/dates") {
        return response({
          market_snapshot_dates: ["20260905", latestSnapshotDate, "20260901"],
          research_dates: [stageTargetDate],
        });
      }
      if (url === `/api/v4/research/us-market?research_date=${latestSnapshotDate}`) {
        return response(snapshot(latestSnapshotDate, { sourceDate }));
      }
      throw new Error(`unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(GlobalIndustryMap, { props: { targetDate: stageTargetDate } });

    expect(await screen.findByLabelText("来源日期和板块覆盖")).toBeTruthy();
    expect(screen.getByText("目标阶段日").nextElementSibling?.textContent).toBe("2026-09-01");
    expect(screen.getByText("读取快照日").nextElementSibling?.textContent).toBe("2026-09-09");
    expect(screen.getByText("板块来源日").nextElementSibling?.textContent).toBe("2026-09-08");
    expect(screen.getByText("场次").nextElementSibling?.textContent).toContain("20260908");
    expect(document.querySelectorAll("[data-theme-row]")).toHaveLength(24);
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/v4/research/us-market?research_date=${latestSnapshotDate}`,
      expect.objectContaining({ cache: "no-store" }),
    );
    expect(fetchMock).not.toHaveBeenCalledWith(
      `/api/v4/research/us-market?research_date=${stageTargetDate}`,
      expect.anything(),
    );
  });

  it("retains a 24-row cannot-confirm surface when no exact snapshot date exists", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response({ research_dates: [] })));

    render(GlobalIndustryMap, { props: { targetDate: "20260809" } });

    expect(await screen.findByText("没有可用的最新美股市场快照日期。")).toBeTruthy();
    expect(screen.getAllByText("CANNOT_CONFIRM").length).toBeGreaterThan(0);
    expect(document.querySelectorAll("[data-theme-row]")).toHaveLength(24);
  });

  it.each(["label", "symbol", "version"])(
    "fails closed for tampered canonical %s data",
    async (field) => {
      const tampered = snapshot("20260808") as any;
      if (field === "label") tampered.rows[0].label = "篡改主题";
      if (field === "symbol") tampered.rows[0].proxy_symbols[0] = "FAKE";
      if (field === "version") tampered.mapping_version = "v3_5.tampered";
      vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        if (url === "/api/v4/research/dates") {
          return response({ market_snapshot_dates: ["20260808"] });
        }
        if (url === "/api/v4/research/us-market?research_date=20260808") return response(tampered);
        throw new Error(`unexpected URL: ${url}`);
      }));

      render(GlobalIndustryMap, { props: { targetDate: "20260808" } });

      expect(await screen.findByText(/已停止展示。/)).toBeTruthy();
      expect(screen.getAllByText("CANNOT_CONFIRM").length).toBeGreaterThan(0);
      expect(document.querySelectorAll("[data-theme-row]")).toHaveLength(24);
      expect(screen.queryByText(/代理 ETF \/ 股票篮子仅用于研究观察/)).toBeNull();
    },
  );

  it("fails closed for unsafe API flags without rendering the static safety note", async () => {
    const tampered = snapshot("20260808") as any;
    tampered.production_allowed = true;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v4/research/dates") {
        return response({ market_snapshot_dates: ["20260808"] });
      }
      if (url === "/api/v4/research/us-market?research_date=20260808") return response(tampered);
      throw new Error(`unexpected URL: ${url}`);
    }));

    render(GlobalIndustryMap, { props: { targetDate: "20260808" } });

    expect(await screen.findByText("美股行情研究安全边界未通过，已停止展示。"))
      .toBeTruthy();
    expect(screen.getAllByText("CANNOT_CONFIRM").length).toBeGreaterThan(0);
    expect(screen.queryByText(/代理 ETF \/ 股票篮子仅用于研究观察/)).toBeNull();
  });

  it.each([
    ["older", "20260907", ["20260907"]],
    ["future", "20260910", ["20260910"]],
    ["empty", "", []],
    ["mixed", "20260908", ["20260908", "20260909"]],
  ])("fails closed for %s source session identity", async (_case, sourceDate, providerSessionDates) => {
    const targetDate = "20260909";
    const tampered = snapshot(targetDate, {
      sourceDate,
      providerSessionDates,
    }) as any;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/v4/research/dates") return response({ market_snapshot_dates: [targetDate] });
      if (url === `/api/v4/research/us-market?research_date=${targetDate}`) return response(tampered);
      throw new Error(`unexpected URL: ${url}`);
    }));

    render(GlobalIndustryMap, { props: { targetDate } });

    expect(await screen.findByText("美股行情来源日期必须唯一且为目标日或前一自然日，已停止展示。"))
      .toBeTruthy();
    expect(screen.getAllByText("CANNOT_CONFIRM").length).toBeGreaterThan(0);
    expect(document.querySelectorAll("[data-theme-row]")).toHaveLength(24);
  });
});
