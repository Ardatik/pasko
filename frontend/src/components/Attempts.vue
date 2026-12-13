<script setup lang="ts">
import { caption } from '../composables/caption'

import { ref, watch, computed } from 'vue'
import { request, pages } from '../api/client'
import type { EstimateRef, Task, Submission, Responses } from '../api/types'
import { command, useSnapshot } from '../composables/cabinet'
import Status from './Status.vue'
import Copy from './Copy.vue'
const { task, estimates } = defineProps<{ task: Task; estimates: EstimateRef[] }>(),
  ids = [task.task_id],
  title = ref(''),
  selected = ref(''),
  token = ref<Responses['T4']>(),
  attempt = ref('')
const can = (a: string) =>
  task.actions.includes(a) && task.sandbox_status === 'ready' && task.state === 'open'
const version = computed(() => estimates.find((e) => e.estimate_id === selected.value))
watch(
  () => estimates,
  (v) => {
    if (!selected.value && v.length) selected.value = v[0].estimate_id
  },
  { immediate: true },
)
const { data, error, loading, refresh } = useSnapshot(
  async () => {
    const list = await pages<Submission>('T3', ids),
      key = attempt.value || list[0]?.submission_id,
      s = key ? await request('T5', [...ids, key]) : null
    if (s && (s.task_id !== task.task_id || s.submission_id !== key)) throw Error()
    const waiting = s?.status === 'running' || s?.status === 'waiting_for_connection'
    const result = s && !waiting ? await request('T14', [...ids, key]) : null
    return { list, s, result, waiting }
  },
  (v) => v.waiting,
)
async function run(mode: string) {
  const e = version.value
  const result = await command('T4', ids, {
    task_revision: task.task_revision,
    mode,
    title: title.value,
    ...(mode === 'evaluation' && e
      ? {
          implementation_id: e.implementation_id,
          estimate_id: e.estimate_id,
          estimate_revision: e.estimate_revision,
        }
      : {}),
  })
  if (result) {
    token.value = result
    attempt.value = result.submission.submission_id
    await refresh()
  }
}
</script>
<template>
  <section class="stack">
    <h2>Мои попытки</h2>
    <div class="stack" v-if="can('run_examples') || can('run_evaluation')">
      <label>Название попытки<input maxlength="160" v-model="title" /></label
      ><button
        class="button line"
        v-if="can('run_examples')"
        :disabled="!title.trim()"
        @click="run('examples')"
      >
        Проверить на примерах</button
      ><template v-if="can('run_evaluation')"
        ><label
          >Расчёт для оценки<select v-model="selected">
            <option v-for="e in estimates" :value="e.estimate_id">
              {{ e.version_label }} · {{ e.estimate_revision }}
            </option>
          </select></label
        ><button class="button" :disabled="!title.trim() || !version" @click="run('evaluation')">
          Запустить оценку
        </button></template
      >
    </div>
    <div class="secret" v-if="token">
      <h3>Временный ключ</h3>
      <small
        >{{ token.submission.title }} · до {{ token.expires_at }}. После закрытия восстановить
        нельзя.</small
      ><strong>{{ token.attempt_token }}</strong
      ><Copy label="Скопировать ключ" :value="token.attempt_token" /><button
        class="inline"
        @click="token = undefined"
      >
        Скрыть ключ
      </button>
    </div>
    <Status :loading="loading" :error="error" @retry="refresh" /><template v-if="data"
      ><p v-if="!data.list.length">Нет попыток</p>
      <button
        class="inline"
        v-for="s in data.list"
        @click="
          attempt = s.submission_id;
          refresh()
        "
      >
        {{ s.title }} · {{ caption(s.mode) }} · {{ caption(s.status) }}</button
      ><template v-if="data.s"
        ><h3>{{ data.s.title }} · {{ caption(data.s.stage || data.s.status) }}</h3>
        <p>{{ data.s.notice }}</p>
        <p>{{ caption(data.result?.eligibility || data.s.eligibility) }}</p>
        <small v-if="data.result"
          >{{ data.result.notice }} · редакция {{ data.result.estimate_revision ?? '—' }}</small
        >
        <p v-for="s in data.result?.stage_summary">
          {{ caption(s.stage) }}: {{ s.passed }} из {{ s.assigned }}, таймаутов {{ s.timed_out }}
        </p>
        <details v-if="data.result?.mode === 'examples'">
          <summary>Подробности примеров</summary>
          <p v-for="d in data.result.details">{{ JSON.stringify(d) }}</p>
        </details></template
      ></template
    >
  </section>
</template>
