<script setup lang="ts">
import { caption } from '../composables/caption'

import { ref, computed } from 'vue'
import { useSnapshot, command } from '../composables/cabinet'
import { demo, request, type Payload } from '../api/client'
import type { Part, Pair } from '../api/types'
import Status from './Status.vue'
const { id } = defineProps<{ id: string }>(),
  ids = [id],
  emit = defineEmits(['reload'])
const { data, error, loading, refresh } = useSnapshot(
  () => request('A7', ids),
  (s) =>
    ['confirmed', 'processing'].includes(s.samples_status) ||
    (s.samples_status === 'requested' && !s.requirements.length),
)
const can = (a: string) => !error.value && data.value?.actions.includes(a),
  selected = ref(''),
  pair = ref<Pair>(),
  warning = ref('')
const sides = ['input', 'output'] as const,
  fields = ref({ input: '', output: '' }),
  formats = ref({ input: '', output: '' }),
  files: Record<string, File | undefined> = {}
const req = computed(
  () =>
    data.value?.requirements.find((r) => r.scenario_id === selected.value) ||
    data.value?.requirements.find((r) => !r.accepted_ids.length) ||
    data.value?.requirements[0],
)
function reset() {
  pair.value = undefined
  selected.value = ''
  fields.value = { input: '', output: '' }
  formats.value = { input: '', output: '' }
  files.input = files.output = undefined
  warning.value = ''
}
async function open(key: string) {
  try {
    const p = await request('A9', [id, key])
    reset()
    pair.value = p
    selected.value = p.scenario_id
    for (const k of sides) {
      fields.value[k] = p[k].format === 'json' ? JSON.stringify(p[k].value) : String(p[k].value ?? '')
      formats.value[k] = p[k].format
    }
  } catch {
    warning.value = 'Не удалось прочитать пару'
  }
}
function example() {
  const sc = req.value?.scenario_id
  const valid = sc === 'sc1' || sc === 'sc3',
    order = { order_ref: valid ? 'demo-7' : null },
    check = { ...order, valid, missing: valid ? [] : ['order_ref'] }
  fields.value = {
    input: JSON.stringify(req.value?.step_id === 's1' ? order : check),
    output: JSON.stringify(req.value?.step_id === 's1' ? check : { sent: valid }),
  }
}
async function save() {
  const r = req.value
  if (!r || !data.value) return
  try {
    const form = new FormData()
    const part = (k: (typeof sides)[number]): Part => {
      const format = formats.value[k] || r[`${k}_formats`][0]
      if (format === 'json') return { format, value: JSON.parse(fields.value[k]) }
      if (format === 'text') return { format, value: fields.value[k] }
      const file = files[k]
      if (!file) throw Error()
      form.set(k + '_file', file)
      return { format, part: k + '_file' }
    }
    const meta = {
      base_revision: data.value.revision,
      step_id: r.step_id,
      scenario_id: r.scenario_id,
      input: part('input'),
      output: part('output'),
    }
    let payload: Payload = meta
    if ([...form.keys()].length) {
      const multipart = new FormData()
      multipart.append('metadata', JSON.stringify(meta))
      form.forEach((v, k) => multipart.append(k, v))
      payload = multipart
    }
    const result = pair.value
      ? await command('A10', [id, pair.value.sample_id], payload)
      : await command('A8', ids, payload)
    if (result) {
      reset()
      await refresh()
    }
  } catch {
    warning.value = 'Проверьте JSON или выберите оба файла.'
  }
}
async function remove() {
  if (
    pair.value &&
    data.value &&
    (await command('A11', [id, pair.value.sample_id], undefined, { base_revision: data.value.revision }))
  ) {
    reset()
    await refresh()
  }
}
async function approve() {
  if (data.value && (await command('A12', ids, { base_revision: data.value.revision }))) {
    reset()
    await refresh()
    emit('reload')
  }
}
</script>
<template>
  <section class="stack">
    <h2>Образцы</h2>
    <Status :loading="loading" :error="error" @retry="refresh" /><template v-if="data"
      ><p>{{ caption(data.samples_status) }}</p>
      <small v-for="i in data.issues">{{ i.message }}</small>
      <div v-for="r in data.requirements">
        <b>{{ r.scenario_id }} · {{ r.instructions }}</b>
        {{ r.required && !r.accepted_ids.length ? 'Нужна пара' : ''
        }}<button v-for="(key, i) in r.accepted_ids" class="inline pair" @click="open(key)">
          Пара {{ i + 1 }}</button
        ><small v-for="msg in r.warnings">{{ msg }}</small>
      </div>
      <p role="alert">{{ warning }}</p>
      <div v-if="pair">
        <p v-for="k in sides">
          {{ k }}: {{ pair[k].value ?? pair[k].filename }} {{ pair[k].size_bytes }}
        </p>
        <p v-for="msg in pair.warnings">{{ msg }}</p>
        <button class="inline" @click="reset">Закрыть пару</button
        ><button class="inline" v-if="can('delete_sample')" @click="remove">Удалить пару</button>
      </div>
      <form
        v-if="req && (pair ? can('replace_sample') : can('add_sample'))"
        class="stack"
        @submit.prevent="save"
      >
        <select
          aria-label="Сценарий"
          :disabled="!!pair"
          :value="req.scenario_id"
          @change="
            reset();
            selected = ($event.target as HTMLSelectElement).value
          "
        >
          <option v-for="r in data.requirements" :value="r.scenario_id">{{ r.instructions }}</option>
        </select>
        <label v-for="k in sides" :key="k + req.scenario_id"
          >{{ k === 'input' ? 'Вход' : 'Выход'
          }}<select
            :value="formats[k] || req[`${k}_formats`][0]"
            @change="formats[k] = ($event.target as HTMLSelectElement).value"
          >
            <option v-for="f in req[`${k}_formats`]">{{ f }}</option></select
          ><textarea
            v-if="['text', 'json'].includes(formats[k] || req[`${k}_formats`][0])"
            required
            v-model="fields[k]" /><input
            v-else
            type="file"
            required
            @change="files[k] = ($event.target as HTMLInputElement).files?.[0]" /></label
        ><button v-if="demo" class="inline" type="button" @click="example">Заполнить пример</button
        ><button class="button line">{{ pair ? 'Заменить пару' : 'Добавить пару' }}</button>
      </form>
      <button
        v-if="can('confirm_samples') && data.samples_status === 'ready_for_confirmation'"
        class="button"
        @click="approve"
      >
        Подтвердить комплект
      </button></template
    >
  </section>
</template>
