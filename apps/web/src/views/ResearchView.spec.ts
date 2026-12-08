import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/vue";
import { afterEach, describe, expect, it, vi } from "vitest";

import ResearchView from "./ResearchView.vue";
import ResearchStatusStrip from "../components/research/ResearchStatusStrip.vue";

const frozenPosition = {
  schema_version: "v4.research.zero_to_history_high_position.v1",
  status: "READY",
  ts_code: "000156.SZ",
  stock_name: "华数传媒",
  asof: "20261023",
  source_asof: "20261023",
  field: "zero_to_history_high_position_pct",
  zero_to_history_high_position_pct: 12.644526445264452,
  basis: "QFQ_ASOF",
  formula: "100 * close_D / max(high_t for t<=D)",
  metric_kind: "PRICE_INTERVAL_ZERO_TO_HISTORY_PCT; not empirical CDF",
  history_scope: "FULL_AVAILABLE_ACCEPTED_SAME_VINTAGE_PREFIX; NOT_CERTIFIED_LISTING_HISTORY",
  summary: "不是经验分位；未认证为上市全历史。",
  source: {
    artifact: "25_ZERO_FLOOR_HIGH_POSITION.csv",
    sha256: "d8d61cc9583eea726c4c2f3b4d0705b2caf4af62d74ffa59eebec243688944b7",
    binding_sha256: "a5e48f4d933b9ba43b1b33834be08c64c6e49bada24df1efea479b9e1ca273ed",
    generation: "f3c4ce582565e4fb431766fd51c02233654e7d384240b7279154ea32691d7104",
    asof: "20261023",
  },
  cannot_confirm: [],
  write_policy: "read_only",
  RESEARCH_ONLY: true,
  production_allowed: false,
  buy_gate_updated: false,
  orders_sent: false,
};

const lane = (researchDate = "20260804") => ({
  schema_version: "v3_5.research_lane.v1",
  status: "READY",
  endpoint_mode: "EXACT",
  research_date: researchDate,
  write_policy: "read_only",
  recommendation_status: "RESEARCH_ONLY",
  production_allowed: false,
  buy_gate_updated: false,
  orders_sent: false,
  research_quality_summary: { raw_item_count: 3, research_item_count: 2, stock_evidence_count: 1, stock_daily_count: 1, l2_medium_count: 1 },
  stock_research_daily: [
    { stock_code: "600970", stock_name: "中材国际", research_score: 100, evidence_count: 2, evidence_level: "L2_MEDIUM", themes: ["一带一路"] },
  ],
  stock_research_timeline: [
    { evidence_id: "e1", stock_code: "600970", stock_name: "中材国际", event_time: "2026-08-04T09:02:39", evidence_level: "L2_MEDIUM", evidence_sentence: "中材国际中标海外项目" },
  ],
  morning_news: { status: "GENERATED_SNAPSHOT", articles: [{ title: "早盘要闻", stock_name: "中材国际", stock_code: "600970", summary: "早盘摘要" }] },
  news_workbench: { schema_version: "x", status: "ok", action_rows: [{ stock_code: "600970", title: "工作台行动行" }] },
  zsxq_hourly: { schema_version: "x", status: "ok", topic_count: 20, items: [{ title: "星球话题" }] },
  ai_news: { item_count: 31, items: [{ title: "AI新闻条目", stock_code: "600970" }] },
  external_finance: { raw_item_count: 5, overview: [{ title: "财经头条" }] },
  key_investment_messages: [{ stock_code: "600970", evidence_text: "重点消息" }],
  cannot_confirm: ["LEGACY_NAIVE_TIMESTAMP_ASSUMED_ASIA_SHANGHAI"],
});

const response = (payload: unknown) => ({ ok: true, json: async () => payload });

