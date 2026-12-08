const GAP_LABELS: Readonly<Record<string, string>> = {
  CANNOT_CONFIRM: "证据不足，未确认",
  NOT_MATERIALIZED: "尚未生成",
  READY: "已就绪",
  READY_EMPTY: "已核验，无条目",
  PARTIAL_STAGE_EVIDENCE: "已有阶段证据，完整复盘待核",
  PARTIAL_REVIEW: "复盘资料不全",
  SOURCE_GAP: "缺少可核验来源",
  EXACT_REVIEW_SOURCE_UNAVAILABLE: "所选日期没有可核验的复盘来源",
  DAILY_RESEARCH_REVIEW_NOT_AVAILABLE: "所选日期的研究复盘尚不可读",
  V4_DAILY_RESEARCH_REVIEW_GENERATOR_NOT_CONNECTED: "自动研究复盘尚未接入",
  DAILY_VIDEO_NOT_LOCKED: "当日复盘视频尚未核定",
};

export function reviewGapLabel(reason: string): string {
  if (Object.prototype.hasOwnProperty.call(GAP_LABELS, reason)) return GAP_LABELS[reason];
  const coverage = /^QUOTE_COVERAGE_PARTIAL:(\d{2}:\d{2})$/.exec(reason);
  if (coverage) return `${coverage[1]} 行情覆盖不全`;
  return /^[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+(?:[:.].*)?$/.test(reason) ? "缺口原因待核查" : reason;
}
