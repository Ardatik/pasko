<script setup lang="ts">
import { caption } from '../composables/caption'

import { ref } from 'vue'
import { request, pages } from '../api/client'
import type { Task, Event, RatingRow } from '../api/types'
import { command, useSnapshot } from '../composables/cabinet'
import CostForm from './CostForm.vue'
import Status from './Status.vue'
const { task, id, row, rev } = defineProps<{ task: Task; id: string; row?: RatingRow; rev?: number }>(),
  emit = defineEmits(['reload', 'pick', 'history']),
  reason = ref('')
const { data, error, loading, refresh } = useSnapshot(async () => {
  const e = await request('E3', [id], undefined, rev ? { estimate_revision: rev } : {})
  if (e.task_id !== task.task_id || e.estimate_id !== id || (rev && e.estimate_revision !== rev))
    throw Error()
  return e
})
const history = ref<Event[]>(),
  failure = ref(false)
async function events() {
  try {
    history.value = await pages<Event>('E7', [id])
  } catch {
    failure.value = true
  }
}
async function approve(op: 'E5' | 'E6') {
  if (
    data.value &&
    (await command(op, [id], {
      estimate_revision: data.value.estimate_revision,
      ...(op === 'E6' ? { reason: reason.value } : {}),
    }))
  )
    emit('reload')
}
</script>
<template>
  <Status :loading="loading" :error="error" @retry="refresh" />
  <div v-if="data && !loading && !error" class="stack terms">
    <h3>{{ data.version_label }} · редакция {{ data.estimate_revision }}</h3>
    <p>{{ caption(data.status) }} {{ data.reason }} {{ data.locked ? '· Условия закреплены' : '' }}</p>
    <div v-for="l in data.lines">
      <b>{{ l.step_id }} · {{ l.per_start }} {{ data.currency }} за старт</b>
      <p>{{ l.basis }} · {{ l.conditions }}</p>
    </div>
    <strong>Цена внедрения: {{ data.implementation_price }} {{ data.currency }}</strong>
    <template v-if="row"
      ><p>
        Выбрать «{{ row.title }}» (место {{ row.rank }})? Приём новых попыток закроется. Условия
        фиксируются.
      </p>
      <button
        v-if="
          row.estimate_id === id &&
          row.estimate_revision === data.estimate_revision &&
          (!data.approval_required || data.status === 'approved')
        "
        class="button"
        @click="emit('pick', row)"
      >
        Подтвердить выбор
      </button>
      <p v-else>Обновите рейтинг и сверьте условия.</p></template
    >
    <template v-else-if="!rev"
      ><details v-if="data.actions.includes('revise_cost') && !data.locked">
        <summary>Исправить расходы</summary>
        <CostForm :task="task" :estimate="data" @done="emit('reload', $event)" />
      </details>
      <button class="button" v-if="data.actions.includes('approve_cost')" @click="approve('E5')">
        Подтвердить расходы
      </button>
      <div v-if="data.actions.includes('reject_cost')">
        <label>Причина отклонения<input v-model="reason" /></label
        ><button class="inline" :disabled="!reason.trim()" @click="approve('E6')">
          Отклонить расходы
        </button>
      </div></template
    >
    <button class="inline" @click="events">История расчёта</button>
    <p v-if="failure">История недоступна</p>
    <button v-for="ev in history" class="inline" @click="emit('history', id, ev.estimate_revision)">
      {{ ev.event }} · {{ ev.estimate_revision }} · {{ ev.at }} {{ ev.reason }} {{ ev.snapshot_id }}
    </button>
  </div>
</template>
