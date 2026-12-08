<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { loadReview } from "../api/review";
import AshareReviewPanel from "../components/review/AshareReviewPanel.vue";
import DailyResearchReviewPanel from "../components/review/DailyResearchReviewPanel.vue";
import HkCloseReviewPanel from "../components/review/HkCloseReviewPanel.vue";
import ReviewEvidencePanel from "../components/review/ReviewEvidencePanel.vue";
import { reviewGapLabel } from "../components/review/reviewGapLabel";
import type { ReviewEnvelope } from "../contracts/review";

const props = defineProps<{ payload: ReviewEnvelope; focus?: "A" | "HK" | "research"; ownerLive?: boolean }>();
const focusRoot = ref<HTMLElement | null>(null);
const sections = computed(() => {
  const first = props.focus || "HK";
  return [first, ...(["HK", "A", "research"] as const).filter((name) => name !== first)];
});
watch(() => props.focus, async () => {
  await nextTick();
  focusRoot.value?.focus({ preventScroll: true });
  focusRoot.value?.scrollIntoView?.({ block: "start" });
}, { immediate: true });
const refreshed = ref<ReviewEnvelope>();
const current = computed<ReviewEnvelope>(() => {
  const value = refreshed.value;
  return value && value.trade_date === props.payload.trade_date ? value : props.payload;
});
const reading = ref(false);
const message = ref("");
watch(() => props.payload, () => { refreshed.value = undefined; message.value = ""; });

async function readSelectedDate() {
  if (reading.value) return;
  const payload = props.payload;
  const date = payload.trade_date;
  const ownerLive = props.ownerLive;
  const isCurrent = () => props.payload === payload && props.ownerLive === ownerLive;
  reading.value = true;
  message.value = "";
  try {
    const value = await loadReview(date, undefined, payload.publication_id, undefined, ownerLive);
    if (isCurrent() && value.trade_date === date) {
      refreshed.value = value;
      const status = value.status ?? value.market_reviews.A.status;
      const gaps = value.cannot_confirm ?? value.market_reviews.A.cannot_confirm;
      message.value = status === "CANNOT_CONFIRM" || status === "NOT_MATERIALIZED"
        ? `所选日期复盘不可确认（${gaps?.map((gap) => `${reviewGapLabel(gap)} [${gap}]`).join("；") || "缺少可核验来源"}）。`
        : "所选日期复盘已读取。";
    }
  } catch (error) {
    if (isCurrent()) message.value = error instanceof Error ? error.message : "读取状态未确认。";
  } finally {
    reading.value = false;
  }
}
</script>

<template>
  <section ref="focusRoot" tabindex="-1" class="review-view panel" aria-label="exact-date review" :data-review-focus="focus || 'HK'">
    <div class="section-heading"><div><span class="eyebrow">EXACT_DATE_REVIEW</span><h2>收盘复盘</h2></div><p>{{ current.trade_date }} · 研究模式</p></div>
    <p v-if="current.market_reviews.A.status === 'NOT_MATERIALIZED'" class="review-loading">该交易日复盘尚未生成</p>
    <div v-for="section in sections" :key="section" :data-review-section="section">
      <template v-if="section === 'HK'">
        <p class="review-slot-banner" data-testid="hk-close-1610">16:10 港股市场正式收盘复盘</p>
        <HkCloseReviewPanel :review="current.market_reviews.HK" />
      </template>
      <AshareReviewPanel v-else-if="section === 'A'" :review="current.market_reviews.A" />
      <DailyResearchReviewPanel v-else :review="current.research_review" :intraday="current.intraday_research" :date="current.trade_date"
        :reading="reading" :read-message="message" @read="readSelectedDate" />
    </div>
    <ReviewEvidencePanel :review="current.market_reviews.A" :production-allowed="current.production_allowed" :buy-gate-updated="current.buy_gate_updated" :orders-sent="current.orders_sent" />
  </section>
</template>
