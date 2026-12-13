<script setup lang="ts">
import type { Report } from '../api/types'
defineProps<{ report: Report }>()
const labels: Record<string, string> = {
  throughput: 'Выпуск',
  cost: 'Стоимость',
  quality: 'Качество',
  mean_minutes: 'Минуты',
  issue_probability: 'Охват',
  good_probability: 'Доля годных',
}
</script>
<template>
  <div class="stack">
    <h2>Отчёт</h2>
    <strong v-if="!report.complete">Проверены не все варианты</strong>
    <p>{{ report.summary }} · {{ report.currency }}</p>
    <small v-for="i in report.issues">{{ i.message }}</small>
    <div
      v-for="v in [
        { variant_id: 'База', metrics: report.baseline, summary: '' },
        ...report.best_by_count,
      ]"
      :key="v.variant_id"
    >
      <b>{{ v.variant_id }} {{ v.summary }}</b
      ><small v-for="(value, k) in v.metrics"
        >{{ labels[k] || k }}: {{ value ?? 'не определено' }}
        {{ k === 'cost' ? report.currency : k === 'throughput' ? 'шт./ч' : '' }}</small
      >
    </div>
  </div>
</template>
