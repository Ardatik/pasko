<script setup lang="ts">
import { caption } from '../composables/caption'

import { ref, watch } from 'vue'
import type { Task, EstimateRef, RatingRow, Event } from '../api/types'
import { request, pages } from '../api/client'
import { buyer, useSnapshot, command } from '../composables/cabinet'
import CostForm from './CostForm.vue'
import Costs from './Costs.vue'
import Attempts from './Attempts.vue'
import Status from './Status.vue'
const props = defineProps<{ task: Task }>(),
  emit = defineEmits(['reload', 'withdraw']),
  ids = [props.task.task_id],
  can = (a: string) => props.task.actions.includes(a)
const active = ref(''),
  creating = ref(false),
  pick = ref<RatingRow>(),
  rev = ref<number>()
const { data, error, loading, refresh } = useSnapshot(async () => {
  const estimates = can('view_costs') ? await pages<EstimateRef>('E1', ids) : []
  const rating = can('view_rating') ? await request('T6', ids) : null,
    choice = rating ? await request('T7', ids) : null
  if (
    rating &&
    choice &&
    (rating.task_id !== ids[0] ||
      choice.task_id !== ids[0] ||
      rating.rating_revision !== choice.rating_revision ||
      rating.selection?.selection_id !== choice.selection?.selection_id)
  )
    throw Error()
  const events = can('view_selection_history') ? await pages<Event>('T17', ids) : []
  return { estimates, rating, choice, events }
})
function open(id = '', version?: number, row?: RatingRow) {
  active.value = id
  rev.value = version
  pick.value = row
  creating.value = false
}
watch(
  () => props.task,
  () => {
    open()
    refresh()
  },
)
async function reload() {
  open()
  await refresh()
}
const choiceCan = (a: string) =>
  !!data.value?.choice?.actions.includes(a) && !!data.value.rating?.actions.includes(a)
async function choose(row: RatingRow) {
  const c = data.value?.choice
  if (!c || !row.estimate_revision || row.solution_id !== pick.value?.solution_id) return
  if (
    await command(c.selection ? 'T15' : 'T8', ids, {
      rating_revision: c.rating_revision,
      solution_id: row.solution_id,
      estimate_revision: row.estimate_revision,
      ...(c.selection ? { selection_id: c.selection.selection_id } : {}),
    })
  ) {
    open()
    emit('reload')
  }
}
async function ready() {
  const c = data.value?.choice
  if (
    c?.selection &&
    (await command('T16', ids, {
      selection_id: c.selection.selection_id,
      rating_revision: c.rating_revision,
    }))
  )
    emit('reload')
}
</script>
<template>
  <Status :loading="loading" :error="error" @retry="refresh" />
  <fieldset class="stack" :disabled="!!error || loading" v-if="data">
    <template v-if="can('view_costs')"
      ><h2>Расходы</h2>
      <p v-if="!data.estimates.length">Расчётов пока нет.</p>
      <button v-for="e in data.estimates" class="inline" @click="open(e.estimate_id)">
        {{ e.version_label }} · {{ caption(e.status) }}
      </button>
      <button
        class="inline"
        v-if="can('create_estimate')"
        @click="
          open();
          creating = true
        "
      >
        Новая версия</button
      ><CostForm v-if="creating && can('create_estimate')" :task="task" @done="reload" />
      <Costs
        v-if="active && !pick"
        :key="active + ':' + rev"
        :task="task"
        :id="active"
        :rev="rev"
        @history="open"
        @reload="reload"
    /></template>
    <Attempts v-if="can('view_submissions')" :task="task" :estimates="data.estimates" />
    <template v-if="data.rating && data.choice"
      ><h2>Рейтинг</h2>
      <p>
        {{ caption(data.rating.target.metric) }} {{ data.rating.target.op }}
        {{ data.rating.target.value }}
      </p>
      <p v-if="!data.rating.items.length">Пока нет допущенных решений.</p>
      <article class="rank" v-for="r in data.rating.items" :key="r.solution_id">
        <div class="row">
          <b>{{
            data.choice.selection?.solution_id === r.solution_id
              ? 'Выбрано · место ' + r.rank
              : 'Место ' + r.rank
          }}</b
          ><strong>{{ r.score_label }}</strong>
        </div>
        <p>{{ r.title }} · {{ r.executor_label }}</p>
        <small>{{ r.explanation }}</small>
        <button
          v-if="
            buyer &&
            r.estimate_id &&
            r.estimate_revision &&
            r.solution_id !== data.choice.selection?.solution_id &&
            (choiceCan('select_solution') || choiceCan('replace_selection'))
          "
          class="inline"
          @click="open(r.estimate_id, undefined, r)"
        >
          Условия · место {{ r.rank }}
        </button>
        <Costs
          v-if="pick?.solution_id === r.solution_id && active"
          :key="active + data.rating.rating_revision"
          :id="active"
          :task="task"
          :row="r"
          @pick="choose"
          @history="open"
        />
      </article>
      <template v-if="data.choice.selection"
        ><h3>
          {{
            data.choice.selection.status === 'confirmed'
              ? 'Готовность подтверждена'
              : 'Ожидаем подтверждения'
          }}
        </h3>
        <button
          v-if="data.choice.terms"
          class="inline"
          @click="open(data.choice.terms.estimate_id, data.choice.terms.estimate_revision)"
        >
          Закреплённые условия</button
        ><button class="button" v-if="choiceCan('confirm_readiness')" @click="ready">
          Подтвердить готовность
        </button></template
      >
      <details v-if="buyer && data.rating.below_target?.length">
        <summary>Ниже цели · без места</summary>
        <p v-for="r in data.rating.below_target">
          {{ r.title }} · {{ r.value ?? '—' }} · {{ r.explanation }}
        </p>
      </details>
      <details v-if="data.events.length">
        <summary>История выбора</summary>
        <p v-for="e in data.events">
          {{ e.at }} · {{ e.event }} · {{ e.solution_id }} · {{ e.snapshot_id }}
        </p>
      </details></template
    >
    <button
      class="inline"
      v-if="can('withdraw')"
      @click="emit('withdraw', data.choice?.terms ? data.choice.selection?.selection_id : undefined)"
    >
      Отказаться от участия
    </button>
    <p v-if="task.participation_status === 'withdrawn'">Участие завершено</p>
  </fieldset>
</template>
