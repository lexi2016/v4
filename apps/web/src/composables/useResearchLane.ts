// Shared derivation helpers for the research decision-desk components.
import { computed, ref, watch, type ComputedRef, type InjectionKey, type Ref, type WatchSource } from "vue";

import { fetchMachineCards, fetchStockClues, type MachineCardsPayload, type ResearchLane, type StockCluesPayload } from "../api/research_lane";

import { feedCardKey, groupZsxqRows, sortFeedCardsByFetchedAt, text } from "./researchFeedPresentation";

export {
  feedCardKey,
  displayFeedTitle,
  feedFetchTimeLabel,
  feedPublishedTimeLabel,
  fetchedAt,
  fetchedAtField,
  financeOriginalUrl,
  formatFeedTimestamp,
  publishedAt,
  safeExternalUrl,
  sortFeedCardsByFetchedAt,
  text,
  timestampMs,
} from "./researchFeedPresentation";

export function num(value: unknown, fallback = 0): number {
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
}

export type ResearchCountPresentation = number | "未评估" | "未生成";
export type ResearchAuxCountPresentation = number | "读取中" | "CANNOT_CONFIRM" | "NOT_MATERIALIZED" | "—" | "来源不完整" | `${number} · 来源不完整`;

/** One payload-bound view model for the status strip; source counts stay distinct. */
export interface ResearchStatusPresentation {
  newItemCount: ResearchCountPresentation;
  zsxqTopicCount: ResearchCountPresentation;
  zsxqEvidenceRowCount?: ResearchCountPresentation;
  ocr: string;
  externalFinanceCount: ResearchCountPresentation;
  externalFinanceRawCount: ResearchCountPresentation;
  aiNewsCount: ResearchCountPresentation;
  wechatArticleCount: number;
  machineCardCount: ResearchAuxCountPresentation;
  confirmedStockClueCount: ResearchAuxCountPresentation;
  stockMainlineLength: number;
  stockTimelineLength: number;
  keyMessagesCount: ResearchCountPresentation;
  hourlySlotCount: ResearchCountPresentation;
}

function statusRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

const AI_DISCOVERY_ONLY_REASON = "AIHOT_PUBLIC_PAGE_DISCOVERY_ONLY";
const KEY_MESSAGES_NOT_MATERIALIZED_REASON = "LANE_PERIPHERAL_NOT_MATERIALIZED:key_investment_messages";

function hasReasonCode(value: unknown, code: string): boolean {
  if (!Array.isArray(value)) return false;
  return value.some((item) => {
    if (typeof item === "string") return item === code;
    const itemRecord = statusRecord(item);
    return [itemRecord.code, itemRecord.reason, itemRecord.description]
      .some((candidate) => text(candidate) === code);
  });
}

function keyMessagesNotMaterialized(payload: ResearchLane): boolean {
  const messages = payload.key_investment_messages;
  return (!Array.isArray(messages) || messages.length === 0)
    && hasReasonCode(payload.cannot_confirm, KEY_MESSAGES_NOT_MATERIALIZED_REASON);
}

function aiReadyEmptyMessage(ai: Record<string, unknown>): string {
  const items = Array.isArray(ai.items) ? ai.items : [];
  if (text(ai.status).toUpperCase() !== "READY_EMPTY" || ai.item_count !== 0 || items.length !== 0) return "";
  if (hasReasonCode(ai.cannot_confirm, AI_DISCOVERY_ONLY_REASON)) {
    return `AI 新闻 0 条；当前无可展示文章。仅公开页面发现，内容完整性无法确认（${AI_DISCOVERY_ONLY_REASON}）。`;
  }
  return "AI 新闻 0 条；当前无可展示文章（READY_EMPTY）。";
}

