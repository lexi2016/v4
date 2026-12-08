<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { reviewGapLabel } from "../components/review/reviewGapLabel";

type Surface = "selection" | "stock" | "review";
type Identity = { source_date: string; observation_date: string; revision: string; generation: string; input_sha256: string };
type Workbench = Identity & {
  formula_groups?: {
    group_counts?: Record<string, number | null>; labels?: Record<string, string>;
    group_evidence?: Record<string, { status?: string }>;
  };
};
type Method = Identity & { status?: string; count?: number };
type Stock = Identity & {
  symbol: string; status?: string; name?: string; display_name?: string;
  row?: { hold_score?: { kb_hold_score?: number; kb_hold_score_status?: string } };
};
type MarketReview = { status?: string; headline?: string; model_selection_review?: { close_top20?: unknown[] } };
type Review = { trade_date: string; market_reviews?: { A?: MarketReview; HK?: MarketReview } };

const props = defineProps<{ surface: Surface }>();
const titles = { selection: "V4.5 今日选股", stock: "V4.5 个股研究", review: "V4.5 分市场复盘验证" };
const params = new URLSearchParams(window.location.search);
const datePattern = /^(\d{4})-?(\d{2})-?(\d{2})$/;
const canonicalDate = (value: string) => {
  if (!/^(?:\d{8}|\d{4}-\d{2}-\d{2})$/.test(value)) return "";
  const date = value.replace(datePattern, "$1-$2-$3");
  const instant = new Date(`${date}T00:00:00Z`);
  return Number.isFinite(instant.getTime()) && instant.toISOString().slice(0, 10) === date ? date : "";
};

const rawDate = props.surface === "review" ? params.get("date") : params.get("source_date") ?? params.get("date");
const date = ref(canonicalDate(rawDate ?? ""));
const requestedObservation = params.get("observation_date");
const requestedSymbol = ref(params.get("symbol") ?? "");
const selectedSymbol = ref("");
const day = ref<Workbench | null>(null);
const method = ref<Method | null>(null);
const research = ref<Stock | null>(null);
const f10 = ref<Stock | null>(null);
const review = ref<Review | null>(null);
const loading = ref(false);
const error = ref("");
const evidenceGap = "CANNOT_CONFIRM · 原件未绑定";
const unconfirmedReview = "CANNOT_CONFIRM";
const reviewEvidenceGap = `${reviewGapLabel(unconfirmedReview)} · 原件未绑定`;
let inFlight: AbortController | undefined;

const groupsWithCounts = new Set(["READY", "READY_EMPTY"]);
const compare = computed(() => {
  const groups = day.value?.formula_groups;
  return Object.entries(groups?.group_counts ?? {}).map(([group, count]) => {
    const status = groups?.group_evidence?.[group]?.status;
    const verified = status && groupsWithCounts.has(status) && typeof count === "number"
      && Number.isInteger(count) && count >= 0;
    return { group, label: groups?.labels?.[group] ?? group, count: verified ? count : null };
  });
});
const relatedLink = computed(() => {
  if (!day.value) return "";
  const query = new URLSearchParams({
    source_date: day.value.source_date, observation_date: day.value.observation_date, revision: day.value.revision,
  });
  if (selectedSymbol.value) query.set("symbol", selectedSymbol.value);
  return `/research-panel/workbench.html?${query}`;
});
const score = computed(() => {
  const bound = research.value?.row?.hold_score;
  return research.value?.status === "MATERIALIZED" && bound?.kb_hold_score_status === "COMPLETE"
    && Number.isInteger(bound.kb_hold_score) && bound.kb_hold_score! >= 0 && bound.kb_hold_score! <= 5
    ? bound.kb_hold_score : null;
});
const marketCards = computed(() => [
  { label: "A 股", item: review.value?.market_reviews?.A },
  { label: "港股通", item: review.value?.market_reviews?.HK },
]);
const knownStates = new Set(["READY", "READY_EMPTY", "MATERIALIZED"]);

async function read<T>(path: string, signal: AbortSignal): Promise<T> {
  const res = await fetch(path, { method: "GET", cache: "no-store", signal });
  if (!res.ok) throw new Error(String(res.status));
  return await res.json() as T;
}

function isBound(item: Identity, anchor: Identity) {
  return item.source_date === anchor.source_date && item.observation_date === anchor.observation_date
    && item.revision === anchor.revision && item.generation === anchor.generation
    && item.input_sha256 === anchor.input_sha256;
}

