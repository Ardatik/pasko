<script setup lang="ts">
defineProps<{ name: string }>();
</script>
<template>
  <svg v-if="name === 'logo'" aria-hidden="true" viewBox="0 0 32 32" fill="currentColor">
    <path
      d="M2 12C2 5 6 2 13 2h7c6 0 10 3.8 10 10 0 6.7-4.3 10.1-10.2 10.1h-7L5 28q-1 .65-1-.8V19C2.5 17 2 15 2 12Z"
    />
    <path
      d="M9 12.9l4.25 4.1L22.5 8"
      fill="none"
      stroke="white"
      stroke-width="2.85"
      stroke-linecap="round"
      stroke-linejoin="round"
    /></svg
  ><svg
    v-if="name === 'chat'"
    aria-hidden="true"
    viewBox="0 0 24 24"
    width="1.15em"
    height="1.15em"
    fill="none"
    stroke="currentColor"
    stroke-linecap="round"
    stroke-linejoin="round"
    stroke-width="1.8"
  >
    <path d="M6 4h12q4 0 4 4v6q0 4-4 4H9l-5 3v-3q-2-1-2-4V8q0-4 4-4Z" /></svg
  ><svg
    v-if="name === 'right'"
    aria-hidden="true"
    viewBox="0 0 24 24"
    width="1.15em"
    height="1.15em"
    fill="none"
    stroke="currentColor"
    stroke-linecap="round"
    stroke-linejoin="round"
    stroke-width="1.8"
  >
    <path d="M9 5l7 7-7 7" /></svg
  ><svg
    v-if="name === 'send'"
    aria-hidden="true"
    viewBox="0 0 24 24"
    width="24px"
    height="24px"
    fill="none"
    stroke="currentColor"
    stroke-linecap="round"
    stroke-linejoin="round"
    stroke-width="2.2"
  >
    <path d="M12 20V4m-7 7 7-7 7 7" /></svg
  ><svg
    v-if="name === 'new'"
    aria-hidden="true"
    viewBox="0 0 24 24"
    width="1.15em"
    height="1.15em"
    fill="none"
    stroke="currentColor"
    stroke-linecap="round"
    stroke-linejoin="round"
    stroke-width="1.8"
  >
    <path d="M20 13v5q0 3-3 3H6q-3 0-3-3V7q0-3 3-3h5m-2 8 10-10 3 3-10 10-4 1Z" /></svg
  ><svg
    v-if="name === 'back'"
    aria-hidden="true"
    viewBox="0 0 24 24"
    width="1.15em"
    height="1.15em"
    fill="none"
    stroke="currentColor"
    stroke-linecap="round"
    stroke-linejoin="round"
    stroke-width="1.8"
  >
    <path d="M15 5l-7 7 7 7" /></svg
  ><svg
    v-if="name === 'copy'"
    aria-hidden="true"
    viewBox="0 0 24 24"
    width="1.15em"
    height="1.15em"
    fill="none"
    stroke="currentColor"
    stroke-linecap="round"
    stroke-linejoin="round"
    stroke-width="1.8"
  >
    <path d="M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2M5 16q-2 0-2-2V5q0-2 2-2h9q2 0 2 2" />
  </svg>
</template>
