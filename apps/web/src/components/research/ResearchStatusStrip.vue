<script setup lang="ts">
import { computed } from "vue";

import { researchStatusPresentation, type ResearchAuxCountPresentation } from "../../composables/useResearchLane";
import type { ResearchLane } from "../../api/research_lane";

const props = defineProps<{
  payload: ResearchLane;
  stockMainlineLength: number;
  stockTimelineLength: number;
  wechatArticleCount: number;
  machineCardCount: ResearchAuxCountPresentation;
  machineCardReason?: string;
  confirmedStockClueCount: ResearchAuxCountPresentation;
  stockClueReason?: string;
  onWechat: () => void;
}>();

const laneStatus = computed(() => typeof props.payload.lane_status === "string" ? props.payload.lane_status : "");
const archiveStatus = computed(() => typeof props.payload.daily_archive_status === "string"
  ? props.payload.daily_archive_status : "");

const presentation = computed(() => researchStatusPresentation(props.payload, {
  wechatArticleCount: props.wechatArticleCount,
  machineCardCount: props.machineCardCount,
  confirmedStockClueCount: props.confirmedStockClueCount,
  stockMainlineLength: props.stockMainlineLength,
  stockTimelineLength: props.stockTimelineLength,
}));

function auxiliaryLabel(value: ResearchAuxCountPresentation) {
  if (value === "NOT_MATERIALIZED") return "当日未物化";
  if (value === "CANNOT_CONFIRM") return "待核";
  return value;
}

function auxiliaryTitle(value: ResearchAuxCountPresentation, reason?: string) {
  return [typeof value === "string" && auxiliaryLabel(value) !== value ? value : "", reason]
    .filter(Boolean).join(" · ") || undefined;
}
</script>

<template>
  <p v-if="laneStatus || archiveStatus" class="hourly-source-states">
    <span>决策台通道 {{ laneStatus || "未评估" }}</span>
    <span> · 全天研究归档 {{ archiveStatus || "未评估" }}</span>
  </p>
  <section class="hourly-status-strip" aria-label="研报状态条">
    <div class="hourly-status-cell"><span class="hourly-label">本小时新增</span><strong>{{ presentation.newItemCount }}</strong></div>
    <div class="hourly-status-cell">
      <span class="hourly-label">{{ presentation.zsxqEvidenceRowCount === undefined ? "知识星球" : "知识星球原文" }}</span>
      <strong>{{ presentation.zsxqTopicCount }}</strong>
      <small v-if="presentation.zsxqEvidenceRowCount !== undefined">股票关联证据 {{ presentation.zsxqEvidenceRowCount }} 条</small>
    </div>
    <div class="hourly-status-cell"><span class="hourly-label">OCR</span><strong>{{ presentation.ocr }}</strong></div>
    <div class="hourly-status-cell">
      <span class="hourly-label">外部财经</span><strong>{{ presentation.externalFinanceCount }}</strong>
      <small v-if="typeof presentation.externalFinanceRawCount === 'number' && presentation.externalFinanceRawCount !== presentation.externalFinanceCount">
        原始抓取 {{ presentation.externalFinanceRawCount }} 条
      </small>
    </div>
    <div class="hourly-status-cell"><span class="hourly-label">AI新闻</span><strong>{{ presentation.aiNewsCount }}</strong></div>
    <button type="button" class="hourly-status-cell hourly-status-button" data-wechat-entry="view" @click="onWechat">
      <span class="hourly-label">公众号归档/查看</span><strong>查看</strong><small>所选日早盘新闻文章 {{ presentation.wechatArticleCount }} 条</small>
    </button>
    <div class="hourly-status-cell">
      <span class="hourly-label">机器研报</span>
      <strong :title="auxiliaryTitle(presentation.machineCardCount, machineCardReason)">{{ auxiliaryLabel(presentation.machineCardCount) }}</strong>
    </div>
    <div class="hourly-status-cell">
      <span class="hourly-label">研报线索</span>
      <strong :title="auxiliaryTitle(presentation.confirmedStockClueCount, stockClueReason)">{{ auxiliaryLabel(presentation.confirmedStockClueCount) }}</strong>
    </div>
    <div class="hourly-status-cell"><span class="hourly-label">股票主线</span><strong>{{ presentation.stockMainlineLength }}</strong></div>
    <div class="hourly-status-cell"><span class="hourly-label">直接事件</span><strong>{{ presentation.stockTimelineLength }}</strong></div>
    <div class="hourly-status-cell"><span class="hourly-label">重点消息</span><strong>{{ presentation.keyMessagesCount }}</strong></div>
    <div class="hourly-status-cell"><span class="hourly-label">小时线</span><strong>{{ presentation.hourlySlotCount }}</strong></div>
    <div class="hourly-status-cell"><span class="hourly-label">BUY gate</span><strong class="hourly-safe">只读</strong></div>
    <div class="hourly-status-cell"><span class="hourly-label">live order</span><strong class="hourly-safe">无</strong></div>
  </section>
</template>
