<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { evidenceValue, formatPercent } from "../app_shell/formatters";
import type { StageRow } from "../app_shell/types";

type MatchingEvent = { event_id: string; source_title?: string };
type Detail = {
  publication_id: string;
  symbol: string;
  trade_date: string;
  stage_selection: StageRow | null;
  status?: string;
  f10?: Record<string, unknown> | null;
  score?: number | null;
  bars?: unknown[] | null;
  tracking_clues?: string[] | null;
  cutoff_at?: string | null;
  cannot_confirm?: string[];
  research_event_count: number | null;
  research_events: MatchingEvent[];
};

function visibleSource(value?: string) {
  return value && /^https?:\/\//i.test(value) ? value : undefined;
}

const props = defineProps<{ date: string; symbol: string; publication?: string; stage?: string; standalone?: boolean }>();
defineEmits<{ close: [] }>();
const detail = ref<Detail>();
type Candle = { date: string; open: number; high: number; low: number; close: number };
function toCandle(input: unknown): Candle | undefined {
  if (!input || typeof input !== "object") return;
  const row = input as Record<string, unknown>;
  const date = String(row.trade_date ?? row.date ?? "").replaceAll("-", "");
  const { open, high, low, close } = row;
  if (!/^\d{8}$/.test(date) || date > props.date.replaceAll("-", "")
    || typeof open !== "number" || typeof high !== "number" || typeof low !== "number" || typeof close !== "number"
    || ![open, high, low, close].every(Number.isFinite)
    || low > Math.min(open, close) || high < Math.max(open, close)) return;
  return { date, open, high, low, close };
}
const candles = computed(() => (detail.value?.bars ?? []).map(toCandle)
  .filter((bar): bar is Candle => bar !== undefined)
  .sort((left, right) => left.date.localeCompare(right.date)).slice(-60));
const chart = computed(() => {
  const rows = candles.value;
  if (!rows.length) return [];
  const low = Math.min(...rows.map(bar => bar.low));
  const high = Math.max(...rows.map(bar => bar.high));
  const y = (price: number) => high === low ? 100 : 14 + (high - price) / (high - low) * 172;
  return rows.map((bar, index) => ({
    ...bar, x: 14 + (index + 0.5) * 692 / rows.length, lowY: y(bar.low), highY: y(bar.high),
    bodyY: Math.min(y(bar.open), y(bar.close)), bodyHeight: Math.max(1, Math.abs(y(bar.open) - y(bar.close))),
    up: bar.close >= bar.open,
  }));
});
const fundamentals = computed(() => {
  const f10 = detail.value?.f10;
  const labels = { name: "证券名称", industry: "行业", source_date: "资料日期", company_profile: "公司概况",
    pe_ttm: "市盈率 TTM", market_cap: "总市值" };
  return Object.entries(labels).flatMap(([key, label]) => {
    const value = f10?.[key];
    return (typeof value === "string" && value.trim()) || (typeof value === "number" && Number.isFinite(value))
      ? [{ label, value }] : [];
  });
});
const heading = ref<HTMLHeadingElement>();
const error = ref("");
let request = 0;

watch(() => [props.date, props.symbol, props.publication, props.stage], async () => {
  const version = ++request;
  const query = new URLSearchParams({ date: props.date });
  if (props.publication) query.set("publication_id", props.publication);
  if (props.stage) query.set("stage", props.stage);
  const route = props.standalone ? "/api/v4/workflows/stock" : "/api/v4/workbench/stage/stock";
  const url = `${route}/${encodeURIComponent(props.symbol)}?${query}`;
  detail.value = undefined;
  error.value = "";
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error("读取失败");
    const result = await response.json() as Detail;
    if (result.symbol !== props.symbol || (props.publication && result.publication_id !== props.publication)
      || result.trade_date.replaceAll("-", "") !== props.date.replaceAll("-", "")) throw new Error("发布身份不一致");
    if (request !== version) return;
    detail.value = result;
    await nextTick();
    heading.value?.focus();
  } catch {
    if (request === version) error.value = "同日同版单股证据未确认。";
  }
}, { immediate: true });
</script>