function financeEmptyMessage(finance: Record<string, unknown>): string {
  const count = assessedCount(finance.item_count);
  const raw = assessedCount(finance.raw_item_count);
  const captured = typeof raw === "number" && raw > 0 ? `原始抓取 ${raw} 条` : "";
  if (typeof count !== "number") {
    return ["外部财经来源待核，可展示条数未知", captured].filter(Boolean).join("；") + "。";
  }
  if (count > 0) return `外部财经已核验 ${count} 条，当前概览未生成。`;

  const reasons = [
    hasReasonCode(finance.cannot_confirm, "EXTERNAL_FINANCE_ITEM_STALE") ? "部分条目超过时效" : "",
    hasReasonCode(finance.cannot_confirm, "EXTERNAL_FINANCE_ORIGINAL_URL_UNRESOLVED")
      || hasReasonCode(finance.cannot_confirm, "ORIGINAL_URL_INCOMPLETE") ? "部分条目未确认原文链接" : "",
  ];
  return ["外部财经可展示 0 条", captured, ...reasons].filter(Boolean).join("；") + "。";
}

function assessedCount(value: unknown): ResearchCountPresentation {
  return typeof value === "number" && Number.isFinite(value) && Number.isInteger(value) && value >= 0
    ? value
    : "未评估";
}

function ocrStatusText(ocr: Record<string, unknown>): string {
  const status = String(ocr.status ?? "").trim().toUpperCase();
  const labels: Record<string, string> = {
    READY: "已完成",
    READY_EMPTY: "暂无 PDF",
    PARTIAL: "部分完成",
    PENDING: "待处理",
    FAILED: "失败",
    INCOMPLETE: "未完成",
    NOT_ASSESSED: "未评估",
    NOT_MATERIALIZED: "未生成",
    CANNOT_CONFIRM: "无法确认",
    UNKNOWN: "未知",
  };
  const statusLabel = labels[status] ?? status;
  if (["NOT_ASSESSED", "NOT_MATERIALIZED", "CANNOT_CONFIRM", "UNKNOWN"].includes(status)) {
    return statusLabel;
  }
  const countPairs: Array<[string, unknown]> = [
    ["完成", ocr.completed_count ?? ocr.done_count],
    ["部分", ocr.partial_count],
    ["失败", ocr.failed_count],
    ["待处理", ocr.pending_count],
  ];
  const counts = countPairs
    .filter(([, value]) => Number.isInteger(value) && Number(value) >= 0)
    .map(([label, value]) => `${label}${num(value)}`)
    .join(" · ");
  if (counts) return statusLabel ? `${statusLabel} · ${counts}` : counts;
  return statusLabel || "未评估";
}

/** Convert one lane payload and its existing derived counts into a reactive consumer-friendly shape. */
export function researchStatusPresentation(
  payload: ResearchLane,
  counts: Pick<
    ResearchStatusPresentation,
    "wechatArticleCount" | "machineCardCount" | "confirmedStockClueCount" | "stockMainlineLength" | "stockTimelineLength"
  >,
): ResearchStatusPresentation {
  const quality = statusRecord(payload.research_quality_summary);
  const zsxq = statusRecord(payload.zsxq_hourly);
  const ai = statusRecord(payload.ai_news);
  const finance = statusRecord(payload.external_finance);
  const ocr = statusRecord(payload.ocr_ingestion);
  const hourly = statusRecord(payload.hourly_research);

  return {
    newItemCount: assessedCount(quality.new_item_count),
    zsxqTopicCount: text(zsxq.status).toUpperCase() === "LIVE_HOURLY"
      ? groupZsxqRows(Array.isArray(zsxq.items) ? zsxq.items as Array<Record<string, unknown>> : []).length
      : assessedCount(zsxq.topic_count ?? zsxq.zsxq_topic_count_0800_0900),
    ...(text(zsxq.status).toUpperCase() === "LIVE_HOURLY"
      ? { zsxqEvidenceRowCount: Array.isArray(zsxq.items) ? zsxq.items.length : "未评估" }
      : {}),
    ocr: ocrStatusText(ocr),
    externalFinanceCount: assessedCount(finance.item_count),
    externalFinanceRawCount: assessedCount(finance.raw_item_count),
    aiNewsCount: assessedCount(ai.item_count),
    wechatArticleCount: counts.wechatArticleCount,
    machineCardCount: counts.machineCardCount,
    confirmedStockClueCount: counts.confirmedStockClueCount,
    stockMainlineLength: counts.stockMainlineLength,
    stockTimelineLength: counts.stockTimelineLength,
    keyMessagesCount: keyMessagesNotMaterialized(payload)
      ? "未生成"
      : Array.isArray(payload.key_investment_messages)
        ? payload.key_investment_messages.length
        : "未评估",
    hourlySlotCount: assessedCount(hourly.slot_count),
  };
}

