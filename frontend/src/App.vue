<script setup lang="ts">
import {computed,watchEffect} from 'vue'
import {unavailable,session,checking,buyer,home,route,notice,secret,restore,go,allowed,command,busy,pause,pending,reconcile} from './composables/cabinet'
import {demo,valid} from './api/client'
import Chat from './views/Chat.vue'
import Task from './views/Task.vue'
import Versions from './views/Versions.vue'
import Home from './views/Home.vue';import Auth from './views/Auth.vue';import List from './views/List.vue';import Icon from './components/Icon.vue'
import './styles/study.css';import './styles/app.css'
const page=computed(()=>route.value.split('/')[0]),id=computed(()=>route.value.split('/')[1]||''),landing=computed(()=>!session.value&&!secret.value&&['','home'].includes(route.value))
watchEffect(()=>{if(session.value&&['','home','customer','executor','login'].includes(route.value))go(home.value)})
void restore()
</script><template><section :class="landing?'home':page==='chat'&&session?'work':'outside'">
<header class="bar"><div><a :href="session?'#'+home:'#home'" class="brand"><Icon name="logo"/>ПасКО</a>
<template v-if="session"><a v-if="buyer&&allowed('list_processes')" class="navitem" href="#chats"><Icon name="chat"/>Мои чаты</a><a v-if="allowed('list_tasks')" class="navitem" href="#tasks">Задачи</a><div class="spacer"></div><span class="role">{{buyer?'Заказчик':'Исполнитель'}}</span><button class="exit" :disabled="busy||pending" @click="command('C5',[],{})">Выйти</button></template>
<a v-else-if="landing" href="#login">Войти по коду</a></div></header>
<div v-if="demo" class="demo">ДЕМО · Только вымышленные данные. Без подключения к серверу.</div>
<div class="alert" v-if="notice" role="alert">{{notice}} <button v-if="pending" @click="reconcile">Сверить</button><button v-else-if="!secret" @click="notice='';restore()">Проверить сессию</button> <button v-if="!pending" @click="notice=''">Закрыть</button></div>
<div v-if="checking" class="center"><p class="busy">Проверяем сессию</p></div>
<main v-else-if="unavailable" class="center"><button class="button line" @click="notice='';restore()">Повторить чтение</button></main><template v-else-if="!session"><Home v-if="landing"/><Auth v-else :key="route"/></template>
<fieldset v-else class="cabinet" :disabled="busy||pending||pause" :key="route+session.user_id">
<List v-if="route==='chats'&&buyer&&allowed('list_processes')|| (route==='tasks'||route==='mine'&&!buyer)&&allowed('list_tasks')"/>
<Chat v-else-if="page==='chat'&&buyer&&valid(id)" :id="id"/><Task v-else-if="page==='task'&&valid(id)" :id="id"/><Versions v-else-if="page==='versions'&&buyer&&valid(id)" :id="id"/><main v-else class="center">Нет доступа или страница не найдена.</main></fieldset></section></template>