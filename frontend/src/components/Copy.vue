<script setup lang="ts">
import {ref} from 'vue'
import Icon from './Icon.vue'
defineOptions({inheritAttrs:false});const props=defineProps<{value:string,label:string}>(),state=ref('')
async function copy(){try{await navigator.clipboard.writeText(props.value);state.value='Скопировано'}catch{state.value='Выделите и скопируйте вручную.'}}
</script><template><button v-bind="$attrs" type="button" class="inline" @click="copy"><Icon name="copy"/>{{label}}</button><p v-if="state" class="note" role="status">{{state}}</p></template>