const LABELS: Record<string, string> = {
  L3_STRONG: "L3 强证据",
  L2_MEDIUM: "增强证据",
  L1_WEAK: "L1 弱证据",
  RESEARCH_ONLY: "只读研究",
  RESEARCH_FORMAL_OVERLAY: "正式池解释",
  RESEARCH_ONLY_OBSERVE: "研究观察",
  RESEARCH_EVIDENCE_REJECTED: "弱证据拒绝",
  FORMAL_OVERLAY_OK: "正式覆盖",
  OBSERVE_ONLY: "仅观察",
  REJECT_WEAK_EVIDENCE: "弱证据拒绝",
  fresh_24h: "24小时新鲜",
  stored: "历史留存",
  NONREPORT_EXISTING_ENTITY: "关联的非研报实体",
};

export function deskText(value: unknown): string {
  return LABELS[text(value)] ?? (text(value) || "-");
}

export function chipList(row: Record<string, unknown>): Array<string> {
  const chips: Array<string> = [];
  const ev = text(row.evidence_level);
  if (ev) chips.push(deskText(ev));
  const evCount = num(row.evidence_count);
  if (evCount > 0) chips.push(`证据 ${evCount}`);
  const score = num(row.research_score);
  if (score > 0) chips.push(`分数 ${score}`);
  const themes = row.themes;
  if (Array.isArray(themes)) chips.push(...(themes as Array<unknown>).slice(0, 3).map((t) => text(t)));
  return chips.slice(0, 6);
}

export function stockTitle(row: Record<string, unknown>): string {
  return [text(row.stock_name || row.name), text(row.stock_code || row.code)].filter(Boolean).join(" ");
}

export type LaneRow = Record<string, unknown> & { _timeline?: Array<Record<string, unknown>> };

/** Group stock_research_timeline by stock_code, merging duplicate same-source events. */
export function timelineByStock(
  stockTimeline: Array<Record<string, unknown>>,
): Map<string, Array<Record<string, unknown>>> {
  const groups = new Map<string, Array<Record<string, unknown>>>();
  for (const event of stockTimeline) {
    const code = text(event.stock_code || event.code);
    if (!code) continue;
    const list = groups.get(code) ?? [];
    list.push(event);
    groups.set(code, list);
  }
  return groups;
}

/** Compact stock timeline events: merge duplicates by (stock, source title, url, source). */
export function compactTimeline(rows: Array<Record<string, unknown>>): Array<Record<string, unknown>> {
  const merged = new Map<string, Record<string, unknown>>();
  for (const event of rows) {
    const key = [
      text(event.stock_code || event.code),
      text(event.source_title || event.title),
      text(event.url || event.source_url),
      text(event.source_name || event.source_type),
      text(event.claim_type || event.evidence_level),
    ].join("|").toLowerCase();
    if (!key) continue;
    const existing = merged.get(key);
    if (!existing) {
      merged.set(key, { ...event, duplicate_evidence_count: 1 });
      continue;
    }
    existing.duplicate_evidence_count = (num(existing.duplicate_evidence_count) || 0) + 1;
    if (text(event.evidence_sentence).length > text(existing.evidence_sentence).length) {
      existing.evidence_sentence = event.evidence_sentence;
    }
  }
  return Array.from(merged.values());
}

