<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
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
      <p v-else-if="detail.stage_selection.news_missing_reason">{{ detail.stage_selection.news_missing_reason }}</p>
      </template>
      <p v-else>当前阶段证据未确认</p>
      <dl v-if="standalone" class="candidate-metrics">
        <div><dt>F10</dt><dd>{{ detail.f10?.name ?? "未确认" }}</dd></div>
        <div><dt>单股评分</dt><dd>{{ detail.score ?? "未确认" }}</dd></div>
        <div><dt>日 K 记录</dt><dd>{{ detail.bars?.length ?? "未确认" }}</dd></div>
      </dl>
      <ul v-if="detail.tracking_clues?.length"><li v-for="clue in detail.tracking_clues" :key="clue">{{ clue }}</li></ul>
      <h3>同版研报事件 · {{ detail.research_event_count ?? "未确认" }}</h3>
      <ul><li v-for="event in detail.research_events" :key="event.event_id">{{ event.source_title || event.event_id }}</li></ul>
    </template>
  </section>
</template>
