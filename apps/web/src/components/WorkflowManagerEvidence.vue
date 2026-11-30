<script setup lang="ts">
import { ref, watch } from "vue";
const props = defineProps<{ date: string }>();
type Row = { symbol: string; name: string | null };
type Lane = { status: string; rows: Row[]; cannot_confirm?: string[] };
type Version = { run_id: string; phase: string; observed_at: string };
type Result = { status: string; run_id?: string; phase?: string; lanes: Record<string, Lane>; versions: Version[] };
const payload = ref<Result>();
const version = ref("");
watch(() => props.date, () => { version.value = ""; });
watch(() => [props.date, version.value], async ([date, id], _, cleanup) => {
  let active = true;
  cleanup(() => { active = false; });
  payload.value = undefined;
  if (!date) return;
  try {
    const query = id ? `?run_id=${encodeURIComponent(id)}` : "";
    const response = await fetch(`/api/v4/manager-workbench/days/${encodeURIComponent(date)}${query}`);
    if (!response.ok) throw new Error(response.statusText);
    const value = await response.json() as Result;
    if (active) payload.value = value;
  } catch {
    if (active) payload.value = { status: "CANNOT_CONFIRM", lanes: {}, versions: [] };
  }
}, { immediate: true });
</script>

<template>
  <section class="panel" data-testid="v4-workflow-manager">
    <h2>经理选股工作台</h2>
    <p>{{ date }} · {{ payload?.status ?? "待读取" }} · {{ payload?.phase ?? "阶段未确认" }}</p>
    <label v-if="payload?.versions.length">运行记录
      <select v-model="version">
        <option value="">当日最新</option>
        <option v-for="item in payload.versions" :key="item.run_id" :value="item.run_id">{{ item.phase }} · {{ item.observed_at }}</option>
      </select>
    </label>
    <div v-for="(lane, id) in payload?.lanes" :key="id" :data-lane="id">
      <h3>{{ id === "us_mapping" ? "美股映射" : id }} · {{ lane.status }}</h3>
      <ul v-if="lane.rows.length">
        <li v-for="row in lane.rows" :key="row.symbol"><a :href="`/v45/research/?date=${date}&symbol=${row.symbol}`">{{ row.name ?? "名称未确认" }} · {{ row.symbol }}</a></li>
      </ul>
      <p v-for="gap in lane.cannot_confirm" :key="gap">{{ gap }}</p>
    </div>
  </section>
</template>
