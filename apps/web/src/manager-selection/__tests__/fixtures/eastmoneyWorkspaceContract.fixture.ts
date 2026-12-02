import { createHash } from "node:crypto";

export const eastmoneyFixtureDate = "20260929";
const retrievedAt = "2026-09-29T13:10:41+08:00";
const cutoff = "2026-09-29T13:22:00+08:00";
const researchOnly = {
  RESEARCH_ONLY: true, production_allowed: false, buy_gate_updated: false, orders_sent: false,
};
const digest = (value: string) => createHash("sha256").update(value).digest("hex");

function evidence(sourceKey: string, url: string, fixtureBody: string) {
  return {
    source_key: sourceKey,
    request: { method: "GET", url },
    retrieved_at: retrievedAt,
    blob_sha256: digest(JSON.stringify({ url, fixtureBody })),
    body_sha256: digest(fixtureBody),
  };
}

// Source URLs exercise the Eastmoney contract. All notice, evidence and body content is synthetic.
function document(stockCode: string, name: string, artCode: string) {
  const sourceUrl = `https://pdf.dfcfw.com/pdf/H2_${artCode}_1.pdf`;
  const content = (page: number) =>
    `https://np-cnotice-stock.eastmoney.com/api/content/ann?art_code=${artCode}&client_source=web&page_index=${page}`;
  const list = `https://np-anotice-stock.eastmoney.com/api/security/ann?ann_type=H&stock_list=${stockCode}&page_index=1`;
  const bodyPages = [1, 2].map(page => {
    const text = `${artCode} 合成测试正文第 ${page} 页\n` +
      "合成测试正文，用来验证完整公告文本逐页读取和渲染。".repeat(240);
    const sourceRef = evidence(`${artCode}:page:${page}`, content(page), text);
    return { page_index: page, text, text_sha256: digest(text), source_ref: sourceRef };
  });
  const body = bodyPages.map(page => page.text).join("\n\n");
  const pdf = evidence(`${artCode}:pdf`, sourceUrl, `Synthetic PDF reference for ${artCode}`);
  return {
    ...researchOnly,
    schema_version: "v4.manager_research.eastmoney_hk_document.v2",
    source: "EASTMONEY_HK",
    source_identity: "EASTMONEY_HK_MIRROR_NOT_HKEX_OFFICIAL",
    event_id: digest(artCode),
    symbol: `HK.${stockCode}`,
    name,
    title: "公告契约合成样本",
    market_code: "116",
    stock_code: stockCode,
    art_code: artCode,
    target_trade_date: eastmoneyFixtureDate,
    notice_date: "2026-09-28 00:00:00",
    display_time: "2026-09-28 18:02:03:396",
    display_time_iso: "2026-09-28T18:02:03.396+08:00",
    available_at: retrievedAt,
    retrieved_at: retrievedAt,
    publication_status: "CANNOT_CONFIRM_FIRST_PUBLICATION",
    hkex_first_publication_verified: false,
    fresh_catalyst_eligible: false,
    focus_eligible: false,
    buy_allowed: false,
    full_pdf_stored: true,
    body_status: "FULL_CONTENT_API_TEXT_VERIFIED",
    body_source: "EASTMONEY_CONTENT_API_PAGES",
    body_text: body,
    body_sha256: digest(body),
    content_page_count: bodyPages.length,
    body_pages: bodyPages,
    pdf_text_extraction_status: "UNVERIFIED_ENCODING",
    pdf_page_count: 2,
    pdf_bytes: 256,
    document_sha256: pdf.body_sha256,
    source_url: sourceUrl,
    content_url: content(1),
    source_refs: [evidence(`${artCode}:list`, list, artCode), ...bodyPages.map(page => page.source_ref), pdf],
  };
}

export function makeEastmoneyWorkspaceContractFixture() {
  const date = eastmoneyFixtureDate;
  const announcements = {
    ...researchOnly,
    target_trade_date: date,
    status: "NOT_RUN",
    count_known: false,
    official_documents: [],
    capture_runs: [],
    gaps: [],
    eastmoney_hk_status: "PARTIAL",
    eastmoney_hk_documents: [
      document("09991", "合成公司甲", "ANSYNTHFIXTURE01"),
      document("09992", "合成公司乙", "ANSYNTHFIXTURE02"),
    ],
  };
  return {
    ...researchOnly,
    schema_version: "v4.manager_research.workspace.v1",
    semantic_version: "20260921.manager-semantic.r3.v1",
    input_identity: digest("Synthetic Eastmoney workspace contract"),
    target_trade_date: date,
    focus_symbols: [],
    lanes: ["STAGE", "CATALYST", "CLOSE"].map(lane => ({
      lane, owner: `FIXTURE_${lane}`, state: "NOT_RUN", target_date: date,
      stock_count: null, last_attempt_at: null, last_success_at: null, run_id: null,
      execution_kind: "READ_ONLY", failure_reasons: [], next_plan: null,
      schedule_status: "UNBOUND", input_coverage: {},
    })),
    stocks: [],
    themes: [],
    company_events: [],
    rejected_relations: [],
    materials: [],
    gaps: [],
    summary: { stock_count: 0, relation_count: 0, theme_count: 0, reused_material_count: 0, formal_recommendation_count: 0 },
    briefing: { headline: "", ordering_explanation: "" },
    plan_context: { research_cutoff: cutoff, market_session: "", market_data_verified: false },
    plan_product: { status: "CURRENT" },
    workspace_plan_attempt: { state: "SUCCEEDED" },
    owner_chain: {},
    announcement_observation: {
      ...announcements,
      schema_version: "v4.manager_research.announcement_observation.v1",
      research_cutoff: cutoff,
      prior_session: "20260928",
      latest_attempt: null,
      observations: [],
      pending_observations: [],
      coverage: {},
      independent_of_strict_near_focus: true,
    },
    announcement_review: {
      ...announcements,
      schema_version: "v4.manager_research.announcement_review.v1",
      daily_publication_date: date,
      publication_timezone: "Asia/Hong_Kong",
      coverage: { publication_date: date, source_coverage_cutoff: null, observed_document_count: null },
      retained_cross_day: { counts_by_publication_date: {}, source_products: [] },
    },
  };
}
