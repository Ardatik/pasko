<script setup lang="ts">
import { caption } from '../composables/caption'

import { ref, computed, watch } from 'vue'
import type { Model } from '../api/types'
const props = defineProps<{ model: Model; selected: string; editable: boolean }>()
const emit = defineEmits<{ pick: [string]; change: [object]; clarify: [] }>()
const node = computed(() => props.model.nodes.find((n) => n.id === props.selected)),
  label = ref(''),
  lane = ref(''),
  values = ref<Record<string, string>>({}),
  intent = ref(JSON.parse(JSON.stringify(props.model.intent)) as Model['intent'])
watch(
  node,
  (n) => {
    label.value = n?.label || ''
    lane.value = n?.lane || ''
  },
  { immediate: true },
)
for (const f of props.model.facts) values.value[f.fact_id] = f.value ?? ''
</script>
<template>
  <div class="stack">
    <select
      aria-label="Шаг"
      :value="selected"
      @change="emit('pick', ($event.target as HTMLSelectElement).value)"
    >
      <option value="">Весь процесс</option>
      <option v-for="n in model.nodes" :value="n.id">{{ n.label }}</option>
    </select>
    <p v-if="node">{{ node.label }} · {{ node.lane || node.kind }}</p>
    <div v-for="f in model.facts.filter((f) => f.node_id === (selected || null))">
      <b>{{ f.label }}</b>
      <p>{{ f.value ?? 'Неизвестно' }} {{ f.unit }} · {{ caption(f.status) }}</p>
      <small v-for="a in f.sources">{{ a.kind }} {{ a.ref }}: {{ a.excerpt }}</small>
      <form
        v-if="editable"
        @submit.prevent="
          emit('change', {
            kind: 'fact',
            fact_id: f.fact_id,
            value: values[f.fact_id] || null,
            status: values[f.fact_id] ? 'known' : 'unknown',
            unit: f.unit,
          })
        "
      >
        <input aria-label="Значение факта" v-model="values[f.fact_id]" /><button class="inline">
          Сохранить факт
        </button>
      </form>
    </div>
    <template v-if="editable && node"
      ><button class="inline" @click="emit('clarify')">Уточнить шаг в чате</button>
      <details>
        <summary>Изменить шаг</summary>
        <label>Название<input v-model="label" /></label><label>Исполнитель<input v-model="lane" /></label
        ><button
          class="inline"
          :disabled="!label.trim()"
          @click="emit('change', { kind: 'node', node_id: selected, label, ...(lane ? { lane } : {}) })"
        >
          Сохранить шаг
        </button>
      </details></template
    >
    <details>
      <summary>Цель, охват и ограничения</summary>
      <fieldset class="stack" :disabled="!editable">
        <label>Цель<input v-model="intent.objective_text" /></label
        ><label
          >Ограничения, по одному в строке<textarea
            :value="intent.limits_text.join('\n')"
            @input="
              intent.limits_text = ($event.target as HTMLTextAreaElement).value
                .split('\n')
                .filter(Boolean)
            "
          /></label
        ><label
          >Доля заявок с выдачей<select v-model="intent.coverage_decision">
            <option value="pending">Обсудить</option>
            <option value="minimum">Минимум указан в ограничениях</option>
            <option value="declined">Без минимума</option>
          </select></label
        >Не менять:<label v-for="n in model.nodes"
          ><input v-model="intent.locked_node_ids" type="checkbox" :value="n.id" /> {{ n.label }}</label
        ><button v-if="editable" class="inline" @click="emit('change', { kind: 'intent', ...intent })">
          Сохранить цель
        </button>
      </fieldset>
    </details>
  </div>
</template>