describe("ResearchView (research lane)", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("shows short auxiliary KPI states and preserves their evidence diagnostics", () => {
    render(ResearchStatusStrip, {
      props: {
        payload: lane(),
        stockMainlineLength: 0,
        stockTimelineLength: 0,
        wechatArticleCount: 0,
        machineCardCount: "NOT_MATERIALIZED",
        machineCardReason: "EXACT_CARD_PRODUCT_MISSING",
        confirmedStockClueCount: "CANNOT_CONFIRM",
        stockClueReason: "STOCK_MASTER_UNBOUND",
        onWechat: () => {},
      },
    });
    expect(screen.getByText("当日未物化").getAttribute("title"))
      .toBe("NOT_MATERIALIZED · EXACT_CARD_PRODUCT_MISSING");
    expect(screen.getByText("待核").getAttribute("title"))
      .toBe("CANNOT_CONFIRM · STOCK_MASTER_UNBOUND");
    expect(screen.getByText("所选日早盘新闻文章 0 条")).toBeTruthy();
  });

  it("ends the exact-day loading state when the primary lane stalls", async () => {
    vi.useFakeTimers();
    let primarySignal: AbortSignal | null | undefined;
    const fetchMock = vi.fn((url: string, options?: RequestInit) => {
      if (url === "/api/v4/research/lane?research_date=20261204") {
        primarySignal = options?.signal;
        return new Promise<Response>(() => {});
      }
      return Promise.resolve(new Response("{}", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      render(ResearchView, { props: { archiveDate: "20261204" } });
      expect(screen.getByText("正在读取研报决策台。")).toBeTruthy();
      await vi.advanceTimersByTimeAsync(10_000);
      expect(primarySignal?.aborted).toBe(true);
      expect(screen.getByText("20261204 研报归档读取超时，暂不可用。")).toBeTruthy();
      expect(screen.queryByText("正在读取研报决策台。")).toBeNull();
      expect(fetchMock.mock.calls.some(([url]) => url === "/api/v4/research/lane")).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("loads only the selected exact research date", async () => {
    const fetchMock = vi.fn(async () => response(lane()));
    vi.stubGlobal("fetch", fetchMock);

    render(ResearchView, { props: { archiveDate: "20260804" } });

    expect((await screen.findAllByText("中材国际")).length).toBeGreaterThan(0);
    expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/lane?research_date=20260804", expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(screen.getByText(/股票研报/)).toBeTruthy();
    expect(screen.getByText("LEGACY_NAIVE_TIMESTAMP_ASSUMED_ASIA_SHANGHAI")).toBeTruthy();
  });

  it("renders exact-day isolated PDF accounting for the live owner view", async () => {
    const fetchMock = vi.fn(async (url: string) => url === "/api/v4/research/pdf-queue?date=20261207"
      ? response({ ...frozenPosition, trade_date: "2026-12-07", queue_accounting: {
          status: "READY", expected: 750, accounted: 750, successful: 1, failed: 0, pending: 749,
          unknown: 0, duplicate_document_identities: 0, repeated_source_attachments: 161,
        } })
      : response(lane("20261207")));
    vi.stubGlobal("fetch", fetchMock);
    render(ResearchView, { props: { archiveDate: "20261207", ownerLive: true } });
    const tray = within(screen.getByRole("region", { name: "PDF 解析队列" }));
    expect(await tray.findByText(/成功 1 · 失败 0 · 待处理 749/)).toBeTruthy();
    expect(tray.getByText(/已对账 750 \/ 750 · 队列内重复附件文件 ID 161/)).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/pdf-queue?date=20261207",
      expect.objectContaining({ signal: expect.any(AbortSignal) }));
  });

  it("renders the three-column desk and status strip", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response(lane())));
    render(ResearchView, { props: { archiveDate: "20260804" } });

    expect((await screen.findAllByText("股票层")).length).toBeGreaterThan(0);
    expect(screen.getByText("情报阅读")).toBeTruthy();
    expect(screen.getByText("来源状态")).toBeTruthy();
    expect((await screen.findAllByText("知识星球")).length).toBeGreaterThan(0);
  });

  it("distinguishes unknown topic counts from measured zero hourly slots", async () => {
    const payload = { ...lane(), zsxq_hourly: { status: "CANNOT_CONFIRM", topic_count: null },
      hourly_research: { slot_count: 0 } };
    vi.stubGlobal("fetch", vi.fn(async () => response(payload)));
    render(ResearchView, { props: { archiveDate: "20260804" } });

    const strip = within(await screen.findByRole("region", { name: "研报状态条" }));
    expect(strip.getByText("知识星球").nextElementSibling?.textContent).toBe("未评估");
    expect(strip.getByText("小时线").nextElementSibling?.textContent).toBe("0");
  });

  it("shows the separate lane and daily archive evidence states", async () => {
    const payload = { ...lane(), lane_status: "PARTIAL", daily_archive_status: "READY_WITH_DECLARED_GAPS" };
    vi.stubGlobal("fetch", vi.fn(async () => response(payload)));
    render(ResearchView, { props: { archiveDate: "20260804" } });

    expect(await screen.findByText("决策台通道 PARTIAL")).toBeTruthy();
    expect(screen.getByText("· 全天研究归档 READY_WITH_DECLARED_GAPS")).toBeTruthy();
  });

  it("uses latest only after an explicit click", async () => {
    const latest = { ...lane("20260804"), endpoint_mode: "LATEST" };
    const fetchMock = vi.fn(async (url: string) => response(url.includes("research_date") ? lane() : latest));
    vi.stubGlobal("fetch", fetchMock);
    render(ResearchView, { props: { archiveDate: "20260804" } });
    expect((await screen.findAllByText("中材国际")).length).toBeGreaterThan(0);

    expect(fetchMock.mock.calls.filter(([url]) => url.startsWith("/api/v4/research/lane"))).toHaveLength(1);
    await fireEvent.click(screen.getByRole("button", { name: "查看 latest" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/v4/research/lane", expect.objectContaining({ signal: expect.any(AbortSignal) })));
  });

  it("filters feed cards via the tabs", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response(lane())));
    render(ResearchView, { props: { archiveDate: "20260804" } });
    await screen.findAllByText("中材国际");

    await fireEvent.click(screen.getByRole("button", { name: "星球" }));
    expect((await screen.findAllByText("星球话题")).length).toBeGreaterThan(0);
  });

  it("sorts 全部 by fetched time and keeps missing-time evidence explicit", async () => {
    const timedLane = {
      ...lane(),
      morning_news: {
        status: "GENERATED_SNAPSHOT",
        articles: [
          {
            article_id: "old",
            title: "较早来源",
            fetched_at: "2026-08-04T09:00:00+08:00",
            published_at: "2026-08-04T08:45:00+08:00",
          },
          {
            article_id: "new",
            title: "较新来源",
            collected_at: "2026-08-04T11:00:00+08:00",
            published_at: "2026-08-04T10:55:00+08:00",
          },
          {
            article_id: "fallback",
            title: "首字段无效但可回退来源",
            fetched_at: "not-a-timestamp",
            collected_at: "2026-08-04T10:00:00+08:00",
          },
          {
            article_id: "space-offset",
            title: "空格偏移来源",
            fetched_at: "2026-08-04 09:30:00 +08:00",
          },
          {
            article_id: "naive",
            title: "无时区来源",
            fetched_at: "2026-08-04T09:00:00",
            published_at: "2026-08-04 06:56:40",
          },
          { article_id: "unknown", title: "时间缺失来源" },
          { article_id: "invalid", title: "无效时间来源", fetched_at: "not-a-timestamp" },
        ],
      },
      news_workbench: { schema_version: "x", status: "ok", action_rows: [] },
      zsxq_hourly: { schema_version: "x", status: "ok", topic_count: 0, items: [] },
      ai_news: { item_count: 0, items: [] },
      external_finance: { raw_item_count: 0, overview: [] },
      key_investment_messages: [],
    };
    vi.stubGlobal("fetch", vi.fn(async () => response(timedLane)));

    const { container } = render(ResearchView, { props: { archiveDate: "20260804" } });
    expect((await screen.findAllByText("较新来源")).length).toBeGreaterThan(0);
    const feedList = container.querySelector<HTMLElement>(".hourly-feed-list");
    expect(feedList).toBeTruthy();
    if (!feedList) throw new Error("missing main feed list");
    const cards = Array.from(feedList.children).filter((node) => node.classList.contains("hourly-feed-card"));
    expect(cards.map((card) => card.querySelector(".hourly-feed-title")?.textContent)).toEqual([
      "较新来源",
      "首字段无效但可回退来源",
      "空格偏移来源",
      "较早来源",
      "无效时间来源",
      "无时区来源",
      "时间缺失来源",
    ]);
    expect(cards[0].textContent).toContain("采集时间：2026-08-04 11:00:00+08:00 · 抓取时间：未提供");
    expect(cards[1].textContent).toContain("抓取时间：无法核验 · 采集时间：2026-08-04 10:00:00+08:00");
    expect(cards[1].textContent).not.toContain("抓取时间：未提供");
    expect(cards[2].textContent).toContain("获取时间：2026-08-04 09:30:00 +08:00");
    expect(cards[4].textContent).toContain("获取时间：无法核验");
    expect(cards[5].textContent).toContain("获取时间：无法核验");
    expect(cards[5].textContent).toContain("原文时间：CANNOT_CONFIRM");
    expect(cards[6].textContent).toContain("获取时间：CANNOT_CONFIRM");
    expect(cards[4].textContent).not.toContain("not-a-timestamp");
    expect(cards[5].textContent).not.toContain("2026-08-04T09:00:00");
    expect(cards[6].textContent).not.toContain("2026-08-04T09:00:00");
  });

  it("shows exactly the three exact-date morning articles in the early tab", async () => {
    const morningArticles = [
      { title: "8月27日盘前纪要", url: "https://news.example/morning-brief", source: "韭研公社" },
      { title: "8月27日盘前解读", url: "https://news.example/morning-read", source: "韭研公社" },
      { title: "8月27日开盘必读资讯", url: "https://news.example/morning-open", source: "韭研公社" },
    ];
    const morningLane = {
      ...lane("20260827"),
      morning_news: { status: "GENERATED_SNAPSHOT", articles: morningArticles },
      news_workbench: { schema_version: "x", status: "ok", action_rows: [{ title: "工作台行动行", kind: "article" }] },
      zsxq_hourly: { schema_version: "x", status: "ok", topic_count: 20, items: [{ title: "星球话题", kind: "article" }] },
      ai_news: { item_count: 31, items: [{ title: "AI新闻条目", kind: "article" }] },
      external_finance: { raw_item_count: 5, overview: [{ title: "财经头条", kind: "article" }] },
      key_investment_messages: [{ evidence_text: "重点消息", kind: "article" }],
    };
    vi.stubGlobal("fetch", vi.fn(async () => response(morningLane)));

    const { container } = render(ResearchView, { props: { archiveDate: "20260827" } });
    await screen.findByText("情报阅读");
    await fireEvent.click(screen.getByRole("button", { name: "早盘" }));

    const feedList = container.querySelector<HTMLElement>(".hourly-feed-list");
    expect(feedList).toBeTruthy();
    if (!feedList) throw new Error("missing main feed list");
    const cards = Array.from(feedList.children).filter((node) => node.classList.contains("hourly-feed-card"));
    expect(cards).toHaveLength(3);
    for (const article of morningArticles) {
      expect(within(feedList).getByText(article.title)).toBeTruthy();
    }
    expect(within(feedList).queryByText("星球话题")).toBeNull();
    expect(within(feedList).queryByText("财经头条")).toBeNull();
    expect(within(feedList).queryByText("AI新闻条目")).toBeNull();
    expect(Array.from(feedList.querySelectorAll<HTMLAnchorElement>("a")).map((link) => link.href)).toEqual(
      morningArticles.map((article) => article.url),
    );
  });

  it("shows one ZSXQ article for repeated stock associations while retaining every associated stock", async () => {
    const feedLane = {
      ...lane("20261208"),
      zsxq_hourly: {
        status: "LIVE_HOURLY",
        items: [
          { article_id: "entity-e1", source_title: "车规芯片概念股 车规芯片概念股...", stock_code: "688380.SH", stock_name: "中微半导", entity_role: "NONREPORT_EXISTING_ENTITY", evidence_level: "L2_MEDIUM", recommendation_status: "RESEARCH_ONLY", evidence_sentence: "原文证据甲", url: "https://example.test/topic/1", fetched_at: "2026-12-08T12:01:00+08:00", published_at: "2026-12-08T11:27:22+08:00", collected_at: "2026-12-08T12:00:12+08:00" },
          { article_id: "entity-e2", source_title: "车规芯片概念股 车规芯片概念股...", stock_code: "603986.SH", stock_name: "兆易创新", entity_role: "NONREPORT_EXISTING_ENTITY", evidence_level: "L2_MEDIUM", recommendation_status: "RESEARCH_ONLY", evidence_sentence: "原文证据乙", url: "https://example.test/topic/1", published_at: "2026-12-08T11:27:22+08:00", collected_at: "2026-12-08T12:00:12+08:00" },
          { article_id: "entity-e3", source_title: "国芯科技", stock_code: "688262.SH", stock_name: "国芯科技", url: "https://example.test/topic/2", published_at: "2026-12-08T10:59:57+08:00", collected_at: "not-a-time" },
          { article_id: "unbound-e1", source_title: "研究主题 研究主题", stock_code: "000001.SZ", stock_name: "证券甲" },
          { article_id: "unbound-e2", source_title: "待核同题", stock_code: "000002.SZ", stock_name: "证券乙" },
        ],
      },
    };
    vi.stubGlobal("fetch", vi.fn(async () => response(feedLane)));

    const { container } = render(ResearchView, { props: { archiveDate: "20261208" } });
    await screen.findByText("情报阅读");
    await fireEvent.click(screen.getByRole("button", { name: "星球" }));

    const feedList = container.querySelector<HTMLElement>(".hourly-feed-list");
    expect(feedList).toBeTruthy();
    if (!feedList) throw new Error("missing main feed list");
    const cards = Array.from(feedList.children).filter((node) => node.classList.contains("hourly-feed-card"));
    expect(cards).toHaveLength(4);
    expect(cards[0].querySelector(".hourly-feed-title")?.textContent).toBe("车规芯片概念股");
    expect(cards[0].querySelector(".hourly-feed-title")?.getAttribute("title")).toBe("车规芯片概念股 车规芯片概念股...");
    expect(cards[2].querySelector(".hourly-feed-title")?.textContent).toBe("研究主题 研究主题");
    expect(container.querySelectorAll('a[href="https://example.test/topic/1"]')).toHaveLength(1);
    expect(cards[0].textContent).toContain("中微半导 688380.SH");
    expect(cards[0].textContent).toContain("兆易创新 603986.SH");
    expect(cards[0].textContent).toContain("证据行 2 条");
    const evidenceDetails = cards[0].querySelector("[data-associated-evidence]");
    expect(evidenceDetails?.querySelectorAll(":scope > .hourly-summary")).toHaveLength(2);
    expect(evidenceDetails?.textContent).toContain("原文证据甲");
    expect(evidenceDetails?.textContent).toContain("关联的非研报实体");
    expect(evidenceDetails?.textContent).toContain("增强证据");
    expect(evidenceDetails?.textContent).toContain("只读研究");
    expect(evidenceDetails?.textContent).toContain("获取时间：2026-12-08 12:01:00+08:00");
    expect(evidenceDetails?.querySelector('[title="NONREPORT_EXISTING_ENTITY"]')).toBeTruthy();
    expect(evidenceDetails?.querySelector('[title="L2_MEDIUM"]')).toBeTruthy();
    expect(evidenceDetails?.querySelector('[title="RESEARCH_ONLY"]')).toBeTruthy();
    expect(cards[1].querySelector("[data-associated-evidence]")?.textContent).toContain("采集时间：无法核验");
    expect(cards[0].textContent).toContain("采集时间：2026-12-08 12:00:12+08:00");
    expect(cards[0].textContent).toContain("抓取时间：未提供");

    await fireEvent.click(screen.getByRole("button", { name: "早盘" }));
    const zsxqPreview = Array.from(container.querySelectorAll<HTMLElement>(".hourly-source-column"))
      .find((column) => column.querySelector("h4")?.textContent === "知识星球");
    expect(zsxqPreview?.querySelector(".hourly-feed-title")?.textContent).toBe("车规芯片概念股");
    expect(zsxqPreview?.querySelector(".hourly-feed-title")?.getAttribute("title")).toBe("车规芯片概念股 车规芯片概念股...");
  });

  it("does not render absent research quality counters as zero in a live hourly lane", async () => {
    const liveLane = {
      ...lane("20261208"),
      endpoint_mode: "LIVE_HOURLY",
      research_quality_summary: { source_counts: { zsxq: 11 } },
      stock_research_timeline: Array.from({ length: 11 }, (_, index) => ({
        evidence_id: `entity-${index}`,
        stock_code: `60${String(index).padStart(4, "0")}.SH`,
        stock_name: `证券${index}`,
        event_time: "2026-12-08T11:27:22+08:00",
      })),
      stock_research_daily: [],
      stock_pool_quarantined: Array.from({ length: 11 }, (_, index) => ({ stock_code: `60${String(index).padStart(4, "0")}.SH` })),
      zsxq_hourly: {
        status: "LIVE_HOURLY",
        item_count: 11,
        topic_count: 11,
        source_counts: { zsxq: 11 },
        items: Array.from({ length: 11 }, (_, index) => ({
          article_id: `entity-${index}`,
          source_type: "zsxq",
          url: `https://example.test/topic/${index < 8 ? "1" : String(index - 6)}`,
          stock_code: `60${String(index).padStart(4, "0")}.SH`,
          stock_name: `证券${index}`,
        })),
      },
    };
    vi.stubGlobal("fetch", vi.fn(async () => response(liveLane)));

    render(ResearchView, { props: { archiveDate: "20261208" } });

    await waitFor(() => expect(screen.getByText("质量状态")).toBeTruthy());
    expect(screen.getByText("知识星球原文").parentElement?.textContent).toContain("4");
    expect(screen.getByText("知识星球原文").parentElement?.textContent).toContain("股票关联证据 11 条");
    const quality = screen.getByText("质量状态").parentElement;
    expect(quality?.textContent).toContain("来源记录11");
    expect(quality?.textContent).toContain("原始条目未评估");
    expect(quality?.textContent).toContain("研报条目未评估");
    expect(quality?.textContent).toContain("证据行11");
    expect(quality?.textContent).toContain("股票池0");
    expect(quality?.textContent).toContain("隔离待核11");
    expect(quality?.textContent).toContain("增强证据未评估");
    expect(quality?.textContent).toContain("强证据未评估");
  });

  it("ends loading and shows a typed exact-date placeholder", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response({
      ...lane("20260217"), status: "NOT_MATERIALIZED", reason: "RESEARCH_LANE_SNAPSHOT_NOT_FOUND",
    })));

    render(ResearchView, { props: { archiveDate: "20260217" } });

    expect(await screen.findByText("20260217 研报归档未发布")).toBeTruthy();
    expect(screen.getByText("RESEARCH_LANE_SNAPSHOT_NOT_FOUND")).toBeTruthy();
  });

  it("rejects an exact research response whose date evidence is wrong", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response(lane("20260803"))));

    render(ResearchView, { props: { archiveDate: "20260804" } });

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("日期证据错误");
    expect(screen.queryByText("中材国际")).toBeNull();
  });

  it("rejects an exact research response with missing date evidence", async () => {
    const missingDate = { ...lane() } as Record<string, unknown>;
    delete missingDate.research_date;
    vi.stubGlobal("fetch", vi.fn(async () => response(missingDate)));

    render(ResearchView, { props: { archiveDate: "20260804" } });

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("日期证据错误");
    expect(screen.queryByText("中材国际")).toBeNull();
  });

  it("only renders safe finance original links and falls back past a dangerous primary URL", async () => {
    const financeLane = lane() as unknown as Record<string, unknown>;
    financeLane.external_finance = {
      overview: [
        {
          title: "安全回退",
          original_url: "javascript:alert(1)",
          source_url: "https://finance.example/fallback",
          url: "https://finance.example/generic-must-not-be-used",
        },
        {
          title: "危险全部拒绝",
          original_url: "data:text/html,blocked",
          source_url: "file:///tmp/blocked",
          url: "https://finance.example/generic-must-not-be-used-either",
        },
        {
          title: "凭证拒绝",
          original_url: "https://user:pass@finance.example/private",
          source_url: "/relative",
          url: "https://finance.example/generic-must-not-be-used-last",
        },
      ],
    } as Record<string, unknown>;
    vi.stubGlobal("fetch", vi.fn(async () => response(financeLane)));

    const { container } = render(ResearchView, { props: { archiveDate: "20260804" } });

    await screen.findAllByText("安全回退");
    const links = Array.from(container.querySelectorAll<HTMLAnchorElement>("a")).map((link) => link.href);
    expect(links).toContain("https://finance.example/fallback");
    expect(links.some((href) => href.includes("generic-must-not-be-used"))).toBe(false);
    expect(links.some((href) => /^(javascript|data|file):/i.test(href))).toBe(false);
    expect(links.some((href) => href.includes("user:pass@"))).toBe(false);
  });

  it("reports verified finance zero separately from the raw capture and exposes the admission reason", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response({
      ...lane("20261208"),
      external_finance: {
        status: "CANNOT_CONFIRM",
        item_count: 0,
        raw_item_count: 70,
        overview: [],
        details: [],
        cannot_confirm: ["EXTERNAL_FINANCE_ITEM_STALE", "EXTERNAL_FINANCE_ORIGINAL_URL_UNRESOLVED"],
      },
    })));

    const { container } = render(ResearchView, { props: { archiveDate: "20261208" } });
    await screen.findByText("情报阅读");
    const status = within(screen.getByLabelText("研报状态条"));
    const finance = status.getByText("外部财经").parentElement;
    expect(finance?.querySelector("strong")?.textContent).toBe("0");
    expect(finance?.textContent).toContain("原始抓取 70 条");
    await fireEvent.click(screen.getByRole("button", { name: "财经" }));

    const feed = container.querySelector(".hourly-feed-list");
    expect(feed?.textContent).toContain("外部财经可展示 0 条");
    expect(feed?.textContent).toContain("原始抓取 70 条");
    expect(feed?.textContent).toContain("超过时效");
    expect(feed?.textContent).toContain("未确认原文链接");
  });

  it("keeps finance count unknown when no verified count was published", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response({
      ...lane("20261208"),
      external_finance: { status: "CANNOT_CONFIRM", overview: [] },
    })));

    const { container } = render(ResearchView, { props: { archiveDate: "20261208" } });
    await screen.findByText("情报阅读");
    const status = within(screen.getByLabelText("研报状态条"));
    const finance = status.getByText("外部财经").parentElement;
    expect(finance?.querySelector("strong")?.textContent).toBe("未评估");
    await fireEvent.click(screen.getByRole("button", { name: "财经" }));
    expect(container.querySelector(".hourly-feed-list")?.textContent).toContain("外部财经来源待核，可展示条数未知");
    expect(container.querySelector(".hourly-feed-list")?.textContent).not.toContain("0 条");
  });

  it("keeps the frozen 25-stock lookup separate from the current 191-row research lane", async () => {
    const rows = Array.from({ length: 191 }, (_, index) => ({
      stock_code: `OTHER-${index + 1}`,
      stock_name: `未改写队列-${index + 1}`,
      research_score: 100 - index,
      report_subject_eligible: true,
      evidence_count: 1,
      evidence_level: "L2_MEDIUM",
      themes: ["测试"],
    }));
    const lanePayload = {
      ...lane("20261027"),
      stock_research_daily: rows,
    };
    const fetchMock = vi.fn(async (url: string) => (
      response(url.includes("zero-to-history-high-position") ? frozenPosition : {
        ...lanePayload,
      })
    ));
    vi.stubGlobal("fetch", fetchMock);

    const { container } = render(ResearchView, { props: { archiveDate: "20261027" } });
    await screen.findByText("8 主线");
    expect(lanePayload.stock_research_daily).toHaveLength(191);
    expect(container.textContent).toContain("未改写队列-8");
    expect(fetchMock.mock.calls.filter(([url]) => url.startsWith("/api/v4/research/lane"))).toHaveLength(1);

    await fireEvent.click(screen.getByRole("button", { name: "读取冻结值" }));
    expect(await screen.findByText("12.644526445264452%")).toBeTruthy();
    expect(screen.getByText("8 主线")).toBeTruthy();
    expect(lanePayload.stock_research_daily).toHaveLength(191);
    expect(lanePayload.stock_research_daily).toEqual(rows);
    expect(lanePayload.stock_research_daily.every((row) => !("zero_to_history_high_position_pct" in row))).toBe(true);
    expect(container.textContent).toContain("源日期：2026-10-23");
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/v4/research/lane?research_date=20261027", expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v4/research/zero-to-history-high-position?ts_code=000156.SZ&asof=20261023",
    );
  });

  it("pins the live frozen-position card and discards an earlier publication response", async () => {
    const pinA = "a".repeat(64), pinB = "b".repeat(64);
    const positionPaths: URL[] = [];
    let finishA!: (value: ReturnType<typeof response>) => void;
    const pendingA = new Promise<ReturnType<typeof response>>((resolve) => { finishA = resolve; });
    const unavailable = { ...frozenPosition, publication_id: pinB, status: "CANNOT_CONFIRM",
      zero_to_history_high_position_pct: null, basis: null, cannot_confirm: ["BOUND_POSITION25_FROZEN_ARTIFACT_UNAVAILABLE"] };
    vi.stubGlobal("fetch", vi.fn(async (input: string) => {
      const url = new URL(input, window.location.origin);
      const pin = url.searchParams.get("publication_id");
      if (url.pathname.endsWith("/zero-to-history-high-position")) {
        positionPaths.push(url);
        if (positionPaths.length === 1) return pendingA;
        return response(positionPaths.length === 2 ? unavailable : { ...frozenPosition, publication_id: pinA });
      }
      if (url.pathname.endsWith("/lane")) {
        return response({ ...lane(), publication_id: pin, lane_status: "READY",
          daily_archive_status: "NOT_MATERIALIZED", research_pool_bridge: [], hourly_research: {} });
      }
      return { ok: false, status: 404 };
    }));
    const view = render(ResearchView, { props: { archiveDate: "20260804", publicationId: pinA } });
    const click = () => fireEvent.click(screen.getByRole("button", { name: "读取冻结值" }));
    await click();
    expect(positionPaths.map((url) => url.searchParams.get("publication_id"))).toEqual([pinA]);
    await view.rerender({ publicationId: pinB });
    await click();
    expect(await screen.findByText(/BOUND_POSITION25_FROZEN_ARTIFACT_UNAVAILABLE/)).toBeTruthy();
    finishA(response({ ...frozenPosition, publication_id: pinA }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText("12.644526445264452%")).toBeNull();
    expect(screen.getByText(/BOUND_POSITION25_FROZEN_ARTIFACT_UNAVAILABLE/)).toBeTruthy();
    await click();
    expect(await screen.findByText(/数据发布版本不一致/)).toBeTruthy();
    expect(positionPaths.map((url) => url.searchParams.get("publication_id"))).toEqual([pinA, pinB, pinB]);
    await view.rerender({ publicationId: null });
    await click();
    expect(positionPaths).toHaveLength(3);
  });

  it("shows the one repair SOP as uncached escaped text at the top-level control", async () => {
    const sopContent = "# 单股修复 SOP\n<script>must stay text</script>";
    const sop = {
      schema_version: "v4.research.single_stock_repair_sop.v1",
      status: "READY",
      content_type: "text/markdown; charset=utf-8",
      content: sopContent,
      source: {
        path: "/Users/lexi/Desktop/学习/因子工厂/research/a_share_local_panel_completion_20261024/SOP_SINGLE_STOCK_REPAIR.md",
        sha256: "a".repeat(64),
        size_bytes: sopContent.length,
      },
      cannot_confirm: [],
      write_policy: "read_only",
      RESEARCH_ONLY: true,
      production_allowed: false,
      buy_gate_updated: false,
      orders_sent: false,
    };
    const fetchMock = vi.fn(async (url: string) => (
      response(url.includes("single-stock-repair-sop") ? sop : lane())
    ));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(ResearchView, { props: { archiveDate: "20260804" } });
    await screen.findAllByText("中材国际");

    await fireEvent.click(screen.getByRole("button", { name: "研究面板更新 SOP" }));
    await waitFor(() => expect(container.querySelector(".repair-sop-content")?.textContent).toContain(sopContent));

    const sopText = container.querySelector(".repair-sop-content");
    expect(sopText?.querySelector("script")).toBeNull();
    expect(container.textContent).toContain(sop.source.path);
    expect(container.textContent).toContain(sop.source.sha256);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/v4/research/lane?research_date=20260804", expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v4/research/single-stock-repair-sop",
      { cache: "no-store" },
    );
  });
});