export interface ResearchState {
  payload: Ref<ResearchLane | null>;
  stockDaily: ComputedRef<Array<Record<string, unknown>>>;
  stockTimeline: ComputedRef<Array<Record<string, unknown>>>;
  quality: ComputedRef<Record<string, unknown>>;
  morning: ComputedRef<Record<string, unknown>>;
  workbench: ComputedRef<Record<string, unknown>>;
  zsxq: ComputedRef<Record<string, unknown>>;
  ai: ComputedRef<Record<string, unknown>>;
  finance: ComputedRef<Record<string, unknown>>;
  gaps: ComputedRef<Array<unknown>>;
  stockMainline: ComputedRef<Array<LaneRow>>;
  sourceEntities: ComputedRef<Array<LaneRow>>;
  titleSubjects: ComputedRef<Array<Record<string, unknown>>>;
  feedCards: ComputedRef<Array<Record<string, unknown>>>;
  feedEmptyMessage: ComputedRef<string>;
  sourceColumns: ComputedRef<Array<{ name: string; rows: Array<Record<string, unknown>>; emptyMessage?: string }>>;
  timelineRows: ComputedRef<Array<Record<string, unknown>>>;
  cannotItems: ComputedRef<Array<string>>;
}

/** Compare equivalent securities without stripping their market identity. */
function stockIdentity(codeValue: unknown, marketValue?: unknown): string {
  const code = text(codeValue).toUpperCase();
  const market = text(marketValue).toUpperCase();
  const suffix = /^(\d+)\.(SH|SZ|BJ|HK)$/.exec(code);
  if (suffix) return `${suffix[2]}:${suffix[1]}`;
  const prefix = /^(SH|SZ|BJ|HK)\.(\d+)$/.exec(code);
  if (prefix) return `${prefix[1]}:${prefix[2]}`;
  if (market && !["A", "A_SHARE", "CN"].includes(market)) return `${market}:${code}`;
  if (/^\d{6}$/.test(code)) {
    if (/^6/.test(code)) return `SH:${code}`;
    if (/^[03]/.test(code)) return `SZ:${code}`;
    if (/^[48]|^92/.test(code)) return `BJ:${code}`;
  }
  return code;
}

function projectZsxqSourceRows(rows: Array<Record<string, unknown>>): Array<Record<string, unknown>> {
  return groupZsxqRows(rows).map((group) => {
    const first = group[0];
    return {
      ...first,
      title: text(first.title || first.source_title),
      stock_code: "",
      stock_name: "",
      entity_role: "",
      associated_stock_entities: group.map((row, index) => ({
        ...row,
        stock_code: text(row.stock_code),
        stock_name: text(row.stock_name),
        entity_role: text(row.entity_role),
        evidence_row_key: feedCardKey(row, index),
      })),
      kind: "zsxq",
      source: "zsxq",
    };
  });
}

