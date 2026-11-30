<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { buildLabel, type FrontendBuildIdentity } from "../app_shell/buildIdentity";
import type { StageSummary } from "./review/StageSummaryPanel.vue";
import TaskStatusView from "../views/TaskStatusView.vue";

const props = defineProps<{ date: string; build?: FrontendBuildIdentity; stageSummary?: StageSummary | null; currentStageId?: string }>();
const emit = defineEmits<{ close: [] }>();
const dialog = ref<HTMLDialogElement>();
const showDetails = ref(false);
onMounted(() => {
  if (dialog.value?.showModal) dialog.value.showModal();
  else dialog.value?.setAttribute("open", "");
});
const documents = {
  overview: "SOP 总览",
  "stage-selection": "阶段选股",
  "repair-20261028-29": "修复记录",
};
const selected = ref<keyof typeof documents>("overview");
type SOP = { status: string; sha256?: string; updated_at?: string; content?: string };
const sop = ref<SOP>();
type Slot = { slot_id: string; name: string; schedule_time: string; status: string; execution_ref: string | null };
const slots = ref<Slot[]>();
watch(() => props.date, async (date, _, cleanup) => {
  let active = true;
  cleanup(() => { active = false; });
  slots.value = undefined;
  if (!date) return;
  try {
    const result = await json<{ slots: Slot[] }>(`/api/v4/tasks/status?date=${encodeURIComponent(date)}`);
    if (active) slots.value = result.slots;
  } catch {
    if (active) slots.value = [];
  }
}, { immediate: true });

async function json<T>(path: string): Promise<T> {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) throw new Error(response.statusText);
  return response.json() as Promise<T>;
}
watch(selected, async (doc, _, cleanup) => {
  let active = true;
  cleanup(() => { active = false; });
  sop.value = undefined;
  try {
    const value = await json<SOP>(`/api/v4/operations/sop?doc=${encodeURIComponent(doc)}`);
    if (active) sop.value = value;
  } catch {
    if (active) sop.value = { status: "CANNOT_CONFIRM" };
  }
}, { immediate: true });
</script>

<template>
  <dialog ref="dialog" id="v4-health-drawer" class="operations-drawer" aria-labelledby="v4-health-title"
    data-testid="v4-operations-drawer" @cancel.prevent="emit('close')">
    <div class="section-heading">
      <h2 id="v4-health-title">运行健康与 SOP</h2>
      <button type="button" @click="$emit('close')">关闭抽屉</button>
    </div>
    <dl data-testid="v4-build-identity">
      <div><dt>候选身份</dt><dd>{{ buildLabel(build) }}</dd></div>
      <div><dt>发布清单 SHA-256</dt><dd>{{ build?.release_manifest_sha256 ?? "未确认" }}</dd></div>
    </dl>
    <section aria-label="六槽执行回执" data-testid="v4-slot-receipts">
      <h3>六槽执行回执</h3>
      <p v-if="!slots?.length">执行回执未确认</p>
      <div v-else class="slot-table-scroll" tabindex="0" role="region" aria-label="执行回执横向滚动区">
      <table>
        <thead><tr><th>槽位</th><th>计划</th><th>状态</th><th>execution_ref</th></tr></thead>
        <tbody><tr v-for="slot in slots" :key="slot.slot_id" :data-slot-id="slot.slot_id">
          <td>{{ slot.name }}</td><td>{{ slot.schedule_time }}</td><td>{{ slot.status }}</td>
          <td><code>{{ slot.execution_ref ?? "未确认" }}</code></td>
        </tr></tbody>
      </table>
      </div>
      <a :href="`/api/v4/tasks/status?date=${encodeURIComponent(date)}&backfill=dry-run`" target="_blank" rel="noopener noreferrer">查看补采计划（只读）</a>
    </section>
    <details class="drawer-details" @toggle="showDetails = ($event.currentTarget as HTMLDetailsElement).open">
      <summary>工作负载与诊断</summary>
      <TaskStatusView v-if="showDetails" :date="date" :stage-summary="stageSummary" :current-stage-id="currentStageId" />
      <slot name="diagnostics" />
    </details>
    <section aria-label="SOP 文档">
      <div class="entry-nav">
        <button v-for="(text, id) in documents" :key="id" :aria-pressed="selected === id"
          type="button" @click="selected = id">{{ text }}</button>
      </div>
      <p data-testid="v4-sop-sha">{{ sop?.status ?? "待读取" }} · {{ sop?.updated_at ?? "时间未确认" }} · {{ sop?.sha256 ?? "SHA-256 未确认" }}</p>
      <pre v-if="sop?.content" data-testid="v4-sop-content">{{ sop.content }}</pre>
    </section>
  </dialog>
</template>

<style scoped>
.operations-drawer {
  position: fixed;
  inset: 0 0 0 auto;
  box-sizing: border-box;
  width: min(42rem, 100%);
  max-width: 100%;
  height: 100%;
  max-height: 100%;
  margin: 0;
  padding: 1rem;
  overflow: auto;
  overflow-wrap: anywhere;
  color: #1e293b;
  background: #fff;
  border: 0;
  border-left: 1px solid #c3cfda;
  box-shadow: -8px 0 26px #172f4933;
}
.operations-drawer[open] { animation: drawer-in .2s ease-out; }
.operations-drawer::backdrop { background: #172f4966; }
@keyframes drawer-in { from { transform: translateX(100%); } to { transform: none; } }
@media (prefers-reduced-motion: reduce) { .operations-drawer[open] { animation: none; } }
.operations-drawer dd { margin-inline-start: 0; overflow-wrap: anywhere; }
.operations-drawer pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 32rem; overflow: auto; }
.operations-drawer .entry-nav { padding-inline: 0; flex-wrap: wrap; background: transparent; }
.slot-table-scroll { max-width: 100%; overflow-x: auto; }
.slot-table-scroll table { min-width: 34rem; border-collapse: collapse; }
.slot-table-scroll th, .slot-table-scroll td { padding: .35rem; text-align: start; border-bottom: 1px solid #d9e1e8; }
.drawer-details { margin: 1rem 0; }
.drawer-details :deep(.task-status-view) { margin-inline: 0; }
</style>