it("keeps the exact and latest research lane and its projections on the captured view pin", async () => {
  const pin = "a".repeat(64);
  const researchDate = "20260804";
  const pinnedLane = { ...lane(researchDate), publication_id: pin, lane_status: "READY",
    daily_archive_status: "NOT_MATERIALIZED", research_pool_bridge: [], hourly_research: {} };
  const requests: URL[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const url = new URL(input, window.location.origin);
    requests.push(url);
    if (url.pathname.endsWith("/lane")) {
      return response({ ...pinnedLane, endpoint_mode: url.searchParams.has("research_date") ? "EXACT" : "LATEST" });
    }
    return { ok: false, status: 404 };
  }));
  try {
    render(ResearchView, { props: { archiveDate: researchDate, publicationId: pin } });
    await waitFor(() => expect(requests.some((url) => url.pathname.endsWith("/machine-cards"))).toBe(true));
    await fireEvent.click(screen.getByRole("button", { name: "查看 latest" }));
    await waitFor(() => expect(requests.filter((url) => url.pathname.endsWith("/lane"))).toHaveLength(2));
    expect(requests.some((url) => url.pathname.endsWith("/stock-clues"))).toBe(true);
    expect(requests.every((url) => url.searchParams.get("publication_id") === pin)).toBe(true);
    const latest = requests.filter((url) => url.pathname.endsWith("/lane"))[1];
    expect(latest.searchParams.has("research_date")).toBe(false);
  } finally {
    cleanup();
    vi.unstubAllGlobals();
  }
});