export function useResearchState(
  payload: Ref<ResearchLane | null>,
  feedFilter: Ref<string>,
  stockClues?: Ref<StockCluesPayload | null>,
): ResearchState {
  const stockDaily = computed(() => (payload.value?.stock_research_daily ?? []) as Array<Record<string, unknown>>);
  const stockTimeline = computed(() => (payload.value?.stock_research_timeline ?? []) as Array<Record<string, unknown>>);
  const quality = computed(() => {
    const current = payload.value;
    const summary = statusRecord(current?.research_quality_summary);
    const sourceCounts = statusRecord(summary.source_counts);
    const sourceValues = Object.values(sourceCounts);
    const sourceRecordCount = sourceValues.length > 0
      && sourceValues.every((value) => Number.isSafeInteger(value) && Number(value) >= 0)
      ? sourceValues.reduce<number>((total, value) => total + Number(value), 0)
      : undefined;
    const timelineCount = Array.isArray(current?.stock_research_timeline)
      ? current.stock_research_timeline.length
      : undefined;
    const dailyCount = Array.isArray(current?.stock_research_daily)
      ? current.stock_research_daily.length
      : undefined;
    const quarantinedCount = Array.isArray(current?.stock_pool_quarantined)
      ? current.stock_pool_quarantined.length
      : undefined;

    return {
      ...summary,
      source_record_count: Number.isSafeInteger(summary.source_record_count)
        ? summary.source_record_count
        : sourceRecordCount,
      stock_evidence_count: Number.isSafeInteger(summary.stock_evidence_count)
        ? summary.stock_evidence_count
        : timelineCount,
      stock_daily_count: Number.isSafeInteger(summary.stock_daily_count)
        ? summary.stock_daily_count
        : dailyCount,
      quarantined_count: quarantinedCount,
    };
  });
  const morning = computed(() => payload.value?.morning_news ?? {});
  const workbench = computed(() => payload.value?.news_workbench ?? {});
  const zsxq = computed(() => payload.value?.zsxq_hourly ?? {});
  const zsxqSourceRows = computed(() => projectZsxqSourceRows(Array.isArray(zsxq.value.items)
    ? zsxq.value.items as Array<Record<string, unknown>>
    : []));
  const ai = computed(() => payload.value?.ai_news ?? {});
  const finance = computed(() => payload.value?.external_finance ?? {});
  const gaps = computed(() => (payload.value?.cannot_confirm ?? []) as Array<unknown>);
  const sourceEntities = computed<Array<LaneRow>>(() =>
    stockDaily.value.filter((row) => row.report_subject_eligible !== true),
  );
  const titleSubjects = computed(() => (payload.value?.report_title_subjects ?? []) as Array<Record<string, unknown>>);

  const stockMainline = computed<Array<LaneRow>>(() => {
    const byStock = timelineByStock(stockTimeline.value);
    const existing: Array<LaneRow> = stockDaily.value
      .filter((row) => row.report_subject_eligible === true)
      .slice(0, 8)
      .map((row) => ({
        ...row,
        _timeline: compactTimeline(byStock.get(text(row.stock_code || row.code)) ?? []).slice(0, 3),
      }));
    const existingCodes = new Set(existing.map((row) => stockIdentity(row.stock_code || row.code, row.market)).filter(Boolean));
    // Append confirmed machine-report clues after the untouched lane rows. The
    // original lane order and data stay authoritative; a code already shown in
    // the lane is not duplicated as a second card.
    const cluePayload = stockClues?.value;
    const dateBoundClues = cluePayload && cluePayload.research_date === payload.value?.research_date
      ? cluePayload.items
      : [];
    const clueRows: Array<LaneRow> = (dateBoundClues ?? [])
      .filter((item) => item.document_count >= 1 && !existingCodes.has(stockIdentity(item.ts_code)))
      .slice()
      .sort((left, right) => right.document_count - left.document_count || left.ts_code.localeCompare(right.ts_code))
      .map((item) => ({
        stock_code: item.ts_code,
        stock_name: item.name || "名称 CANNOT_CONFIRM",
        source: "MACHINE_CLUE",
        document_count: item.document_count,
        link_probability: item.link_probability,
        document_titles: item.document_titles,
        _timeline: [],
      }));
    return [...existing, ...clueRows];
  });

  const feedCards = computed(() => {
    const articles = (morning.value.articles ?? []) as Array<Record<string, unknown>>;
    const actionRows = (workbench.value.action_rows ?? []) as Array<Record<string, unknown>>;
    const aiItems = Array.isArray(ai.value.items) ? (ai.value.items as Array<Record<string, unknown>>) : [];
    const financeOverview = Array.isArray(finance.value.overview)
      ? (finance.value.overview as Array<Record<string, unknown>>)
      : [];
    const ocr = statusRecord(payload.value?.ocr_ingestion);
    const pdfItems = Array.isArray(ocr.items) ? (ocr.items as Array<Record<string, unknown>>) : [];
    const keyMessages = Array.isArray(payload.value?.key_investment_messages)
      ? (payload.value.key_investment_messages as Array<Record<string, unknown>>)
      : [];
    const cards: Array<Record<string, unknown>> = [];
    for (const row of articles) cards.push({ ...row, kind: "article", feed_source: "morning" });
    for (const row of actionRows) cards.push({ ...row, kind: "workbench", source: "workbench" });
    for (const row of aiItems) cards.push({ ...row, kind: "ai", source: "ai" });
    for (const row of financeOverview) cards.push({ ...row, kind: "finance", source: "finance" });
    cards.push(...zsxqSourceRows.value);
    for (const row of pdfItems) {
      const source = statusRecord(row.source);
      cards.push({
        ...row,
        kind: "pdf",
        source: "pdf",
        pdf_source: source,
        title: text(source.original_filename || source.topic_title),
        topic_title: text(source.topic_title),
        group_name: text(source.group_name),
        source_topic_published_at: source.source_topic_published_at,
        fetched_at: row.downloaded_at,
        research_date: row.research_date || payload.value?.research_date,
      });
    }
    for (const row of keyMessages) cards.push({ ...row, kind: "key", source: "key" });
    const byFilter: Record<string, Array<Record<string, unknown>>> = {
      latest: cards,
      morning: cards.filter((c) => c.kind === "article"),
      stock: cards.filter((c) => text(c.stock_code || c.stock_name)
        || (Array.isArray(c.associated_stock_entities) && c.associated_stock_entities.length > 0)),
      zsxq: cards.filter((c) => c.source === "zsxq" || c.kind === "pdf"),
      finance: cards.filter((c) => c.source === "finance"),
      ai: cards.filter((c) => c.source === "ai"),
      key: cards.filter((c) => c.source === "key"),
    };
    const selected = byFilter[feedFilter.value] ?? cards;
    return feedFilter.value === "latest"
      ? sortFeedCardsByFetchedAt(selected)
      : selected;
  });

  const feedEmptyMessage = computed(() => {
    if (feedCards.value.length === 0 && feedFilter.value === "ai") {
      return aiReadyEmptyMessage(ai.value) || "当前情报日无 feed 条目。";
    }
    if (feedCards.value.length === 0 && feedFilter.value === "finance") {
      return financeEmptyMessage(finance.value);
    }
    if (feedCards.value.length === 0 && feedFilter.value === "key" && payload.value && keyMessagesNotMaterialized(payload.value)) {
      return `重点消息未生成（${KEY_MESSAGES_NOT_MATERIALIZED_REASON}）。`;
    }
    return "当前情报日无 feed 条目。";
  });

  const sourceColumns = computed(() => {
    const aiItems = Array.isArray(ai.value.items) ? ai.value.items as Array<Record<string, unknown>> : [];
    const zsxqIsAlreadyShown = feedCards.value.some((card) => card.kind === "zsxq");
    const columns: Array<{ name: string; rows: Array<Record<string, unknown>>; emptyMessage?: string }> = [
      ...(!zsxqIsAlreadyShown ? [{ name: "知识星球", rows: zsxqSourceRows.value.slice(0, 8) }] : []),
      { name: "外部财经", rows: (Array.isArray(finance.value.overview) ? finance.value.overview as Array<Record<string, unknown>> : []).slice(0, 8), emptyMessage: financeEmptyMessage(finance.value) },
      { name: "AI新闻", rows: aiItems.slice(0, 8), emptyMessage: aiReadyEmptyMessage(ai.value) },
    ];
    const morningArticles = (morning.value.articles ?? []) as Array<Record<string, unknown>>;
    if (morningArticles.length) columns.push({ name: "早盘新闻", rows: morningArticles.slice(0, 8) });
    return columns;
  });

  const timelineRows = computed<Array<Record<string, unknown>>>(() =>
    compactTimeline(stockTimeline.value).slice(0, 30).map((row) => ({
      ...row,
      _time: text(row.event_time).slice(11, 16),
    })),
  );

  const cannotItems = computed(() => gaps.value.map((item) => {
    if (typeof item === "string") return item;
    const rec = item as Record<string, unknown>;
    return text(rec.description || rec.reason || item);
  }));

  return {
    payload, stockDaily, stockTimeline, quality, morning, workbench, zsxq, ai, finance, gaps,
    stockMainline, sourceEntities, titleSubjects, feedCards, feedEmptyMessage, sourceColumns, timelineRows, cannotItems,
  };
}

