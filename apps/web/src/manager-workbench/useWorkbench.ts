import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { ApiError, createWorkbenchApi } from "./api";
import { researchCutoff } from "./display";
import type { PublicationPin } from "../api/publicationPin";
import type { DayQuery, WorkbenchApi } from "./api";
import type {
  DayData, Decision, Envelope, HistoryData, JobRecord, Lane, Phase,
  ReviewSummary, StockDecision, StockDetails, RecommendationLane, USMappingCatalogData, USMappingCatalogRelation,
  USMappingCompactStock, USMappingDiagnosticsData, USMappingProjection
} from "./types";
import { isValidDate, parseWorkbenchRoute, routeSearch } from "./route";
import type { WorkbenchRoute } from "./route";

export type Panel = "stocks" | "announcements" | "detail" | "progress" | "history" | "reviews" | "catalog";
type APIData<T> = Envelope<T> | null;

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const detail = Array.isArray(error.gaps) ? error.gaps
      .map(x => typeof x === "string" ? x : (x && typeof x === "object" && "code" in x ? String(x.code) : ""))
      .filter(Boolean).join("；") : "";
    return "接口 " + (error.status || "网络") + "：" + error.message + (detail ? " · " + detail : "");
  }
  return error instanceof Error ? error.message : "未知错误";
}
function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}
function keyForQuery(q: DayQuery): string {
  return JSON.stringify([q.date, q.phase || "", q.run_id || "", q.offset || 0, q.limit || 50,
    q.decision || "", q.lane || "", q.projection || "", q.q || ""]);
}
export function useWorkbench(api: WorkbenchApi = createWorkbenchApi()) {
  const route = ref<WorkbenchRoute>(parseWorkbenchRoute(window.location.search));
  const panel = ref<Panel>("stocks");
  const viewPublicationId = ref<PublicationPin>();
  const viewNativePublicationId = ref<PublicationPin>();
  const viewPublicationReady = ref(false);
  let defaultDateController: AbortController | null = null;
  let captureController: AbortController | null = null;
  let capture: Promise<PublicationPin> | null = null;
  let sawComposite = false;

  function resetPublication(): void {
    captureController?.abort();
    captureController = null;
    capture = null;
    viewPublicationReady.value = false;
  }
  async function viewPin(signal: AbortSignal): Promise<PublicationPin> {
    if (!isValidDate(route.value.date)) throw new ApiError("目标交易日尚未确认", 422);
    if (capture === null) {
      const controller = new AbortController();
      captureController = controller;
      const { date, runId, phase } = route.value;
      capture = api.getViewPins(date, runId || "", controller.signal, phase).then(({ pin, nativePin }) => {
        if (controller.signal.aborted) throw new DOMException("发布版本读取已取消", "AbortError");
        if (pin === undefined && sawComposite) pin = null;
        sawComposite = sawComposite || pin !== undefined;
        viewPublicationId.value = pin;
        viewNativePublicationId.value = nativePin === undefined && sawComposite ? null : nativePin;
        viewPublicationReady.value = true;
        return pin;
      }, (error) => {
        if (!controller.signal.aborted) {
          viewPublicationId.value = null;
          viewNativePublicationId.value = null;
          viewPublicationReady.value = true;
        }
        throw error;
      });
    }
    const pin = await capture;
    if (signal.aborted) throw new DOMException("页面读取已取消", "AbortError");
    return pin;
  }
  async function nativeViewPin(signal: AbortSignal): Promise<PublicationPin> {
    await viewPin(signal);
    return viewNativePublicationId.value;
  }
  const singleDayVersion = ref<{
    run_id: string; phase: Phase; cutoff: string | null; sourceSession: string | null;
  } | null>(null);
  const singleDayVersionLoading = ref(false);
  const singleDayVersionError = ref("");
  const usMappingDiagnostics = ref<APIData<USMappingDiagnosticsData>>(null);
  const usMappingDiagnosticsSymbol = ref("");
  const usMappingDiagnosticsLoading = ref(false);
  const usMappingDiagnosticsError = ref("");
  const usMappingDiagnosticsOffset = ref(0);
  const decisionFilter = ref<Decision | "">("");
  const laneFilter = ref<RecommendationLane>('US_MAPPING');
  const usMappingProjection = ref<USMappingProjection>("focus");
  const usMappingRunPin = ref("");
  const laneViews: Partial<Record<RecommendationLane, { offset: number; decision: Decision | ''; search: string }>> = {};
  const searchDraft = ref("");
  const search = ref("");
  const offset = ref(0);
  const limit = 50;
  const day = ref<APIData<DayData>>(null);
  const lastSuccessfulKey = ref("");
  const dayLoading = ref(false);
  const dayError = ref("");
  const stale = ref(false);
  const detailSymbol = ref("");
  const detail = ref<APIData<StockDetails>>(null);
  const detailLoading = ref(false);
  const detailError = ref("");
  const history = ref<APIData<HistoryData>>(null);
  const historyLoading = ref(false);
  const historyError = ref("");
  const review = ref<APIData<ReviewSummary>>(null);
  const reviewLoading = ref(false);
  const reviewError = ref("");
  const catalogResearchUse = ref("");
  const catalogQueryDraft = ref("");
  const catalogQuery = ref("");
  const catalogOffset = ref(0);
  const catalogLimit = 25;
  const catalog = ref<APIData<USMappingCatalogData>>(null);
  const catalogLoading = ref(false);
  const catalogError = ref("");
  const catalogRelationDetails = ref<Record<string, {
    loading: boolean; error: string; data: USMappingCatalogRelation | null;
  }>>({});
  const job = ref<APIData<JobRecord>>(null);
  const jobId = ref("");
  const jobLoading = ref(false);
  const jobError = ref("");
  const operationLoading = ref(false);
  const runPhase = ref<"MANUAL" | "RETROSPECTIVE">("MANUAL");

  const stocks = computed<StockDecision[]>(() => day.value?.data?.stocks || []);
  const snapshot = computed(() => day.value?.data?.snapshot || null);
  const counts = computed(() => day.value?.data?.counts || null);
  const pagination = computed(() => day.value?.data?.pagination || null);
  const versions = computed(() => day.value?.data?.versions || []);
  const lanes = computed(() => snapshot.value?.lanes || []);
  const selectedRunId = computed(() => snapshot.value?.run_id || route.value.runId || "");
  const selectedDate = computed(() => snapshot.value?.context.target_date || route.value.date);
  const hasStale = computed(() => stale.value && !!day.value);
  const readMode = computed(() => route.value.runId ? "固定 run_id"
    : laneFilter.value === "US_MAPPING" && usMappingRunPin.value ? "同 run_id 续读"
      : route.value.phase ? "按阶段读最新保存版" : "目标日最新保存版");
  const valid = computed(() => route.value.error === null && isValidDate(route.value.date));

  let daySeq = 0, detailSeq = 0, historySeq = 0, reviewSeq = 0, catalogSeq = 0, jobSeq = 0, operationSeq = 0;
  let lastSuccessfulPageContext = "";
  let usMappingDiagnosticsSeq = 0;
  let dayAbort: AbortController | null = null;
  let detailAbort: AbortController | null = null;
  let historyAbort: AbortController | null = null;
  let reviewAbort: AbortController | null = null;
  let catalogAbort: AbortController | null = null;
  const catalogRelationAborts = new Map<string, AbortController>();
  let jobAbort: AbortController | null = null;
  let usMappingDiagnosticsAbort: AbortController | null = null;
  let jobTimer: ReturnType<typeof setTimeout> | null = null;

  function stopJobReads(): void {
    jobSeq++;
    jobAbort?.abort();
    if (jobTimer !== null) clearTimeout(jobTimer);
    jobTimer = null;
    jobLoading.value = false;
  }
  function clearUSMappingDiagnostics(): void {
    usMappingDiagnosticsSeq++;
    usMappingDiagnosticsAbort?.abort();
    usMappingDiagnosticsAbort = null;
    usMappingDiagnostics.value = null;
    usMappingDiagnosticsSymbol.value = "";
    usMappingDiagnosticsLoading.value = false;
    usMappingDiagnosticsError.value = "";
    usMappingDiagnosticsOffset.value = 0;
  }
  function abortAll(): void {
    defaultDateController?.abort();
    defaultDateController = null;
    resetPublication();
    daySeq++; detailSeq++; historySeq++; reviewSeq++; catalogSeq++;
    dayAbort?.abort(); detailAbort?.abort(); historyAbort?.abort(); reviewAbort?.abort(); catalogAbort?.abort();
    clearUSMappingDiagnostics();
    catalogLoading.value = false;
    clearCatalogRelationDetails();
    stopJobReads();
  }
  function resetPage(): void {
    operationSeq++;
    operationLoading.value = false;
    abortAll();
    singleDayVersion.value = null; singleDayVersionLoading.value = false; singleDayVersionError.value = "";
    day.value = null; dayLoading.value = false; dayError.value = ""; stale.value = false;
    lastSuccessfulKey.value = "";
    lastSuccessfulPageContext = "";
    detail.value = null; detailSymbol.value = ""; detailError.value = ""; detailLoading.value = false;
    history.value = null; historyError.value = ""; historyLoading.value = false;
    review.value = null; reviewError.value = ""; reviewLoading.value = false;
    job.value = null; jobId.value = ""; jobError.value = "";
    panel.value = "stocks"; offset.value = 0; search.value = ""; searchDraft.value = "";
    decisionFilter.value = ""; laneFilter.value = 'US_MAPPING';
    usMappingProjection.value = "focus"; usMappingRunPin.value = "";
    delete laneViews.US_MAPPING; delete laneViews.OVERSOLD;
  }
  function navigate(next: WorkbenchRoute, replace = false): void {
    resetPage();
    route.value = next;
    const previous = new URLSearchParams(window.location.search);
    ["offset", "limit", "decision", "lane", "q"].forEach(key => previous.delete(key));
    const url = window.location.pathname + routeSearch(next, previous.toString()) + window.location.hash;
    if (replace) window.history.replaceState(null, "", url);
    else window.history.pushState(null, "", url);
    if (!next.error) void loadDay();
  }
  function selectDate(date: string): void {
    if (!isValidDate(date) || date === route.value.date) return;
    navigate(parseWorkbenchRoute("?date=" + encodeURIComponent(date)));
  }
  function changeVersion(phase: Phase | "", runId = ""): void {
    navigate({ date: route.value.date, phase, runId, error: null });
  }
  async function loadRoute(): Promise<void> {
    const pending = route.value;
    if (pending.error) return;
    if (isValidDate(pending.date)) {
      void loadDay();
      return;
    }
    const controller = new AbortController();
    defaultDateController?.abort();
    defaultDateController = controller;
    dayLoading.value = true;
    dayError.value = "";
    try {
      const { date, pin, nativePin } = await api.getDefaultDate(controller.signal, pending.phase);
      if (controller.signal.aborted || route.value !== pending) return;
      if (!pending.runId) {
        const boundPin = pin === undefined && sawComposite ? null : pin;
        sawComposite = sawComposite || boundPin !== undefined;
        viewPublicationId.value = boundPin;
        viewNativePublicationId.value = nativePin === undefined && sawComposite ? null : nativePin;
        viewPublicationReady.value = true;
        capture = Promise.resolve(boundPin);
      }
      route.value = { ...pending, date };
      void loadDay();
    } catch (error) {
      if (!controller.signal.aborted && route.value === pending && !isAbort(error)) {
        dayError.value = errorMessage(error);
      }
    } finally {
      if (defaultDateController === controller) {
        defaultDateController = null;
        if (!valid.value) dayLoading.value = false;
      }
    }
  }
  function onPopState(): void {
    resetPage();
    route.value = parseWorkbenchRoute(window.location.search);
    void loadRoute();
  }
  function dayQuery(): DayQuery {
    const runId = route.value.runId || (laneFilter.value === "US_MAPPING" ? usMappingRunPin.value : "");
    return { date: route.value.date, phase: route.value.phase, run_id: runId || undefined,
      offset: offset.value, limit, decision: decisionFilter.value,
      lane: laneFilter.value, projection: laneFilter.value === "US_MAPPING" ? usMappingProjection.value : undefined,
      q: search.value };
  }
  // Discovery only: never replace the selected run with another version's rows.
  async function findSingleDayVersion(response: Envelope<DayData>, query: DayQuery,
    seq: number, signal: AbortSignal, pin: PublicationPin): Promise<void> {
    singleDayVersion.value = null; singleDayVersionError.value = "";
    if (query.lane !== "US_MAPPING" || !response.data?.snapshot || response.data.us_mapping_selection
      || response.data.us_mapping_summary?.factor_summary?.single_day_mapping) return;
    const candidates = (response.data.versions || [])
      .filter(version => version.run_id !== response.data?.snapshot?.run_id
        && (!version.target_date || version.target_date === query.date))
      .sort((a, b) => Number(b.phase === "NEXT_DAY") - Number(a.phase === "NEXT_DAY"));
    singleDayVersionLoading.value = true;
    let failed = false;
    try {
      for (const version of candidates) {
        if (seq !== daySeq || signal.aborted) return;
        try {
          const versionPin = version.publication_id ?? pin;
          const candidate = await api.getRecommendations({ date: query.date, phase: version.phase,
            run_id: version.run_id, lane: "US_MAPPING", offset: 0, limit: 1 }, signal, versionPin);
          if (seq !== daySeq || signal.aborted) return;
          const snap = candidate.data?.snapshot;
          const summary = candidate.data?.us_mapping_summary?.factor_summary?.single_day_mapping;
          if (snap?.context.target_date !== query.date || snap.run_id !== version.run_id
            || snap.context.phase !== version.phase) { failed = true; continue; }
          if (!summary || summary.target_date !== query.date || !Array.isArray(summary.rows)) continue;
          singleDayVersion.value = { run_id: snap.run_id, phase: snap.context.phase,
            cutoff: researchCutoff(snap.context), sourceSession: summary.source_session };
          return;
        } catch (error) {
          if (seq !== daySeq || signal.aborted || isAbort(error)) return;
          failed = true;
        }
      }
      singleDayVersionError.value = failed
        ? "部分同日保存版读取失败，单日映射版本仍待核；可从计划版本选择器重试。"
        : "同目标日暂未找到可读取的单日映射保存版。";
    } finally {
      if (seq === daySeq) singleDayVersionLoading.value = false;
    }
  }
  async function loadDay(preserve = false): Promise<void> {
    if (!valid.value) return;
    const query = dayQuery(); const key = keyForQuery(query);
    const pageContext = keyForQuery({ ...query, offset: 0 });
    const previousRunId = snapshot.value?.run_id;
    const samePinnedPageContext = Boolean(query.run_id && query.run_id === previousRunId
      && lastSuccessfulPageContext === pageContext);
    let old = preserve && (lastSuccessfulKey.value === key || samePinnedPageContext) ? day.value : null;
    const previouslyShownPin = viewPublicationId.value;
    const seq = ++daySeq;
    dayAbort?.abort(); const ctrl = new AbortController(); dayAbort = ctrl;
    if (!old) day.value = null;
    clearUSMappingDiagnostics();
    singleDayVersion.value = null; singleDayVersionLoading.value = false; singleDayVersionError.value = "";
    stale.value = false; dayLoading.value = true; dayError.value = "";
    try {
      const pin = await viewPin(ctrl.signal);
      if (pin !== previouslyShownPin) { old = null; day.value = null; }
      const response = await api.getRecommendations(query, ctrl.signal, pin);
      if (seq !== daySeq || ctrl.signal.aborted) return;
      if (response.data?.snapshot) {
        const snap = response.data.snapshot;
        if (snap.context.target_date !== query.date ||
            (query.run_id && snap.run_id !== query.run_id) ||
            (query.phase && snap.context.phase !== query.phase) ||
            (response.data?.recommendation_projection && response.data.recommendation_projection.lane !== query.lane) ||
            (query.lane === "US_MAPPING" && response.data.us_mapping_selection?.projection
              && response.data.us_mapping_selection.projection !== (query.projection || "focus")
              && !(query.projection === "focus" && !response.data.us_mapping_selection.focus_counts
                && response.data.us_mapping_selection.projection === "catalogue"))) {
          throw new ApiError("API 返回的日期、阶段或版本与本次请求不一致", 502);
        }
      }
      if (previousRunId && previousRunId !== response.data?.snapshot?.run_id) {
        detailSeq++; reviewSeq++;
        detailAbort?.abort(); reviewAbort?.abort();
        detail.value = null; detailSymbol.value = ""; detailLoading.value = false; detailError.value = "";
        review.value = null; reviewLoading.value = false; reviewError.value = "";
      }
      day.value = response;
      void findSingleDayVersion(response, query, seq, ctrl.signal, pin);
      if (response.data?.snapshot) {
        lastSuccessfulKey.value = key;
        lastSuccessfulPageContext = pageContext;
      } else {
        lastSuccessfulKey.value = "";
        lastSuccessfulPageContext = "";
      }
    } catch (error) {
      if (seq !== daySeq || isAbort(error)) return;
      dayError.value = errorMessage(error);
      if (viewPublicationId.value !== previouslyShownPin) old = null;
      day.value = old;
      stale.value = !!old;
      if (old?.data?.pagination) offset.value = old.data.pagination.offset;
    } finally {
      if (seq === daySeq) dayLoading.value = false;
    }
  }
  function applyFilters(): void {
    offset.value = 0; search.value = searchDraft.value.trim();
    void loadDay();
  }
  function switchLane(lane: RecommendationLane): void {
    if (lane === laneFilter.value) return;
    laneViews[laneFilter.value] = { offset: offset.value, decision: decisionFilter.value, search: search.value };
    laneFilter.value = lane;
    const incompatibleUSMappingOffset = lane === "US_MAPPING" && usMappingProjection.value !== "focus";
    if (lane === "US_MAPPING") { usMappingProjection.value = "focus"; usMappingRunPin.value = ""; }
    const view = laneViews[lane]; offset.value = incompatibleUSMappingOffset ? 0 : view?.offset || 0;
    decisionFilter.value = view?.decision || ''; search.value = view?.search || ''; searchDraft.value = search.value;
    detailSeq++; detailAbort?.abort(); detail.value = null; detailLoading.value = false;
    panel.value = 'stocks'; void loadDay();
  }
  function setOffset(next: number): void {
    const maxTotal = pagination.value?.total ?? 0;
    if (dayLoading.value || !Number.isInteger(next) || next < 0 || next >= maxTotal || next === offset.value) return;
    if (laneFilter.value === "US_MAPPING" && !route.value.runId && !usMappingRunPin.value) {
      usMappingRunPin.value = selectedRunId.value;
    }
    offset.value = next;
    void loadDay(true);
  }
  function switchUSMappingProjection(projection: USMappingProjection): void {
    if (laneFilter.value !== "US_MAPPING" || projection === usMappingProjection.value) return;
    const selection = day.value?.data?.us_mapping_selection;
    if (!selection?.focus_counts || !selection.focus_policy) return;
    if (!route.value.runId) usMappingRunPin.value = selectedRunId.value;
    usMappingProjection.value = projection;
    offset.value = 0;
    detailSeq++; detailAbort?.abort(); detail.value = null; detailLoading.value = false; detailError.value = "";
    panel.value = "stocks";
    void loadDay();
  }
  function refreshDay(): void {
    if (laneFilter.value === "US_MAPPING" && !route.value.runId) usMappingRunPin.value = "";
    resetPublication();
    detailSeq++; historySeq++; reviewSeq++; catalogSeq++;
    detailAbort?.abort(); historyAbort?.abort(); reviewAbort?.abort(); catalogAbort?.abort();
    clearCatalogRelationDetails();
    detail.value = null; history.value = null; review.value = null; catalog.value = null;
    detailLoading.value = false; historyLoading.value = false; reviewLoading.value = false; catalogLoading.value = false;
    const reloaded = loadDay(true);
    if (panel.value === "history") void loadHistory();
    if (panel.value === "catalog") void loadCatalog();
    if (panel.value === "reviews") {
      void reloaded.then(() => {
        if (panel.value === "reviews" && !dayError.value) void loadReview();
      });
    }
  }
  function showPanel(next: Panel): void {
    panel.value = next;
    if (next !== "stocks") clearUSMappingDiagnostics();
    if (next === "history") void loadHistory();
    if (next === "reviews") void loadReview();
    if (next === "catalog") void loadCatalog();
    else clearCatalogRelationDetails();
  }
  async function loadCatalog(offset = catalogOffset.value): Promise<void> {
    if (!Number.isInteger(offset) || offset < 0) return;
    const query = catalogQuery.value.trim();
    const seq = ++catalogSeq;
    clearCatalogRelationDetails();
    catalogAbort?.abort(); const ctrl = new AbortController(); catalogAbort = ctrl;
    catalogOffset.value = offset; catalog.value = null; catalogError.value = ""; catalogLoading.value = true;
    try {
      const result = await api.getUsMappingCatalog(query, offset, catalogLimit, ctrl.signal, catalogResearchUse.value, await nativeViewPin(ctrl.signal));
      if (seq !== catalogSeq || ctrl.signal.aborted) return;
      if (!result.data || result.data.catalog_state !== "STRUCTURE_VALID_ONLY" ||
          result.data.query !== query || result.data.offset !== offset ||
          result.data.research_use !== catalogResearchUse.value ||
          result.data.safety?.RESEARCH_ONLY !== true || result.data.safety?.production_allowed !== false ||
          result.data.safety?.buy_gate_updated !== false || result.data.safety?.orders_sent !== false ||
          result.data.safety?.prediction_validation !== "UNTESTED" ||
          result.data.safety?.historical_PIT !== "NOT_VALIDATED") {
        throw new ApiError("美股映射资料库返回的来源或安全状态不一致", 502);
      }
      catalog.value = result;
    } catch (error) {
      if (seq === catalogSeq && !isAbort(error)) catalogError.value = errorMessage(error);
    } finally {
      if (seq === catalogSeq) catalogLoading.value = false;
    }
  }
  function clearCatalogRelationDetails(): void {
    for (const ctrl of catalogRelationAborts.values()) ctrl.abort();
    catalogRelationAborts.clear();
    catalogRelationDetails.value = {};
  }
  async function loadCatalogRelation(relation: USMappingCatalogRelation): Promise<void> {
    const rid = relation.relation_id;
    const base = catalog.value?.data;
    if (!base || !/^R[0-9]{3,4}$/.test(rid)) return;
    const seq = catalogSeq;
    catalogRelationAborts.get(rid)?.abort();
    const ctrl = new AbortController(); catalogRelationAborts.set(rid, ctrl);
    catalogRelationDetails.value[rid] = { loading: true, error: "", data: null };
    try {
      const result = await api.getUsMappingCatalog(rid, 0, 1, ctrl.signal, "", await nativeViewPin(ctrl.signal));
      if (seq !== catalogSeq || ctrl.signal.aborted || catalogRelationAborts.get(rid) !== ctrl) return;
      const data = result.data;
      const rows = data?.items.flatMap(item => item.relations) || [];
      const full = rows[0];
      if (!data || data.catalog_state !== "STRUCTURE_VALID_ONLY" || data.query !== rid ||
          data.catalog_integrity_sha256 !== base.catalog_integrity_sha256 ||
          data.review_source?.integrity_sha256 !== base.review_source?.integrity_sha256 ||
          data.total !== 1 || rows.length !== 1 || !full || full.relation_id !== rid ||
          full.hk_code !== relation.hk_code || full.us_symbol !== relation.us_symbol ||
          full.source_row !== relation.source_row || full.review_detail_level !== "FULL" ||
          full.fact_review_status !== "PENDING" || full.independent_verification !== "NOT_RUN" ||
          full.prediction_eligible !== false || full.prediction_validation !== "UNTESTED" ||
          full.historical_PIT !== "NOT_VALIDATED" || data.safety?.RESEARCH_ONLY !== true ||
          data.safety?.production_allowed !== false || data.safety?.buy_gate_updated !== false ||
          data.safety?.orders_sent !== false || data.safety?.prediction_validation !== "UNTESTED" ||
          data.safety?.historical_PIT !== "NOT_VALIDATED") {
        throw new ApiError("完整补证返回的关系身份、来源或安全状态不一致", 502);
      }
      catalogRelationDetails.value[rid] = { loading: false, error: "", data: full };
    } catch (error) {
      if (seq === catalogSeq && !ctrl.signal.aborted && catalogRelationAborts.get(rid) === ctrl) {
        catalogRelationDetails.value[rid] = { loading: false, error: errorMessage(error), data: null };
      }
    } finally {
      if (catalogRelationAborts.get(rid) === ctrl) catalogRelationAborts.delete(rid);
    }
  }
  function searchCatalog(): void {
    catalogQuery.value = catalogQueryDraft.value.trim();
    void loadCatalog(0);
  }
  function changeCatalogPage(direction: -1 | 1): void {
    const total = catalog.value?.data?.total ?? 0;
    const next = catalogOffset.value + direction * catalogLimit;
    if (next < 0 || next >= total || next === catalogOffset.value) return;
    void loadCatalog(next);
  }
  async function openStock(stock: StockDecision): Promise<void> {
    if (stock.detail_unavailable_reason) return;
    clearUSMappingDiagnostics();
    panel.value = "detail";
    detail.value = null; detailError.value = ""; detailSymbol.value = stock.symbol;
    const seq = ++detailSeq;
    detailAbort?.abort(); detailAbort = null; detailLoading.value = false;
    const runId = selectedRunId.value;
    if (!runId) { detailError.value = "缺少计划 run_id，不能读取跨版本详情"; return; }
    const recommendationLane = stock.recommendation_lane ?? laneFilter.value;
    const rowId = typeof stock.row_id === "string" ? stock.row_id : "";
    if (recommendationLane !== laneFilter.value) {
      detailError.value = "保存的推荐来源与当前名单不一致，不能读取详情"; return;
    }
    if (recommendationLane === "US_MAPPING" && !rowId) {
      detailError.value = "当前历史保存版缺少 US_MAPPING 行标识，不能读取跨版本详情"; return;
    }
    const ctrl = new AbortController(); detailAbort = ctrl;
    detailLoading.value = true;
    try {
      const result = await api.getStock(stock.symbol, route.value.date, runId, ctrl.signal,
        { lane: recommendationLane, row_id: rowId }, await viewPin(ctrl.signal));
      if (seq !== detailSeq || ctrl.signal.aborted) return;
      if (result.data?.plan_run_id !== runId || result.data.stock?.symbol !== stock.symbol) {
        throw new ApiError("个股详情与请求的计划 run_id 不一致", 502);
      }
      if (result.data.recommendation_lane !== recommendationLane || result.data.stock.row_id !== stock.row_id) {
        throw new ApiError('个股详情与请求的独立推荐来源或记录不一致', 502);
      }
      detail.value = result;
    } catch (error) {
      if (seq === detailSeq && !isAbort(error)) detailError.value = errorMessage(error);
    } finally {
      if (seq === detailSeq) detailLoading.value = false;
    }
  }
  async function loadUSMappingDiagnostics(symbol: string, relationshipOffset = 0): Promise<void> {
    const runId = selectedRunId.value;
    const savedSnapshot = snapshot.value;
    if (!runId || !savedSnapshot || laneFilter.value !== "US_MAPPING") {
      usMappingDiagnosticsError.value = "没有当前 US_MAPPING 保存 run_id，不能读取诊断。";
      return;
    }
    if (!/^HK\.[0-9]{5}$/.test(symbol) || !Number.isInteger(relationshipOffset) || relationshipOffset < 0) return;
    const requestedDate = route.value.date;
    const requestedPhase = route.value.phase || savedSnapshot.context.phase;
    const requestedDaySeq = daySeq;
    const compactIdentity = day.value?.data?.us_mapping_selection?.selection_identity;
    const seq = ++usMappingDiagnosticsSeq;
    usMappingDiagnosticsAbort?.abort();
    const ctrl = new AbortController();
    usMappingDiagnosticsAbort = ctrl;
    usMappingDiagnosticsSymbol.value = symbol;
    usMappingDiagnosticsOffset.value = relationshipOffset;
    usMappingDiagnostics.value = null;
    usMappingDiagnosticsError.value = "";
    usMappingDiagnosticsLoading.value = true;
    try {
      const result = await api.getUSMappingDiagnostics({
        date: requestedDate, phase: requestedPhase, run_id: runId, symbol,
        relationship_offset: relationshipOffset, relationship_limit: 50
      }, ctrl.signal, await viewPin(ctrl.signal));
      if (seq !== usMappingDiagnosticsSeq || requestedDaySeq !== daySeq || ctrl.signal.aborted
        || requestedDate !== route.value.date || runId !== selectedRunId.value || laneFilter.value !== "US_MAPPING") return;
      const responseSnapshot = result.data?.snapshot;
      const responseDate = responseSnapshot
        ? ("context" in responseSnapshot ? responseSnapshot.context.target_date : responseSnapshot.target_date) : undefined;
      const responsePhase = responseSnapshot
        ? ("context" in responseSnapshot ? responseSnapshot.context.phase : responseSnapshot.phase) : undefined;
      if (!responseSnapshot || responseSnapshot.run_id !== runId || responseDate !== requestedDate
        || responsePhase !== requestedPhase) {
        throw new ApiError("US_MAPPING diagnostics 日期、阶段或 run_id 与当前保存版不一致", 502);
      }
      const identity = result.data?.selection_identity;
      if (!identity || (compactIdentity && (identity.schema_version !== compactIdentity.schema_version
        || identity.policy_sha256 !== compactIdentity.policy_sha256
        || identity.engine_identity !== compactIdentity.engine_identity))) {
        throw new ApiError("US_MAPPING diagnostics 与当前 selection_identity 不一致", 502);
      }
      if (!result.data?.stocks?.some(stock => stock.symbol === symbol)) {
        throw new ApiError("US_MAPPING diagnostics 未返回所选港股", 502);
      }
      usMappingDiagnostics.value = result;
    } catch (error) {
      if (seq === usMappingDiagnosticsSeq && !isAbort(error)) usMappingDiagnosticsError.value = errorMessage(error);
    } finally {
      if (seq === usMappingDiagnosticsSeq) usMappingDiagnosticsLoading.value = false;
    }
  }
  function toggleUSMappingDiagnostics(stock: USMappingCompactStock): void {
    if (usMappingDiagnosticsSymbol.value === stock.symbol) {
      clearUSMappingDiagnostics();
      return;
    }
    void loadUSMappingDiagnostics(stock.symbol, 0);
  }
  function pageUSMappingDiagnostics(nextOffset: number): void {
    const symbol = usMappingDiagnosticsSymbol.value;
    if (!symbol || !Number.isInteger(nextOffset) || nextOffset < 0) return;
    const pagination = usMappingDiagnostics.value?.data?.stocks.find(row => row.symbol === symbol)?.relationship_pagination;
    if (!pagination || nextOffset >= pagination.total || nextOffset === pagination.offset) return;
    void loadUSMappingDiagnostics(symbol, nextOffset);
  }
  async function loadHistory(): Promise<void> {
    if (!valid.value) return;
    const seq = ++historySeq;
    historyAbort?.abort(); const ctrl = new AbortController(); historyAbort = ctrl;
    history.value = null; historyLoading.value = true; historyError.value = "";
    try {
      const result = await api.getHistory(route.value.date, ctrl.signal, await viewPin(ctrl.signal));
      if (seq === historySeq && !ctrl.signal.aborted) {
        if (result.data && result.data.date !== route.value.date) throw new ApiError("历史目标日不一致", 502);
        history.value = result;
      }
    } catch (error) {
      if (seq === historySeq && !isAbort(error)) historyError.value = errorMessage(error);
    } finally {
      if (seq === historySeq) historyLoading.value = false;
    }
  }
  async function loadReview(): Promise<void> {
    if (!valid.value) return;
    const runId = selectedRunId.value;
    review.value = null; reviewError.value = "";
    if (!runId) { reviewError.value = "没有已保存计划版本，无法请求对应收盘复盘"; return; }
    const seq = ++reviewSeq;
    reviewAbort?.abort(); const ctrl = new AbortController(); reviewAbort = ctrl;
    reviewLoading.value = true;
    try {
      const result = await api.getReview(route.value.date, runId, ctrl.signal, await viewPin(ctrl.signal));
      if (seq === reviewSeq && !ctrl.signal.aborted) {
        if (result.data && (result.data.plan_run_id !== runId || result.data.target_date !== route.value.date)) {
          throw new ApiError("复盘日期或计划版本不一致", 502);
        }
        review.value = result;
      }
    } catch (error) {
      if (seq === reviewSeq && !isAbort(error)) reviewError.value = errorMessage(error);
    } finally {
      if (seq === reviewSeq) reviewLoading.value = false;
    }
  }
  async function pollJob(): Promise<void> {
    if (!jobId.value) return;
    if (jobTimer !== null) clearTimeout(jobTimer);
    jobTimer = null;
    const requestedId = jobId.value;
    const seq = ++jobSeq;
    jobAbort?.abort(); const ctrl = new AbortController(); jobAbort = ctrl;
    jobLoading.value = true;
    try {
      const result = await api.getJob(requestedId, ctrl.signal);
      if (seq !== jobSeq || ctrl.signal.aborted || jobId.value !== requestedId) return;
      if (result.data && (result.data.job_id !== requestedId || result.data.context.target_date !== route.value.date)) {
        throw new ApiError("任务身份或目标日不一致", 502);
      }
      job.value = result; jobError.value = "";
      const state = result.data?.state;
      if (state === "QUEUED" || state === "RUNNING") {
        jobTimer = setTimeout(() => { void pollJob(); }, 2000);
      }
    } catch (error) {
      if (seq === jobSeq && !isAbort(error)) jobError.value = errorMessage(error);
    } finally {
      if (seq === jobSeq) jobLoading.value = false;
    }
  }
  async function createPlan(): Promise<void> {
    if (!valid.value || operationLoading.value) return;
    stopJobReads(); jobId.value = ""; job.value = null; jobError.value = "";
    const ticket = ++operationSeq;
    operationLoading.value = true; panel.value = "progress";
    try {
      const result = await api.createRun(route.value.date, runPhase.value);
      if (ticket !== operationSeq) return;
      if (!result.data?.job_id || !result.data?.run_id) throw new ApiError("创建任务缺 job_id/run_id", 502);
      jobId.value = result.data.job_id;
      void pollJob();
    } catch (error) { if (ticket === operationSeq) jobError.value = errorMessage(error); }
    finally { if (ticket === operationSeq) operationLoading.value = false; }
  }
  async function retryJob(): Promise<void> {
    if (!jobId.value || !job.value?.data?.retryable || operationLoading.value) return;
    const ticket = ++operationSeq;
    const previousJobId = jobId.value;
    operationLoading.value = true; jobError.value = "";
    try {
      const result = await api.retryJob(previousJobId);
      if (ticket !== operationSeq) return;
      // B POST /retry returns JobCreated, not JobRecord; get the authoritative
      // new job state with a separate read. Do not cancel a running server job.
      if (!result.data?.job_id || !result.data?.run_id) {
        throw new ApiError("恢复任务缺 job_id/run_id", 502);
      }
      stopJobReads();
      jobId.value = result.data.job_id;
      job.value = null;
      void pollJob();
    } catch (error) { if (ticket === operationSeq) jobError.value = errorMessage(error); }
    finally { if (ticket === operationSeq) operationLoading.value = false; }
  }
  function viewJobVersion(): void {
    const ctx = job.value?.data?.context;
    const runId = job.value?.data?.run_id;
    if (!ctx || !runId || ctx.target_date !== route.value.date) return;
    navigate({ date: ctx.target_date, phase: ctx.phase, runId, error: null });
  }
  onMounted(() => {
    window.addEventListener("popstate", onPopState);
    void loadRoute();
    if (isValidDate(route.value.date) && window.location.search.includes("plan_date=")) {
      window.history.replaceState(null, "", window.location.pathname +
        routeSearch(route.value, window.location.search) + window.location.hash);
    }
  });
  onBeforeUnmount(() => { operationSeq++; window.removeEventListener("popstate", onPopState); abortAll(); });

  return {
    route, panel, viewPublicationId, viewNativePublicationId, viewPublicationReady, selectDate, singleDayVersion, singleDayVersionLoading, singleDayVersionError,
    usMappingDiagnostics, usMappingDiagnosticsSymbol, usMappingDiagnosticsLoading,
    usMappingDiagnosticsError, usMappingDiagnosticsOffset, toggleUSMappingDiagnostics,
    pageUSMappingDiagnostics,
    decisionFilter, laneFilter, usMappingProjection, switchUSMappingProjection, refreshDay,
    searchDraft, search, offset, limit,
    day, dayLoading, dayError, stale, hasStale, detail, detailSymbol, detailLoading, detailError,
    history, historyLoading, historyError, review, reviewLoading, reviewError,
    catalogResearchUse, catalogQueryDraft, catalogQuery, catalogOffset, catalogLimit, catalog, catalogLoading, catalogError, catalogRelationDetails,
    job, jobId, jobLoading, jobError, operationLoading, runPhase,
    stocks, snapshot, counts, pagination, versions, lanes, selectedRunId, selectedDate, readMode, valid,
    changeVersion, loadDay, applyFilters, switchLane, setOffset, showPanel, openStock,
    loadHistory, loadReview, loadCatalog, loadCatalogRelation, searchCatalog, changeCatalogPage,
    pollJob, createPlan, retryJob, viewJobVersion
  };
}
