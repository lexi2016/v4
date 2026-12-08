<script setup lang="ts">
import { computed, onBeforeUnmount, provide, ref, watch } from "vue";

import { loadResearchLaneForView, type ResearchLane } from "../api/research_lane";
import {
  loadPosition25Exact,
  POSITION25_ASOF,
  POSITION25_CODES,
  type Position25Result,
} from "../api/position25";
import {
  loadSingleStockRepairSop,
  type SingleStockRepairSopResult,
} from "../api/singleStockRepairSop";
import { researchPublicationKey, useMachineCards, useResearchState, useStockClues } from "../composables/useResearchLane";
import ResearchStatusStrip from "../components/research/ResearchStatusStrip.vue";
import ResearchImpactList from "../components/research/ResearchImpactList.vue";
import ResearchFeedPane from "../components/research/ResearchFeedPane.vue";
import ResearchSourceColumns from "../components/research/ResearchSourceColumns.vue";
import ResearchContextPane from "../components/research/ResearchContextPane.vue";
import ResearchAppendix from "../components/research/ResearchAppendix.vue";
import "../styles/v3-research-lane.css";

const props = defineProps<{ archiveDate: string; publicationId?: string | null; followLatest?: boolean; ownerLive?: boolean }>();
const pin = computed(() => props.publicationId);
provide(researchPublicationKey, pin);

const payload = ref<ResearchLane | null>(null);
const loading = ref(false);
const error = ref("");
let requestVersion = 0;
let laneRequest: AbortController | null = null;
const feedFilter = ref("latest");
const morningFilter = ref("all");
const position25Symbol = ref<string>(POSITION25_CODES[0]);
const position25Loading = ref(false);
const position25Error = ref("");
const position25Result = ref<Position25Result | null>(null);
let position25Request = 0;
const repairSopOpen = ref(false);
const repairSopLoading = ref(false);
const repairSopError = ref("");
const repairSopResult = ref<SingleStockRepairSopResult | null>(null);

type PdfQueueAccounting = {
  status: "READY"; expected: number; accounted: number; successful: number; failed: number;
  pending: number; unknown: number; duplicate_document_identities: number; repeated_source_attachments: number;
};
const pdfQueue = ref<PdfQueueAccounting | null>(null);
const pdfQueueLoading = ref(false);

watch([() => props.archiveDate, () => props.ownerLive], ([date, enabled], _, cleanup) => {
  pdfQueue.value = null;
  pdfQueueLoading.value = false;
  if (!enabled || !date) return;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5_000);
  let active = true;
  cleanup(() => {
    active = false;
    controller.abort();
    clearTimeout(timeout);
  });
  pdfQueueLoading.value = true;
  void fetch("/api/v4/research/pdf-queue?" + new URLSearchParams({ date }),
    { signal: controller.signal, cache: "no-store" }).then(async response => {
    if (!response.ok) return;
    const payload = await response.json();
    const counts = payload.queue_accounting;
    if (active && payload.trade_date?.replaceAll("-", "") === date.replaceAll("-", "")
        && payload.RESEARCH_ONLY === true && payload.production_allowed === false
        && payload.buy_gate_updated === false && payload.orders_sent === false && counts?.status === "READY"
        && [counts.expected, counts.accounted, counts.successful, counts.failed, counts.pending, counts.unknown,
            counts.duplicate_document_identities, counts.repeated_source_attachments]
          .every(value => Number.isSafeInteger(value) && value >= 0)
        && counts.expected === counts.accounted
        && counts.successful + counts.failed + counts.pending + counts.unknown === counts.accounted) {
      pdfQueue.value = counts;
    }
  }).catch(() => {}).finally(() => {
    clearTimeout(timeout);
    if (active) pdfQueueLoading.value = false;
  });
}, { immediate: true });

watch([() => props.archiveDate, pin, () => props.followLatest, () => props.ownerLive], () => {
  if (props.followLatest) loadLatest();
  else loadExact();
}, { immediate: true });

const actualResearchDate = computed(() => {
  const bound = pin.value === undefined || payload.value?.publication_id === pin.value ? payload.value : null;
  const laneDate = bound?.research_date;
  // A date resolved by LATEST is not an exact date selected in this view.
  if (props.followLatest && laneDate !== props.archiveDate) return "";
  return laneDate || (loading.value ? "" : props.archiveDate);
});

const {
  machineCards,
  machineCardsLoading,
  machineCardsError,
  machineCardItems,
} = useMachineCards(actualResearchDate, pin);

const { stockClues, stockCluesLoading, stockCluesError } = useStockClues(actualResearchDate, pin);

