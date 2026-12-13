<script setup lang="ts">
import { caption } from '../composables/caption'
import Market from '../components/Market.vue'
import Samples from '../components/Samples.vue'
import { ref } from 'vue'
import { request, demo } from '../api/client'
import { useSnapshot, command } from '../composables/cabinet'
import Copy from '../components/Copy.vue'
import PublicBrief from '../components/PublicBrief.vue'
import Status from '../components/Status.vue'
import Icon from '../components/Icon.vue'
const { id } = defineProps<{ id: string }>(),
  ids = [id]
const { data, error, loading, refresh } = useSnapshot(
  async () => {
    const t = await request('T2', ids)
    if (
      t.task_id !== id ||
      !['open', 'awaiting_confirmation', 'confirmed'].includes(t.state) ||
      !['waiting_samples', 'preparing', 'ready', 'failed'].includes(t.sandbox_status)
    )
      throw Error()
    const can = (a: string) => t.actions.includes(a)
    const xml = can('view_fragment') ? await request('T9', ids) : undefined,
      info = can('view_integration') ? await request('T13', ids) : undefined
    if (info?.schema_version === null)
      t.actions = t.actions.filter((a) => !['run_examples', 'run_evaluation'].includes(a))
    return { t, xml, info, can }
  },
  (x) => x.t.sandbox_status === 'preparing',
)
const samples = ref(false),
  title = ref(''),
  summary = ref('')
async function change(op: 'T10' | 'T11' | 'T12', selection_id?: string) {
  if (!data.value) return
  const { task_revision, participation_id } = data.value.t
  const result =
    op === 'T12'
      ? confirm('Отказаться от участия? Выбранное решение будет снято.') &&
        (await command('T12', ids, undefined, {
          task_revision,
          participation_id: participation_id!,
          ...(selection_id ? { selection_id } : {}),
        }))
      : await command(op, ids, {
          task_revision,
          ...(op === 'T10' ? { title: title.value, summary: summary.value } : {}),
        })
  if (result) await refresh()
}
</script>
<template>
  <main class="read">
    <a href="#tasks" class="inline back"><Icon name="back" />К задачам</a
    ><Status :loading="loading" :error="error" @retry="refresh" />
    <template v-if="data"
      ><div class="detailgrid">
        <h1>{{ data.t.title }}</h1>
        <aside class="info">
          <p class="note">Номер задачи</p>
          <div class="number" tabindex="0">{{ id }}</div>
          <Copy class="button" :value="id" label="Скопировать номер" />
          <p class="note" v-if="demo">Демо: песочница не подключена.</p>
          <details>
            <summary class="inline">Как использовать номер</summary>
            <p>
              Передайте номер своей программе. Номер не заменяет временный ключ попытки. Код доступа
              вводите только при входе в кабинет.
            </p>
          </details>
        </aside>
        <p class="description">{{ data.t.summary }}</p>
      </div>
      <div class="stack docblock">
        <p>{{ data.t.notice }} {{ caption(data.t.state) }} · {{ caption(data.t.sandbox_status) }}</p>
        <button class="inline" @click="refresh">Обновить задачу</button>
        <details v-if="data.info">
          <summary>Инструкция подключения</summary>
          <p>
            {{ data.info.sandbox_origin }} · {{ data.info.schema_version ?? 'Ожидайте схему' }} · шаги
            {{ data.info.step_ids.join(', ') }}.
            {{ data.info.cost_required ? 'Расходы учитываются.' : '' }} {{ data.info.notice }}
          </p>
        </details>
      </div>
      <details class="docblock">
        <summary>Требования и схема</summary>
        <PublicBrief :brief="data.t.brief" :xml="data.xml" />
      </details>
      <fieldset class="stack docblock" :disabled="loading || !!error">
        <p v-if="data.t.sandbox_status === 'ready'">Тесты готовы</p>
        <details v-if="data.can('edit_listing')">
          <summary>Изменить подпись каталога</summary>
          <form class="stack" @submit.prevent="change('T10')">
            <input
              aria-label="Название"
              v-model="title"
              required
              placeholder="Новое название"
            /><textarea
              aria-label="Описание"
              v-model="summary"
              required
              placeholder="Новое описание"
            /><button class="button line">Обновить подпись</button>
          </form>
        </details>
        <button class="button" v-if="data.can('join')" @click="change('T11')">Участвовать</button>
        <button class="inline" v-if="data.can('view_samples')" @click="samples = !samples">
          {{ samples ? 'Скрыть образцы' : 'Образцы' }}</button><Samples
          v-if="samples && data.can('view_samples')"
          :id="id"
          @reload="refresh"
        />
        <Market :task="data.t" @reload="refresh" @withdraw="change('T12', $event)" />
      </fieldset>
    </template>
  </main>
</template>
