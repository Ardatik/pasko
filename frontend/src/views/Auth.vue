<script setup lang="ts">
import {ref} from 'vue'
import {auth,secret,restore,route,busy,pause} from '../composables/cabinet'
import Copy from '../components/Copy.vue';import Icon from '../components/Icon.vue'
const code=ref('');function login(){void auth(undefined,code.value);code.value=''}
</script><template><main class="center"><div class="access"><div class="emblem"><Icon name="logo"/></div>
<template v-if="secret"><h1>Сохраните код</h1><div class="secret"><strong>{{secret}}</strong><Copy :value="secret" label="Скопировать код"/><p class="note">Показываем один раз. Восстановить код нельзя.</p></div><div class="actions"><button class="button" @click="restore">Продолжить</button></div></template>
<template v-else><h1>Вход в ПасКО</h1><p class="lead">{{route==='customer'?'Заказчик':route==='executor'?'Исполнитель':'Войдите, чтобы продолжить'}}</p>
<form class="form" autocomplete="off" @submit.prevent="login"><label for="code">Код доступа</label><input id="code" type="password" v-model="code" required placeholder="Введите код" autocomplete="off"><button class="button" :disabled="busy||pause||!code.trim()">Войти</button></form>
<div class="auth-links"><button class="inline" v-if="route==='customer'||route==='executor'" :disabled="busy||pause" @click="auth(route==='customer'?'customer':'executor')">Нет кода</button><a href="#home">Выбрать роль</a></div><small>«Нет кода» создаёт профиль. Изменить роль нельзя.</small></template>
</div></main></template>