const machineCardCountLabel = computed(() => {
  if (machineCardsLoading.value) return "读取中";
  const result = machineCards.value;
  if (machineCardsError.value || !result || result.research_date !== actualResearchDate.value) {
    return actualResearchDate.value ? "CANNOT_CONFIRM" : "—";
  }
  return result.status === "READY" || result.status === "READY_EMPTY"
    ? result.card_count
    : result.status;
});

const stockClueCountLabel = computed(() => {
  if (stockCluesLoading.value) return "读取中";
  const result = stockClues.value;
  if (stockCluesError.value || !result || result.research_date !== actualResearchDate.value) {
    return actualResearchDate.value ? "CANNOT_CONFIRM" : "—";
  }
  if (result.status !== "READY" && result.status !== "READY_EMPTY") return result.status;
  const sourceIncomplete = result.name_map_status !== "READY"
    || result.corpus_cache_status === "CANNOT_CONFIRM"
    || result.skipped_card_count > 0
    || result.truncated_report_count > 0
    || result.cannot_confirm.length > 0;
  if (sourceIncomplete) {
    return result.confirmed_stock_count > 0
      ? `${result.confirmed_stock_count} · 来源不完整` as const
      : "来源不完整";
  }
  return result.confirmed_stock_count;
});

const {
  stockMainline,
  stockTimeline,
  feedCards,
  feedEmptyMessage,
  sourceColumns,
  timelineRows,
  cannotItems,
  quality,
} = useResearchState(payload, feedFilter, stockClues);

const wechatArticleCount = computed(() => {
  const morning = payload.value?.morning_news as Record<string, unknown> | undefined;
  return (morning?.articles as Array<unknown> | undefined)?.length ?? 0;
});

function validateResearchDate(result: ResearchLane, expectedDate?: string) {
  const actualDate = result?.research_date;
  if (!expectedDate && pin.value !== undefined && result.status === "NOT_MATERIALIZED" && actualDate === "") return;
  if (typeof actualDate !== "string" || !actualDate) {
    throw new Error("研报决策台日期证据错误：响应缺少 research_date，未展示该响应。");
  }
  if (expectedDate && actualDate !== expectedDate) {
    throw new Error(`研报决策台日期证据错误：响应 research_date=${actualDate}，请求=${expectedDate}，未展示该响应。`);
  }
}

async function loadLane(expectedDate?: string) {
  const version = ++requestVersion;
  laneRequest?.abort();
  const request = new AbortController();
  laneRequest = request;
  const deadlineMessage = expectedDate
    ? `${expectedDate} 研报归档读取超时，暂不可用。`
    : "最新研报归档读取超时，暂不可用。";
  const deadline = new Promise<never>((_, reject) => {
    request.signal.addEventListener("abort", () => reject(new Error(deadlineMessage)), { once: true });
  });
  const timeout = setTimeout(() => request.abort(), 10_000);
  loading.value = true;
  error.value = "";
  payload.value = null;
  try {
    const result = await Promise.race([loadResearchLaneForView(expectedDate, pin.value, request.signal, props.ownerLive), deadline]);
    validateResearchDate(result, expectedDate);
    if (version === requestVersion) payload.value = result;
  } catch (reason) {
    if (version === requestVersion) {
      error.value = request.signal.aborted ? deadlineMessage :
        reason instanceof Error ? reason.message : "研报决策台读取失败。";
    }
  } finally {
    clearTimeout(timeout);
    if (laneRequest === request) laneRequest = null;
    if (version === requestVersion) loading.value = false;
  }
}

function loadExact() {
  if (props.archiveDate) void loadLane(props.archiveDate);
}

function loadLatest() {
  void loadLane();
}

onBeforeUnmount(() => {
  requestVersion++;
  laneRequest?.abort();
});

function scrollToWechat() {
  document.querySelector("#researchWechatSource")?.scrollIntoView({ behavior: "smooth" });
}

function clearPosition25() {
  position25Request++;
  position25Loading.value = false;
  position25Error.value = "";
  position25Result.value = null;
}

async function loadPosition25() {
  clearPosition25();
  const request = position25Request;
  const capturedPin = pin.value;
  const symbol = position25Symbol.value;
  const isCurrent = () => request === position25Request && capturedPin === pin.value && symbol === position25Symbol.value;
  position25Loading.value = true;
  try {
    const result = await loadPosition25Exact(symbol, POSITION25_ASOF, capturedPin);
    if (isCurrent()) position25Result.value = result;
  } catch (reason) {
    if (isCurrent()) {
      position25Error.value = reason instanceof Error
        ? reason.message
        : "CANNOT_CONFIRM：冻结位置字段读取失败；没有使用其他日期或数据源。";
    }
  } finally {
    if (isCurrent()) position25Loading.value = false;
  }
}

