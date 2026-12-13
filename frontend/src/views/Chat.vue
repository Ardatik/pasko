<script setup lang="ts">
import { caption } from '../composables/caption'

import { ref, computed, nextTick, watch } from 'vue'
import { request, pages, ApiError } from '../api/client'
import type { Message } from '../api/types'
import type { WriteOp as Op } from '../api/routes'
import { useSnapshot, command } from '../composables/cabinet'
import Report from '../components/Report.vue'
import PublicBrief from '../components/PublicBrief.vue'
import type { Prd } from '../api/types'
import Icon from '../components/Icon.vue'
import Diagram from '../components/Diagram.vue'
import ModelPanel from '../components/ModelPanel.vue'
import Status from '../components/Status.vue'
const { id } = defineProps<{ id: string }>(),
  ids = [id],
  text = ref(''),
  title = ref(''),
  tab = ref('tc'),
  selected = ref(''),
  focus = ref(''),
  thread = ref<HTMLElement>(),
  accepted = ref<string[]>([])
const answer = ref(''),
  target = ref(''),
  choice = ref(''),
  doc = ref<Prd>(),
  docError = ref(''),
  publishing = ref(false)
function revealField({ target }: FocusEvent) {
  if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) {
    target.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
}
async function openDoc(key: string) {
  const rev = p.value?.revision
  docError.value = ''
  try {
    const result = await request('A5', [key])
    if (
      rev === p.value?.revision &&
      result.diagnosis_id === p.value?.diagnosis_id &&
      result.proposal_id === data.value?.prds?.proposal_id &&
      result.prd_id === key
    )
      doc.value = result
    else throw Error()
  } catch {
    docError.value = 'Не удалось открыть PRD. Обновите страницу.'
  }
}
async function diagnosis(op: Op, fields: Record<string, unknown> = {}) {
  if (!p.value?.diagnosis_id) return
  const r = await command(op, [p.value.diagnosis_id], { base_revision: p.value.revision, ...fields })
  if (r) {
    answer.value = choice.value = ''
    await refresh()
  }
}
async function read() {
  const p = await request('P3', ids)
  if (
    p.process_id !== id ||
    !['interview', 'diagnosis', 'agreement', 'prds', 'published'].includes(p.stage) ||
    !['idle', 'processing', 'failed'].includes(p.turn.status)
  )
    throw new ApiError(400, 'STATUS', 'Неизвестный этап. Обновите данные.')
  const list = await pages<Message>('P4', ids),
    messages = [...new Map(list.map((m) => [m.message_id, m])).values()].sort(
      (a, b) => a.position - b.position,
    )
  const snapshot = await request('P6', ids),
    model = snapshot.model,
    changes = model ? await request('P14', ids) : null
  if (
    snapshot.process_id !== id ||
    snapshot.revision !== p.revision ||
    (model?.version_id ?? null) !== p.version_id ||
    (changes && (changes.revision !== p.revision || changes.version_id !== p.version_id))
  )
    throw new ApiError(409, 'STALE', 'Версия обновляется')
  let xml = '',
    xmlError = ''
  if (model)
    try {
      xml = await request('P7', [id, model.version_id])
    } catch (e) {
      if (!(e instanceof ApiError && e.code === 'MODEL_NOT_READY')) throw e
      xmlError = 'Схема готовится'
    }
  const did = p.diagnosis_id && p.stage !== 'published' ? [p.diagnosis_id] : null
  const d = did ? await request('D2', did) : null,
    report = d?.report_id && did ? await request('D5', did) : null,
    a = did && p.stage === 'agreement' ? await request('A2', did) : null,
    prds = did && p.stage === 'prds' ? await request('A4', did) : null
  if (
    (d &&
      ![
        'preparing',
        'needs_input',
        'calculating',
        'ready',
        'no_options',
        'incomplete',
        'failed',
        'superseded',
      ].includes(d.status)) ||
    (a &&
      !['empty', 'interpreting', 'clarify', 'preview', 'unattainable', 'confirmed', 'failed'].includes(
        a.status,
      )) ||
    (prds && !['ready', 'generating', 'published', 'failed'].includes(prds.status))
  )
    throw new ApiError(400, 'STATUS', 'Неизвестное состояние. Обновите данные.')
  if (
    (d &&
      (d.process_id !== id ||
        d.version_id !== p.version_id ||
        d.diagnosis_id !== p.diagnosis_id ||
        d.revision !== p.revision)) ||
    (report &&
      (report.version_id !== p.version_id ||
        report.diagnosis_id !== p.diagnosis_id ||
        report.report_id !== d?.report_id)) ||
    (a && (a.revision !== p.revision || a.report_id !== report?.report_id)) ||
    (prds && (prds.revision !== p.revision || prds.diagnosis_id !== p.diagnosis_id))
  )
    throw new ApiError(409, 'STALE', 'Обновите процесс')
  return {
    p,
    messages,
    model,
    changes,
    readiness: snapshot.readiness,
    xml,
    xmlError,
    d,
    report,
    a,
    prds,
    q: d?.question,
    waiting:
      p.turn.status === 'processing' ||
      !!xmlError ||
      (!!d && ['preparing', 'calculating'].includes(d.status)) ||
      a?.status === 'interpreting' ||
      prds?.status === 'generating',
  }
}
const { data, error, loading, refresh } = useSnapshot(read, (v) => v.waiting)
watch(
  () => data.value?.q?.question_id,
  () => {
    const q = data.value?.q
    if (q?.node_id) selected.value = q.node_id
  },
)
const p = computed(() => data.value?.p),
  model = computed(() => data.value?.model),
  can = (a: string) => !loading.value && !error.value && !!p.value?.actions.includes(a)
