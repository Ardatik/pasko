<script setup lang="ts">
import {pages} from '../api/client'
import {buyer,route,command,go,allowed,useSnapshot} from '../composables/cabinet'
import Icon from '../components/Icon.vue';import Status from '../components/Status.vue'
const chats=route.value==='chats',mine=route.value==='mine'
interface Row{title:string;process_id?:string;task_id?:string;summary?:string}
const {data,error,loading,refresh}=useSnapshot(()=>pages<Row>(chats?'P1':'T1',[],chats?{}:{scope:buyer.value?'owned':mine?'participating':'visible'}))
async function create(){const r=await command('P2',[],{}) ;if(r)go('chat/'+r.process_id)}
</script><template><main class="read narrow"><div class="row"><h1>{{chats?'Мои чаты':mine?'Мои задачи':'Задачи'}}</h1><button v-if="chats&&allowed('create_process')" class="button" @click="create"><Icon name="new"/>Новый чат</button><a v-if="!buyer" :href="mine?'#tasks':'#mine'">{{mine?'Все задачи':'Мои задачи'}}</a></div>
<Status :error="error" :loading="loading" @retry="refresh"/><div v-if="data" class="list"><p class="description" v-if="!data.length">{{chats?'Начните первый диалог.':'Задач пока нет.'}}</p><a v-for="r in data" :key="r.process_id||r.task_id" :href="chats?'#chat/'+r.process_id:'#task/'+r.task_id"><div><h2>{{r.title}}</h2><p class="summary" v-if="!chats">№ {{r.task_id}} · {{r.summary}}</p></div><Icon name="right"/></a></div></main></template>