async function toggleRepairSop() {
  repairSopOpen.value = !repairSopOpen.value;
  if (!repairSopOpen.value) return;

  repairSopLoading.value = true;
  repairSopError.value = "";
  repairSopResult.value = null;
  try {
    repairSopResult.value = await loadSingleStockRepairSop();
  } catch (reason) {
    repairSopError.value = reason instanceof Error
      ? reason.message
      : "CANNOT_CONFIRM：研究面板更新 SOP 读取失败。";
  } finally {
    repairSopLoading.value = false;
  }
}

watch([pin, position25Symbol], clearPosition25, { flush: "sync" });
</script>

<template>
  <section class="research-view" role="region" aria-label="研报决策台">
    <div class="panel-head">
      <div>
        <h2>研报决策台</h2>
        <p id="researchSubtitle">研报、早盘新闻、公众号统一在此读取；只用于研究解释，不打开 BUY gate。</p>
      </div>
      <div class="panel-head-actions">
        <button type="button" class="secondary" :disabled="loading || !archiveDate" @click="loadExact">按所选日期</button>
        <button type="button" class="secondary" :disabled="loading" @click="loadLatest">查看 latest</button>
        <button type="button" class="secondary" @click="scrollToWechat">定位公众号</button>
        <button
          type="button"
          class="secondary"
          aria-controls="singleStockRepairSop"
          :aria-expanded="repairSopOpen"
          :disabled="repairSopLoading"
          @click="toggleRepairSop"
        >
          {{ repairSopLoading ? "读取 SOP 中…" : repairSopOpen ? "收起研究面板更新 SOP" : "研究面板更新 SOP" }}
        </button>
        <span class="badge readonly">只读研究</span>
      </div>
    </div>

    <section
      v-if="repairSopOpen"
      id="singleStockRepairSop"
      class="research-message repair-sop-card"
      aria-label="研究面板更新 SOP"
    >
      <strong>研究面板更新 SOP</strong>
      <p v-if="repairSopLoading" role="status">正在读取唯一 SOP 原文。</p>
      <p v-else-if="repairSopError" role="alert">CANNOT_CONFIRM：{{ repairSopError }}</p>
      <p v-else-if="repairSopResult?.status === 'CANNOT_CONFIRM'" role="status">
        CANNOT_CONFIRM：{{ repairSopResult.cannot_confirm.join("；") }} · {{ repairSopResult.source.path }}
      </p>
      <template v-else-if="repairSopResult?.status === 'READY'">
        <p class="repair-sop-source">
          唯一原文：{{ repairSopResult.source.path }} · SHA256 {{ repairSopResult.source.sha256 }}
        </p>
        <pre class="repair-sop-content">{{ repairSopResult.content }}</pre>
      </template>
    </section>

    <section v-if="ownerLive" class="research-message" aria-label="PDF 解析队列">
      <strong>PDF 解析队列 · {{ archiveDate }}</strong>
      <p v-if="pdfQueueLoading" role="status">正在读取隔离队列。</p>
      <template v-else-if="pdfQueue">
        <p>成功 {{ pdfQueue.successful }} · 失败 {{ pdfQueue.failed }} · 待处理 {{ pdfQueue.pending }}
          · 待核 {{ pdfQueue.unknown }} · 重复任务键 {{ pdfQueue.duplicate_document_identities }}</p>
        <p>已对账 {{ pdfQueue.accounted }} / {{ pdfQueue.expected }} · 队列内重复附件文件 ID
          {{ pdfQueue.repeated_source_attachments }}</p>
      </template>
      <p v-else role="status">CANNOT_CONFIRM · 当日隔离队列计数待核。</p>
    </section>

    <p v-if="loading" class="research-message" role="status">正在读取研报决策台。</p>
    <p v-else-if="error" class="research-message research-error" role="alert">{{ error }}</p>
    <div v-else-if="payload?.status === 'NOT_MATERIALIZED'" class="research-message research-missing" role="status">
      <strong>{{ archiveDate }} 研报归档未发布</strong>
      <span>{{ payload.reason }}</span>
    </div>

    <section
      v-if="!loading && !error && payload?.status === 'NOT_MATERIALIZED'"
      class="hourly-desk hourly-desk-archive-only"
      id="hourlyInvestmentDesk"
      aria-label="公众号归档阅读区"
    >
      <div class="hourly-desk-grid">
        <ResearchImpactList :rows="stockMainline" />
        <ResearchFeedPane
          :feed-cards="[]"
          :feed-filter="feedFilter"
          :empty-message="feedFilter === 'finance' ? feedEmptyMessage : undefined"
          :archive-date="actualResearchDate"
          :on-filter="(f: string) => (feedFilter = f)"
          :columns="[]"
          :machine-cards="machineCards"
          :machine-cards-loading="machineCardsLoading"
          :machine-cards-error="machineCardsError"
          :machine-card-items="machineCardItems"
        />
        <ResearchContextPane :timeline-rows="[]" :quality="{}" />
      </div>
    </section>

    <template v-else-if="payload">
      <section class="hourly-desk" id="hourlyInvestmentDesk" aria-label="研报决策台三栏">
        <ResearchStatusStrip
          :payload="payload"
          :stock-mainline-length="stockMainline.length"
          :stock-timeline-length="stockTimeline.length"
          :wechat-article-count="wechatArticleCount"
          :machine-card-count="machineCardCountLabel"
          :machine-card-reason="machineCardsError || machineCards?.cannot_confirm.join(' · ')"
          :confirmed-stock-clue-count="stockClueCountLabel"
          :stock-clue-reason="stockCluesError || stockClues?.cannot_confirm.join(' · ')"
          :on-wechat="scrollToWechat"
        />

        <section class="hourly-desk-grid">
          <ResearchImpactList :rows="stockMainline" />

          <ResearchFeedPane
            :feed-cards="feedCards"
            :feed-filter="feedFilter"
            :empty-message="feedFilter === 'finance' ? feedEmptyMessage : undefined"
            :archive-date="actualResearchDate"
            :on-filter="(f: string) => (feedFilter = f)"
            :columns="sourceColumns"
            :machine-cards="machineCards"
            :machine-cards-loading="machineCardsLoading"
            :machine-cards-error="machineCardsError"
            :machine-card-items="machineCardItems"
          />

          <ResearchContextPane :timeline-rows="timelineRows" :quality="quality" />
        </section>

        <ResearchAppendix :items="cannotItems" />
      </section>
    </template>

    <section class="research-message position25-card" aria-label="已审25股历史区间位置">
      <div class="position25-heading">
        <strong>已审25股：0至历史最高价区间位置</strong>
        <span class="badge readonly">只读冻结值</span>
      </div>
      <p class="position25-disclaimer">
        源日期：2026-10-23；版本：f3c4ce58；基准：QFQ_ASOF。此数值不是经验分位；范围为同一版本的完整可得接受前缀，不代表已认证的上市全历史。
      </p>
      <div class="position25-controls">
        <label for="position25Symbol">证券代码</label>
        <select id="position25Symbol" v-model="position25Symbol" :disabled="position25Loading">
          <option v-for="code in POSITION25_CODES" :key="code" :value="code">{{ code }}</option>
        </select>
        <button type="button" class="secondary" :disabled="position25Loading" @click="loadPosition25">
          {{ position25Loading ? "读取中…" : "读取冻结值" }}
        </button>
      </div>
      <p v-if="position25Error" class="position25-result position25-error" role="alert">CANNOT_CONFIRM：{{ position25Error }}</p>
      <p v-else-if="position25Result?.status === 'CANNOT_CONFIRM'" class="position25-result position25-error" role="status">
        CANNOT_CONFIRM：{{ position25Result.cannot_confirm.join("；") }}
      </p>
      <div v-else-if="position25Result?.status === 'READY'" class="position25-result" role="status">
        <strong>{{ position25Result.stock_name }}（{{ position25Result.ts_code }}）</strong>
        <span class="position25-value">{{ position25Result.zero_to_history_high_position_pct }}%</span>
        <span>源日期 {{ position25Result.source.asof }} · {{ position25Result.basis }} · {{ position25Result.source.generation }}</span>
        <span>来源 {{ position25Result.source.artifact }} · SHA256 {{ position25Result.source.sha256 }}</span>
      </div>
    </section>
  </section>
</template>

<style scoped>
.position25-card { border: 1px solid #d5e0e8; border-radius: 6px; }
.position25-heading { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.position25-disclaimer { margin: 0; }
.position25-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.position25-controls select { min-height: 34px; padding: 4px 8px; }
.position25-result { display: grid; gap: 4px; margin: 0; overflow-wrap: anywhere; }
.position25-result.position25-error { color: #8b3232; }
.position25-value { font-size: 20px; font-weight: 700; color: #173f5f; }
.repair-sop-card { border: 1px solid #b9cbd8; border-radius: 6px; }
.repair-sop-source { margin: 0; overflow-wrap: anywhere; }
.repair-sop-content {
  max-height: 65vh;
  overflow: auto;
  margin: 0;
  padding: 12px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: #f7f9fb;
  color: inherit;
  font: inherit;
}
</style>
