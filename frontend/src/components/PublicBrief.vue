<script setup lang="ts">
import { demo } from '../api/client'
import type { Brief } from '../api/types'
import Diagram from './Diagram.vue'
const props = defineProps<{ brief: Brief; xml?: string }>()
const fragmentHeight = () =>
  demo && props.brief.steps.length > 2 ? `${120 + 96 * props.brief.steps.length}px` : '360px'
</script>
<template>
  <article class="stack docblock">
    <h2>{{ brief.title }}</h2>
    <p>{{ brief.goal }}</p>
    <p v-for="limit in brief.constraints">{{ limit }}</p>
    <div v-if="xml" class="sheet fragment"><Diagram :xml="xml">Публичный фрагмент</Diagram></div>
    <div v-for="s in brief.steps" :key="s.step_id">
      <h3>{{ s.step_id }} · {{ s.title }}</h3>
      <p>{{ s.description }}</p>
      <p>
        Вход: {{ s.input_description }}
        <br />
        Выход: {{ s.output_description }}
      </p>
      <small v-for="sc in s.scenarios">
        {{ sc.scenario_id }} · {{ sc.label }}{{ sc.required ? ' · обязательно' : '' }}
      </small>
    </div>
  </article>
</template>
<style>
.fragment {
  height: v-bind('fragmentHeight()');
  border-radius: 14px;
}
.fragment .scheme-top {
  margin: 0 18px;
}
</style>
