<script setup lang="ts">
import { ref, watch } from "vue";
const props = defineProps<{ date: string; publication?: string }>();
type Item = { stock_code?: string; stock_name?: string; title?: string; card_id?: string; document_id?: string };
type Items = { status: string; count?: number | null; items?: Item[]; publication_id?: string };
function stockUrl(symbol?: string) {
  if (!symbol || !/^(?:\d{6}\.(?:SH|SZ|BJ)|\d{5}\.HK)$/.test(symbol) || !props.publication) return undefined;
  const query = new URLSearchParams({date: props.date, symbol, publication_id: props.publication});
  return `/v45/research/?${query}`;
}

const clues = ref<Items>();
const cards = ref<Items>();

async function read(kind: string, date: string, publication?: string): Promise<Items> {
  const query = new URLSearchParams({ research_date: date });
  if (publication) query.set("publication_id", publication);
  const response = await fetch(`/api/v4/research/${kind}?${query}`);
  if (!response.ok) return { status: "CANNOT_CONFIRM" };
  const result = await response.json() as Items;
  return publication && publication !== result.publication_id ? { status: "CANNOT_CONFIRM" } : result;
}
watch(() => [props.date, props.publication] as const, async ([date, publication], _, cleanup) => {
  let active = true;
  cleanup(() => { active = false; });
  clues.value = cards.value = undefined;
  if (!date) return;
  try {
    const [clueResult, cardResult] = await Promise.all([read("stock-clues", date, publication), read("machine-cards", date, publication)]);
    if (active) {
      clues.value = clueResult;
      cards.value = cardResult;
    }
  } catch {
    if (active) clues.value = cards.value = { status: "CANNOT_CONFIRM" };
  }
}, { immediate: true });
</script>

<template>
  <section class="panel" data-testid="v4-workflow-research-companions">
    <h2>研报证据</h2>
    <a href="/research-panel/workbench.html?mode=current">研究看板</a>
    <h3>个股线索 · {{ clues?.count ?? "未确认" }}</h3>
    <p>{{ clues?.status ?? "待读取" }}</p>
    <ul><li v-for="item in clues?.items" :key="item.stock_code">
      <a v-if="stockUrl(item.stock_code)" :href="stockUrl(item.stock_code)">{{ item.stock_name ?? item.stock_code }}</a>
      <span v-else>{{ item.stock_name ?? "名称未确认" }} {{ item.stock_code }}</span>
    </li></ul>
    <h3>机器卡片 · {{ cards?.count ?? "未确认" }}</h3>
    <p>{{ cards?.status ?? "待读取" }}</p>
    <ul><li v-for="item in cards?.items" :key="item.card_id ?? item.document_id">{{ item.title }}</li></ul>
  </section>
</template>
