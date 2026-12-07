import { cleanup, render, screen } from "@testing-library/vue";
import { afterEach, describe, expect, it } from "vitest";

import HkCloseReviewPanel from "./HkCloseReviewPanel.vue";

afterEach(cleanup);

describe("HK close calendar states", () => {
  it("shows a securities-market holiday without presenting a Top20 or zero hit count", () => {
    const review = {
      market: "HK",
      status: "NON_TRADING_DAY",
      model_selection_review: {
        status: "NON_TRADING_DAY",
        row_counts: {},
        models: {},
        stages: {},
        close_top20: [],
        top20_attribution: [],
      },
    } as const;

    const { container } = render(HkCloseReviewPanel, { props: { review } });

    expect(screen.getByTestId("hk-close-calendar-skip").textContent).toContain("港股市场当日休市");
    expect(screen.queryByText("收盘 Top20")).toBeNull();
    expect(container.querySelector("tbody tr")).toBeNull();
    expect(screen.queryByText("0/20")).toBeNull();
  });
});

describe("HK close partial observation", () => {
  it("displays exact-day owner evidence with missing and unverified stages kept explicit", () => {
    const review = {
      market: "HK",
      status: "PARTIAL",
      model_selection_review: {
        status: "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE",
        owner_observation: {
          scope: "OWNER_CLOSE_READ_ONLY",
          observed_at: "2026-12-07T16:10:00+08:00",
          close_snapshot_rows: 468,
          verified_stage_count: 1,
          expected_stage_count: 3,
        },
        stage_input_evidence: {
          STAGE_0925: { status: "READY" },
          STAGE_0930_0935: { status: "NOT_MATERIALIZED", cannot_confirm: ["HK_STAGE_INPUT_MISSING"] },
          STAGE_0935_0940: { status: "CANNOT_CONFIRM", cannot_confirm: ["HK_ACTIVE_SNAPSHOT_UNAVAILABLE"] },
        },
        missing_stages: ["STAGE_0930_0935"],
        unverified_stages: ["STAGE_0935_0940"],
        row_counts: { close_top20: 20, stage_rows: null },
        top20_attribution: [{ rank: 1, code: "HK.00325", name: "布鲁可", stage_union_hit: null }],
      },
    } as const;
    render(HkCloseReviewPanel, { props: { review } });

    const evidence = screen.getByTestId("hk-owner-close-observation");
    expect(evidence.textContent).toContain("同日港股通收盘观察 · PARTIAL");
    expect(evidence.textContent).toContain("468 行收盘快照，已核验 1/3 个阶段");
    expect(evidence.textContent).toContain("原生港股收盘复盘待发布");
    expect(screen.getByRole("row", { name: /09:20 竞价二筛/ }).textContent).toContain("已核验");
    expect(screen.getByRole("row", { name: /09:30–09:35/ }).textContent).toContain("缺失 · HK_STAGE_INPUT_MISSING");
    expect(screen.getByRole("row", { name: /09:35–09:40/ }).textContent).toContain("待核 · 没有可用");
    expect(screen.getByTestId("hk-stage-union-summary").textContent).toContain("统计待验证");
    expect(screen.getByRole("cell", { name: "布鲁可" })).toBeTruthy();
    expect(screen.queryByText("0/20")).toBeNull();
  });

  it("shows existing partial evidence and tri-state Top20 observations separately from the formal union", () => {
    const review = {
      market: "HK",
      model_selection_review: {
        trade_date: "20260923",
        status: "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE",
        models: {
          "0.2_prob_active": {
            evidence_status: "CANNOT_CONFIRM",
            selected_count: null,
            hit_count: null,
          },
          "observed_0.2_prob_active": {
            evidence_status: "PARTIAL_RESEARCH_ONLY",
            selected_codes: Array.from({ length: 100 }, (_, index) => `HK.${String(index + 1).padStart(5, "0")}`),
            selected_count: 100,
            hit_codes: ["HK.00001"],
            hit_count: 1,
            score_rows: 100,
            unique_score_codes: 100,
            candidate_status: "CANDIDATE_ONLY_CANNOT_CONFIRM",
            cannot_confirm: ["OBSERVED_0_2_CANDIDATE_IS_NOT_FORMAL_OR_PIT_VERIFIED"],
          },
        },
        stage_union: {
          evidence_status: "CANNOT_CONFIRM",
          selected_count: null,
          hit_count: null,
        },
        observed_stage_union: {
          evidence_status: "PARTIAL_RESEARCH_ONLY",
          selected_codes: [
            "HK.00001", "HK.00002", "HK.00003", "HK.00005", "HK.00006", "HK.00007",
            "HK.00008", "HK.00009", "HK.00010", "HK.00011", "HK.00012", "HK.00013",
            "HK.00014", "HK.00015", "HK.00016", "HK.00017", "HK.00018", "HK.00019",
            "HK.00020", "HK.00021", "HK.00022", "HK.00023", "HK.00024", "HK.00025",
          ],
          selected_count: 24,
          hit_codes: ["HK.00001", "HK.00002", "HK.00003", "HK.00005", "HK.00006", "HK.00007"],
          hit_count: 6,
          stage_ids: ["STAGE_0930_0935", "STAGE_0935_0940", "STAGE_0940_0945", "STAGE_0945_1030", "STAGE_1300_1315", "STAGE_1445_1500"],
          expected_stage_count: 7,
        },
        row_counts: { stage_rows: 70 },
        close_top20: [
          { rank: 1, code: "HK.00001", name: "观察到", observed_model_0_2_hit: true, stage_union_hit: false },
          { rank: 2, code: "HK.00004", name: "部分行未见", observed_model_0_2_hit: false },
        ],
        top20_attribution: [
          { rank: 1, code: "HK.00001", name: "观察到", model_0_2_hit: null, stage_union_hit: null },
          { rank: 2, code: "HK.00004", name: "部分行未见", model_0_2_hit: null, stage_union_hit: null },
        ],
        missing_stages: ["STAGE_0930_0935"],
        cannot_confirm: ["HK_STAGE_CUTOFF_UNSAFE"],
      },
    } as const;

    const { container } = render(HkCloseReviewPanel, { props: { review } });

    const observation = screen.getByTestId("hk-observed-stage-union");
    expect(observation.textContent).toContain("研究阶段并集（部分观察）");
    expect(observation.textContent).toContain("6/20");
    expect(observation.textContent).toContain("70 行 / 24 个去重代码");
    expect(observation.textContent).toContain("6/7 阶段有观察行");
    expect(observation.textContent).toContain("PIT未验证 · NO_BUY");
    const model = screen.getByTestId("hk-observed-model");
    expect(model.textContent).toContain("研究观察 0.2（非正式）");
    expect(model.textContent).toContain("1/20");
    expect(model.textContent).toContain("100/100");
    expect(screen.getByTestId("hk-observed-stage-boundary").textContent).toContain("不升格为正式七阶段并集");
    const rows = [...container.querySelectorAll("tbody tr")];
    expect(rows).toHaveLength(2);
    expect(rows.every(row => row.children[4].textContent === "缺证" && row.children[5].textContent === "缺证")).toBe(true);
    expect(screen.getByText("HK_STAGE_CUTOFF_UNSAFE")).toBeTruthy();
  });

  it("keeps Top20 observation at CANNOT_CONFIRM when the partial source is absent", () => {
    const review = {
      market: "HK",
      model_selection_review: {
        trade_date: "20260923",
        status: "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE",
        stage_union: { evidence_status: "CANNOT_CONFIRM", selected_count: null, hit_count: null },
        row_counts: { stage_rows: 70 },
        close_top20: [{ rank: 1, code: "HK.00001", name: "不可确认" }],
      },
    } as const;

    const { container } = render(HkCloseReviewPanel, { props: { review } });

    expect(screen.getByTestId("hk-observed-model-unavailable").textContent).toContain("不可用");
    expect(screen.queryByTestId("hk-observed-stage-union")).toBeNull();
    expect(container.querySelector("tbody tr")?.textContent).toContain("不把缺失解释为 0 命中");
  });
});
