<script setup lang="ts">
import { ref, watch } from "vue";
import TaskStatusView from "../views/TaskStatusView.vue";

const props = defineProps<{ date: string }>();
defineEmits<{ close: [] }>();
const documents = {
  overview: "SOP 总览",
  "stage-selection": "阶段选股",
  "repair-20261028-29": "修复记录",
};
const selected = ref<keyof typeof documents>("overview");
type Build = { status: string; candidate_commit_sha?: string; release_manifest_sha256?: string };
type SOP = { status: string; sha256?: string; updated_at?: string; content?: string };
const build = ref<Build>();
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
void json<Build>("/api/v4/runtime-graph/frontend-build")
  .then(value => { build.value = value; })
  .catch(() => { build.value = { status: "CANNOT_CONFIRM" }; });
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
  <aside class="panel operations-drawer" aria-label="运行健康与 SOP" data-testid="v4-operations-drawer">
    <div class="section-heading">
      <h2>运行健康与 SOP</h2>
      <button type="button" @click="$emit('close')">关闭抽屉</button>
    </div>
    <dl data-testid="v4-build-identity">
      <div><dt>候选身份</dt><dd>{{ build?.status ?? "待读取" }} · {{ build?.candidate_commit_sha ?? "未确认" }}</dd></div>
      <div><dt>发布清单 SHA-256</dt><dd>{{ build?.release_manifest_sha256 ?? "未确认" }}</dd></div>
    </dl>
    <section aria-label="六槽执行回执" data-testid="v4-slot-receipts">
      <h3>六槽执行回执</h3>
      <p v-if="!slots?.length">执行回执未确认</p>
      <table v-else>
        <thead><tr><th>槽位</th><th>计划</th><th>状态</th><th>execution_ref</th></tr></thead>
        <tbody><tr v-for="slot in slots" :key="slot.slot_id" :data-slot-id="slot.slot_id">
          <td>{{ slot.name }}</td><td>{{ slot.schedule_time }}</td><td>{{ slot.status }}</td>
          <td><code>{{ slot.execution_ref ?? "未确认" }}</code></td>
        </tr></tbody>
      </table>
      <a :href="`/api/v4/tasks/status?date=${encodeURIComponent(date)}&backfill=dry-run`" target="_blank" rel="noopener noreferrer">查看补采计划（只读）</a>
    </section>
    <TaskStatusView :date="date" />
    <section aria-label="SOP 文档">
      <div class="entry-nav">
        <button v-for="(text, id) in documents" :key="id" :aria-pressed="selected === id"
          type="button" @click="selected = id">{{ text }}</button>
      </div>
      <p data-testid="v4-sop-sha">{{ sop?.status ?? "待读取" }} · {{ sop?.updated_at ?? "时间未确认" }} · {{ sop?.sha256 ?? "SHA-256 未确认" }}</p>
      <pre v-if="sop?.content" data-testid="v4-sop-content">{{ sop.content }}</pre>
    </section>
  </aside>
</template>

<style scoped>
.operations-drawer { max-width: min(76rem, 100%); margin: 0 auto 1rem; padding: 1rem; }
.operations-drawer dd { overflow-wrap: anywhere; }
.operations-drawer pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 32rem; overflow: auto; }
</style>