export const researchPublicationKey: InjectionKey<ComputedRef<string | null | undefined>> = Symbol("researchPublication");

export interface MachineCardsState {
  machineCards: Ref<MachineCardsPayload | null>;
  machineCardsLoading: Ref<boolean>;
  machineCardsError: Ref<string>;
  machineCardItems: ComputedRef<MachineCardsPayload["items"]>;
}

/** Independent read-only loader; a NOT_MATERIALIZED lane must not hide machine cards. */
export function useMachineCards(
  researchDate: WatchSource<string>, publicationId: WatchSource<string | null | undefined> = () => undefined,
): MachineCardsState {
  const machineCards = ref<MachineCardsPayload | null>(null);
  const machineCardsLoading = ref(false);
  const machineCardsError = ref("");
  let requestVersion = 0;

  watch([researchDate, publicationId], async ([selected, pin], _, onCleanup) => {
    const version = ++requestVersion;
    const request = new AbortController();
    onCleanup(() => request.abort());
    machineCards.value = null;
    machineCardsError.value = "";
    if (!selected) {
      machineCardsLoading.value = false;
      return;
    }
    machineCardsLoading.value = true;
    const timeout = setTimeout(() => request.abort(), 10_000);
    try {
      const result = await fetchMachineCards(selected, pin, request.signal);
      if (version === requestVersion) machineCards.value = result;
    } catch (reason) {
      if (version === requestVersion) {
        machineCardsError.value = request.signal.aborted ? "机器研报卡片读取超时。" :
          reason instanceof Error ? reason.message : "机器研报卡片读取失败。";
      }
    } finally {
      clearTimeout(timeout);
      if (version === requestVersion) machineCardsLoading.value = false;
    }
  }, { immediate: true });

  const machineCardItems = computed(() => machineCards.value?.items ?? []);
  return { machineCards, machineCardsLoading, machineCardsError, machineCardItems };
}