watch(
  () => p.value?.revision,
  () => {
    doc.value = undefined
    choice.value = ''
  },
)
watch(
  () => p.value?.version_id,
  () => {
    selected.value = ''
    focus.value = ''
    accepted.value = []
  },
)
watch(
  () => data.value?.messages.length,
  async () => {
    await nextTick()
    if (thread.value) thread.value.scrollTop = thread.value.scrollHeight
  },
)
async function act(op: Op, fields: Record<string, unknown> = {}, child?: string) {
  if (!p.value) return
  const r = await command(op, child ? [id, child] : ids, { base_revision: p.value.revision, ...fields })
  if (r) {
    if (op === 'P5') {
      text.value = ''
      focus.value = ''
    }
    await refresh()
  }
}
function modelAct(op: Op, fields: Record<string, unknown> = {}, child?: string) {
  return act(op, { version_id: p.value?.version_id, ...fields }, child)
}
function revise() {
  if (confirm('Потребуется подтвердить схему и передать её заново. Продолжить?')) modelAct('P10')
}
</script>
<template>
  <div class="workwrap">
    <Status :error="error" :loading="loading && !data" @retry="refresh" />
    <main v-if="p?.task_id && publishing" class="center">
      <div class="access">
        <h1>Задача опубликована</h1>
        <p class="number">{{ p.task_id }}</p>
        <div class="actions"><a class="button" :href="'#task/' + p.task_id">Открыть задачу</a></div>
      </div>
    </main>
    <main class="read review-scroll" v-else-if="doc && data?.prds">
      <button class="inline" @click="doc = undefined">К выбору PRD</button>
      <p>
        {{ doc.variant_id }} · {{ caption(doc.target.metric) }} {{ doc.target.op }}
        {{ doc.target.value }}
      </p>
      <h1>Публичная часть</h1>
      <PublicBrief :brief="doc.publication" :xml="doc.fragment_xml" />
      <p class="description">После публикации эти данные увидят исполнители. Проверьте текст и схему.</p>
      <button
        class="button"
        v-if="can('publish_prd') && data.prds.status === 'ready'"
        @click="
          publishing = true;
          diagnosis('A6', { prd_id: doc.prd_id, proposal_id: data.prds.proposal_id })
        "
      >
        Опубликовать задачу
      </button>
    </main>
    <template v-else
      ><div class="tabs" role="group" aria-label="Окно процесса">
        <label><input type="radio" v-model="tab" value="tc" class="tc" />Чат</label
        ><label><input type="radio" v-model="tab" value="ts" class="ts" />Схема</label>
      </div>
      <div v-if="p && data" class="main">
        <div class="chatview">
          <h2>{{ p.title }}</h2>
          <div class="thread" ref="thread" aria-live="polite" @focusin="revealField">
            <div v-if="!data.messages.length" class="extext">
              Опишите, кто участвует в процессе, что делает и чем всё заканчивается.<br /><button
                class="inline"
                @click="text = 'После заявки проверяем реквизиты и отправляем счёт.'"
              >
                Подставить пример <Icon name="right" />
              </button>
            </div>
            <div class="talk">
              <div
                v-for="m in data.messages"
                :key="m.message_id"
                :class="m.role === 'user' ? 'bubble' : 'voice'"
              >
                <div v-if="m.role !== 'user'" class="sender"><Icon name="logo" />ПасКО</div>
                {{ m.text }}
              </div>
              <p class="busy" v-if="p.turn.status === 'processing'">Готовим ответ…</p>
              <p v-if="p.turn.issue">{{ p.turn.issue.message }}</p>
              <button v-if="model" class="mobonly inline" @click="tab = 'ts'">Посмотреть схему</button>
              <div class="stack" v-if="data.changes?.pending">
                <h3>Было → станет</h3>
                {{ data.changes.pending.summary }}
                <p>
                  {{ data.changes.pending.remove.join(', ') }} →
                  {{ data.changes.pending.add_labels.join(', ') }}
                </p>
                <button
                  class="button"
                  v-if="can('accept_change')"
                  @click="modelAct('P15', {}, data.changes.pending.change_id)"
                >
                  Принять замену</button
                ><button
                  class="inline"
                  v-if="can('reject_change')"
                  @click="modelAct('P16', {}, data.changes.pending.change_id)"
                >
                  Отклонить замену
                </button>
              </div>
              <div class="stack" v-if="data.d">
                <p :class="{ busy: data.waiting }">
                  {{ data.d.diagnosis_id }} · {{ caption(data.d.phase) }} · {{ caption(data.d.status) }}
                  {{ data.d.progress?.checked }} {{ data.d.progress?.total }}
                </p>
                <small
                  v-for="i in [
                    ...data.d.issues,
                    ...(data.a?.issues || []),
                    ...(data.prds?.issues || []),
                  ]"
                  >{{ i.message }}</small
                >
                <form
                  class="stack"
                  v-if="data.q && p.actions.includes('answer_question')"
                  @submit.prevent="
                    diagnosis('D3', {
                      question_id: data.q.question_id,
                      ...(data.q.answer_type === 'text' ? { text: answer } : { choice_id: choice }),
                    })
                  "
                >
                  <b>{{ data.q.question_id }} · {{ data.q.node_id }} {{ data.q.prompt }}</b
                  ><textarea
                    v-if="data.q.answer_type === 'text'"
                    aria-label="Ответ"
                    v-model="answer"
                    required
                    maxlength="8000"
                  /><label v-else v-for="c in data.q.choices"
                    ><input type="radio" required :value="c.id" v-model="choice" />{{ c.label }}</label
                  ><button class="button" :disabled="!can('answer_question')">Ответить</button>
                </form>
                <button v-if="can('retry_diagnosis')" class="inline" @click="diagnosis('D4')">
                  Возобновить расчёт
                </button>
                <Report v-if="data.report" :report="data.report" />
                <template v-if="data.report?.complete && can('propose_target')"
                  ><p v-if="data.report.suggestion">{{ data.report.suggestion.text }}</p>
                  <button
                    class="button line"
                    v-if="data.report.suggestion"
                    @click="diagnosis('A1', { report_id: data.report.report_id, source: 'suggestion' })"
                  >
                    Принять ориентир</button
                  ><label>Своя цель<textarea v-model="target" maxlength="8000" /></label
                  ><button
                    class="inline"
                    :disabled="!target.trim()"
                    @click="
                      diagnosis('A1', {
                        report_id: data.report.report_id,
                        source: 'custom',
                        text: target,
                      })
                    "
                  >
                    Предложить цель
                  </button></template
                >
                <template v-if="data.a"
                  ><h3>Согласование цели</h3>
                  <p>{{ data.a.text }} {{ data.a.prompt }}</p>
                  <p v-if="data.a.target">
                    {{ caption(data.a.target.metric) }} {{ data.a.target.op }} {{ data.a.target.value }}
                  </p>
                  <small v-for="limit in data.report?.limits"
                    >{{ caption(limit.metric) }} {{ limit.op }} {{ limit.value }}</small
                  >
                  <p>Подходят: {{ data.a.eligible_variant_ids.join(', ') || '—' }}</p>
                  <button
                    v-if="can('confirm_target') && data.a.status === 'preview'"
                    class="button"
                    @click="
                      diagnosis('A3', { report_id: data.a.report_id, proposal_id: data.a.proposal_id })
                    "
                  >
                    Подтвердить цель и подготовить PRD
                  </button></template
                >
                <template v-if="data.prds"
                  ><h3>Выбор PRD · {{ caption(data.prds.status) }}</h3>
                  <button
                    v-if="can('retry_prds')"
                    @click="
                      diagnosis('A3', {
                        report_id: data.report?.report_id,
                        proposal_id: data.prds.proposal_id,
                      })
                    "
                  >
                    Повторить подготовку PRD
                  </button>
                  <div v-for="item in data.prds.items">
                    <b>{{ item.title }}</b>
                    <p>{{ item.variant_id }} · {{ item.changed_node_ids.join(', ') }}</p>
                    <button class="inline" @click="openDoc(item.prd_id)">Открыть PRD</button>
                  </div>
                  {{ docError }}</template
                >
              </div>
              <div class="stack">
                <details v-if="p.actions.includes('rename_process')">
                  <summary>Переименовать</summary>
                  <input aria-label="Название чата" maxlength="160" v-model="title" /><button
                    class="inline"
                    :disabled="!can('rename_process') || !title.trim()"
                    @click="act('P13', { title })"
                  >
                    Сохранить название
                  </button>
                </details>
                <a v-if="model" :href="'#versions/' + id">История версий</a
                ><button class="inline" v-if="can('revise_model')" @click="revise">
                  Вернуться к редактированию
                </button>
                <a v-if="p.task_id" :href="'#task/' + p.task_id">Открыть задачу № {{ p.task_id }}</a>
              </div>
            </div>
          </div>
          <form
            v-if="p.actions.includes('send_message')"
            class="compose"
            @submit.prevent="act('P5', { text, ...(focus ? { node_id: focus } : {}) })"
          >
            <button type="button" v-if="focus" @click="focus = ''">Шаг {{ focus }} ×</button>
            <div class="field">
              <textarea
                v-model="text"
                rows="1"
                aria-label="Сообщение"
                maxlength="8000"
                autocomplete="off"
                placeholder="Опишите процесс"
                @keydown.enter.exact.prevent="
                  text.trim() &&
                  can('send_message') &&
                  act('P5', { text, ...(focus ? { node_id: focus } : {}) })
                "
              /><button
                aria-label="Отправить"
                :disabled="!can('send_message') || !text.trim()"
                class="round"
              >
                <Icon name="send" /><span class="sr">Отправить</span>
              </button>
            </div>
          </form>
        </div>
        <aside class="sheet">
          <template v-if="model"
            ><Diagram
              :key="model.version_id"
              :xml="data.xml"
              :selected="selected"
              @pick="selected = $event"
              :highlight="data.changes?.added"
              >Схема · {{ model.version_id }}</Diagram
            >
            <div class="scheme-foot">
              <div class="stack facts" @focusin="revealField">
                <p v-if="data.changes?.added.length" class="note">
                  Добавлено: {{ data.changes.added.join(', ') }}
                </p>
                <p v-if="data.xmlError">{{ data.xmlError }}</p>
                <ModelPanel
                  :key="model.version_id"
                  :model="model"
                  :selected="selected"
                  :editable="can('edit_model')"
                  @pick="selected = $event"
                  @clarify="
                    focus = selected;
                    tab = 'tc'
                  "
                  @change="modelAct('P8', { changes: [$event] })"
                />
                <p v-for="n in data.d?.node_decisions">
                  {{ n.node_id }} · {{ caption(n.status) }} {{ n.reason }}
                </p>
                <p v-for="u in data.d?.node_updates">{{ u.node_id }} · {{ u.basis }} {{ u.summary }}</p>
                <small v-for="i in data.d ? [] : data.readiness.issues">{{ i.message }}</small
                ><label v-for="a in model.assumptions"
                  ><input type="checkbox" v-model="accepted" :value="a.id" />{{ a.text }}</label
                >
              </div>
              <button
                class="button"
                v-if="can('confirm_route') && !data.changes?.pending && data.xml"
                :disabled="accepted.length !== model.assumptions.length"
                @click="modelAct('P9', { accepted_assumption_ids: accepted })"
              >
                Подтвердить схему
              </button>
              <button
                class="button"
                v-if="can('start_diagnosis') && model.confirmed && data.readiness.can_prepare"
                @click="
                  modelAct('D1', { purpose: 'optimize' });
                  tab = 'tc'
                "
              >
                Начать диагностику
              </button>
            </div></template
          >
          <div v-else class="canvas">
            <div class="empty-msg">
              <h3>Здесь появится схема</h3>
              <p>Опишите процесс в чате.</p>
            </div>
          </div>
        </aside>
      </div></template
    >
  </div>
</template>