async function load(initial = false) {
  inFlight?.abort();
  const requested = date.value;
  const symbol = requestedSymbol.value.trim().toUpperCase();
  const marketSymbol = /^(?:[0-9]{6}\.(?:SH|SZ|BJ))$/.test(symbol);
  day.value = null;
  method.value = null;
  review.value = null;
  f10.value = null;
  research.value = null;
  selectedSymbol.value = "";
  error.value = "";
  loading.value = false;
  if ((initial && rawDate !== null && !requested) || (requested && canonicalDate(requested) !== requested)
      || (requestedObservation !== null && canonicalDate(requestedObservation) !== requestedObservation)) {
    error.value = "日期无效，未读取其他交易日。";
    return;
  }
  if (props.surface === "stock" && !marketSymbol) {
    if (symbol) error.value = "请输入交易所后缀和六位 A 股代码，如 600004.SH。";
    return;
  }
  const controller = new AbortController();
  inFlight = controller;
  loading.value = true;
  try {
    if (props.surface === "review") {
      const suffix = requested ? `?date=${requested.replaceAll("-", "")}` : "";
      const result = await read<Review>(`/api/v4/review${suffix}`, controller.signal);
      if (controller.signal.aborted) return;
      const returned = canonicalDate(result.trade_date);
      if (!returned || (requested && requested !== returned)) throw new Error("UNBOUND_DATE");
      review.value = result;
      date.value = returned;
      return;
    }
    const base = "/api/v4/research/workbench/days";
    const found = await read<Workbench>(requested ? `${base}/${requested}` : base, controller.signal);
    if (controller.signal.aborted) return;
    if (!canonicalDate(found.source_date) || !canonicalDate(found.observation_date)
        || (requested && requested !== found.source_date)
        || (requestedObservation !== null && requestedObservation !== found.observation_date)
        || ![found.revision, found.generation, found.input_sha256].every((id) => /^[a-f0-9]{64}$/.test(id))) {
      throw new Error("UNBOUND_WORKBENCH");
    }
    day.value = found;
    date.value = found.source_date;
    const endpoint = (child: string) => `${base}/${found.source_date}/${child}?revision=${found.revision}`;
    if (props.surface === "selection") {
      const result = await read<Method>(endpoint("v192"), controller.signal);
      if (!controller.signal.aborted && isBound(result, found)) method.value = result;
    } else {
      selectedSymbol.value = symbol;
      const [detail, company] = await Promise.allSettled([
        read<Stock>(endpoint(`single-research/${symbol}`), controller.signal),
        read<Stock>(endpoint(`f10/${symbol}`), controller.signal),
      ]);
      if (controller.signal.aborted) return;
      if (detail.status === "fulfilled" && isBound(detail.value, found) && detail.value.symbol === symbol) {
        research.value = detail.value;
      }
      if (company.status === "fulfilled" && isBound(company.value, found) && company.value.symbol === symbol) {
        f10.value = company.value;
      }
    }
  } catch {
    if (!controller.signal.aborted) error.value = "所选日期或发布件未能确认，请查看当前分栏证据状态。";
  } finally {
    if (!controller.signal.aborted) loading.value = false;
  }
}

onMounted(() => void load(true));
onBeforeUnmount(() => inFlight?.abort());
</script>

<template>
  <main class="v45-read">
    <nav aria-label="V4.5 入口">
      <a href="/v45/selection/" :aria-current="surface === 'selection' ? 'page' : undefined">今日选股</a>
      <a href="/v45/research/" :aria-current="surface === 'stock' ? 'page' : undefined">个股研究</a>
      <a href="/v45/review/" :aria-current="surface === 'review' ? 'page' : undefined">复盘验证</a>
      <a href="/">V4 首页</a>
    </nav>
    <h1>{{ titles[surface] }}</h1>
    <p>只读研究 · RESEARCH_ONLY</p>
    <form @submit.prevent="load()">
      <label>{{ surface === "review" ? "复盘日" : "来源日" }} <input v-model="date" type="date"></label>
      <label v-if="surface === 'stock'">证券代码 <input v-model="requestedSymbol" type="search" placeholder="600004.SH"></label>
      <button type="submit">查看已保存资料</button>
    </form>
    <p v-if="loading" role="status">读取中…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="day">来源 {{ day.source_date }} · 观察 {{ day.observation_date }}</p>
    <template v-if="surface === 'selection'">
      <section>
        <h2>原公式 · 已发布分组</h2>
        <ul v-if="compare.length">
          <li v-for="{ group, label, count } of compare" :key="group">{{ label }} {{ count == null ? evidenceGap : `${count} 只` }}</li>
        </ul>
        <p v-else>{{ evidenceGap }}</p>
      </section>
      <section>
        <h2>v1.9.2 · 对照候选</h2>
        <p v-if="method && knownStates.has(method.status ?? '') && Number.isInteger(method.count)">
          {{ method.status }} · {{ method.count }} 只
        </p>
        <p v-else>{{ evidenceGap }}</p>
      </section>
    </template>
    <section v-else-if="surface === 'stock'">
      <h2>{{ research?.name ?? f10?.display_name ?? (selectedSymbol || "选择证券") }}</h2>
      <p v-if="selectedSymbol">{{ selectedSymbol }}</p>
      <dl v-if="selectedSymbol">
        <dt>五分评分</dt><dd>{{ score == null ? evidenceGap : `${score}/5` }}</dd>
        <dt>单股研究</dt><dd>{{ research?.status ?? evidenceGap }}</dd>
        <dt>通达信 F10</dt><dd>{{ f10?.status ?? evidenceGap }}</dd>
      </dl>
    </section>
    <template v-else>
      <section v-for="{ label, item } in marketCards" :key="label">
        <h2>{{ label }}收盘验证</h2>
        <p :title="item?.status || unconfirmedReview">{{ item?.status ? reviewGapLabel(item.status) : reviewEvidenceGap }}</p>
        <p v-if="item?.headline">{{ item.headline }}</p>
        <p v-if="item?.model_selection_review?.close_top20?.length">已绑定 Top20 原件 {{ item.model_selection_review.close_top20.length }} 条。</p>
        <dl>
          <dt>D+2 成熟度</dt><dd :title="unconfirmedReview">{{ reviewEvidenceGap }}</dd>
          <dt>D+5 成熟度</dt><dd :title="unconfirmedReview">{{ reviewEvidenceGap }}</dd>
        </dl>
      </section>
    </template>
    <a v-if="relatedLink" :href="relatedLink">查看同源原图与完整研究</a>
  </main>
</template>

<style scoped>
.v45-read { max-width: 960px; margin: auto; padding: 1.2rem; }
.v45-read nav, .v45-read form { display: flex; flex-wrap: wrap; gap: 1rem; align-items: center; }
.v45-read section { margin: 1rem 0; padding: 0.8rem 1rem; border: 1px solid currentColor; border-radius: 0.4rem; }
.v45-read dt { font-weight: 600; }
.v45-read dd { margin: 0 0 0.5rem; }
</style>