export interface StockCluesState {
  stockClues: Ref<StockCluesPayload | null>;
  stockCluesLoading: Ref<boolean>;
  stockCluesError: Ref<string>;
}

/** Independent read-only clue loader; no machine-card payload is required to render it. */
export function useStockClues(
  researchDate: WatchSource<string>, publicationId: WatchSource<string | null | undefined> = () => undefined,
): StockCluesState {
  const stockClues = ref<StockCluesPayload | null>(null);
  const stockCluesLoading = ref(false);
  const stockCluesError = ref("");
  let requestVersion = 0;

  watch([researchDate, publicationId], async ([selected, pin], _, onCleanup) => {
    const version = ++requestVersion;
    const request = new AbortController();
    onCleanup(() => request.abort());
    stockClues.value = null;
    stockCluesError.value = "";
    if (!selected) {
      stockCluesLoading.value = false;
      return;
    }
    stockCluesLoading.value = true;
    const timeout = setTimeout(() => request.abort(), 10_000);
    try {
      const result = await fetchStockClues(selected, 50, pin, request.signal);
      if (version === requestVersion) stockClues.value = result;
    } catch (reason) {
      if (version === requestVersion) {
        stockCluesError.value = request.signal.aborted ? "研报股票线索读取超时。" :
          reason instanceof Error ? reason.message : "研报股票线索读取失败。";
      }
    } finally {
      clearTimeout(timeout);
      if (version === requestVersion) stockCluesLoading.value = false;
    }
  }, { immediate: true });

  return { stockClues, stockCluesLoading, stockCluesError };
}