<template>
  <section class="panel" aria-label="同版单股研究" data-testid="ssot-stock-detail" :data-publication-id="detail?.publication_id ?? publication" :data-stage-symbol="symbol">
    <div class="section-heading">
      <div><span class="eyebrow">{{ date }}</span><h2 ref="heading" tabindex="-1">{{ detail?.stage_selection?.name ?? detail?.f10?.name ?? "名称未确认" }} · 同版单股研究</h2></div>
      <button type="button" @click="$emit('close')">关闭详情</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!detail" role="status">正在读取同版证据。</p>
    <template v-else>
      <template v-if="detail.stage_selection">
      <p>{{ symbol }} · {{ detail.stage_selection.recommendation_status }} · {{ detail.stage_selection.source_verified ? "已绑定来源" : "CANNOT_CONFIRM" }} · {{ detail.stage_selection.execution_mode }}</p>
      <dl class="candidate-metrics">
        <div><dt>阶段涨幅</dt><dd>{{ formatPercent(detail.stage_selection.current_change_pct) }}</dd></div>
        <div><dt>当前价</dt><dd>{{ evidenceValue(detail.stage_selection.last_price) }}</dd></div>
        <div><dt>支撑位</dt><dd>{{ evidenceValue(detail.stage_selection.support_primary_price) }}</dd></div>
        <div><dt>压力位</dt><dd>{{ evidenceValue(detail.stage_selection.pressure_price) }}</dd></div>
        <div><dt>失效位</dt><dd>{{ evidenceValue(detail.stage_selection.invalidation_price) }}</dd></div>
        <div><dt>下次验证</dt><dd>{{ detail.stage_selection.next_validation_time ?? "未确认" }}</dd></div>
        <div><dt>数据截止</dt><dd>{{ detail.stage_selection.data_cutoff ?? "未确认" }}</dd></div>
        <div><dt>新闻证据</dt><dd>{{ detail.stage_selection.news_quality_score ?? detail.stage_selection.news_link?.score ?? "未确认" }} · {{ detail.stage_selection.news_article_count ?? "未确认" }} 篇</dd></div>
      </dl>
      <section v-if="detail.stage_selection.news_link?.articles?.length" aria-label="同版新闻原文证据">
        <h3>阶段截止前发布的新闻来源</h3>
        <p>只读补关联 · 不计入原阶段分 · 获取时点未认证 · 截止 {{ detail.stage_selection.news_link.cutoff ?? "未确认" }}</p>
        <ul>
          <li v-for="article in detail.stage_selection.news_link.articles" :key="article.source_url">
            <a v-if="visibleSource(article.source_url)" :href="visibleSource(article.source_url)" target="_blank" rel="noopener noreferrer">{{ article.source_title || "来源原文" }}</a>
            <span v-else>{{ article.source_title || "来源未确认" }}</span>
            <small> · {{ article.published_at || "发布时间未确认" }}</small>
            <p v-if="article.logic_excerpt">{{ article.logic_excerpt }}</p>
          </li>
        </ul>
      </section>
      <p v-else-if="detail.stage_selection.news_missing_reason">阶段新闻证据待确认。</p>
      </template>
      <p v-else>当前阶段证据未确认</p>
      <section aria-label="同版日 K 线" data-testid="ssot-stock-chart">
        <h3>日 K 线与历史走势</h3>
        <p v-if="!chart.length">同版日 K 证据未确认。</p>
        <template v-else>
          <p>{{ candles[0]?.date }} 至 {{ candles.at(-1)?.date }} · {{ candles.length }} 根 · 辅助证据截止 {{ detail.cutoff_at ?? "未确认" }}</p>
          <svg viewBox="0 0 720 200" role="img" aria-label="同版日 K 蜡烛图">
            <g v-for="(bar, index) in chart" :key="`${bar.date}-${index}`" :class="bar.up ? 'candle-up' : 'candle-down'">
              <line :x1="bar.x" :x2="bar.x" :y1="bar.lowY" :y2="bar.highY" />
              <rect :x="bar.x - 3" width="6" :y="bar.bodyY" :height="bar.bodyHeight" />
            </g>
          </svg>
          <details>
            <summary>查看已绑定的历史价格</summary>
            <div class="history-table">
              <table>
                <thead><tr><th>日期</th><th>开盘</th><th>最高</th><th>最低</th><th>收盘</th></tr></thead>
                <tbody><tr v-for="(bar, index) in candles" :key="`${bar.date}-${index}`">
                  <td>{{ bar.date }}</td><td>{{ bar.open }}</td><td>{{ bar.high }}</td><td>{{ bar.low }}</td><td>{{ bar.close }}</td>
                </tr></tbody>
              </table>
            </div>
          </details>
        </template>
      </section>
      <section aria-label="同版基本面" data-testid="ssot-stock-f10">
        <h3>基本面 · F10</h3>
        <p v-if="!fundamentals.length">同版基本面证据未确认。</p>
        <dl v-else class="candidate-metrics">
          <div v-for="row in fundamentals" :key="row.label"><dt>{{ row.label }}</dt><dd>{{ row.value }}</dd></div>
        </dl>
      </section>
      <ul v-if="detail.tracking_clues?.length"><li v-for="clue in detail.tracking_clues" :key="clue">{{ clue }}</li></ul>
      <h3>同版研报事件 · {{ detail.research_event_count ?? "未确认" }}</h3>
      <ul><li v-for="event in detail.research_events" :key="event.event_id">{{ event.source_title || event.event_id }}</li></ul>
    </template>
  </section>
</template>

<style scoped>
.panel { min-width: 0; overflow-wrap: anywhere; }
[data-testid="ssot-stock-chart"] svg { display: block; width: 100%; height: auto; border: 1px solid #d9e1e8; }
.candle-up { fill: #ad312d; stroke: #ad312d; }
.candle-down { fill: #21755f; stroke: #21755f; }
.history-table { max-width: 100%; overflow-x: auto; }
.history-table th, .history-table td { padding: .25rem .5rem; text-align: start; }
</style>
