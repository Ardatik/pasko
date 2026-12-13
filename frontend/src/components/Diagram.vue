<script setup lang="ts">
import {ref,computed} from 'vue'
const props=defineProps<{xml:string;selected?:string;highlight?:string[]}>();defineEmits<{pick:[string]}>();const scale=ref(1)
const drawing=computed(()=>{
 if(!props.xml||/<!DOCTYPE|<!ENTITY/i.test(props.xml))return
 const doc=new DOMParser().parseFromString(props.xml,'application/xml');if(doc.querySelector('parsererror'))return
 const all=(e:Document|Element,name:string)=>Array.from(e.getElementsByTagNameNS('*',name))
 const num=(e:Element,k:string)=>Number(e.getAttribute(k)??NaN)
 const shapes=all(doc,'BPMNShape').flatMap(el=>{const b=all(el,'Bounds')[0],id=el.getAttribute('bpmnElement')||'',n=doc.getElementById(id);if(!b||!n)return []
 const x=num(b,'x'),y=num(b,'y'),w=num(b,'width'),h=num(b,'height');if(![x,y,w,h].every(Number.isFinite)||w<=0||h<=0)return []
 return [{x,y,w,h,id,label:n.getAttribute('name')||id,kind:n.localName}]})
 if(!shapes.length)return
 const paths=all(doc,'BPMNEdge').map(e=>all(e,'waypoint').map(w=>[num(w,'x'),num(w,'y')]).filter(v=>v.every(Number.isFinite)))
 const xs=shapes.flatMap(s=>[s.x,s.x+s.w]).concat(paths.flat().map(x=>x[0])),ys=shapes.flatMap(s=>[s.y,s.y+s.h]).concat(paths.flat().map(x=>x[1]));const x=Math.min(...xs)-18,y=Math.min(...ys)-12
 return {shapes,paths,view:[x,y,Math.max(...xs)-x+18,Math.max(...ys)-y+35].join(' ')}})
</script><template><div class="scheme-top"><h3><slot>Схема процесса</slot></h3><div class="zoom"><button aria-label="Уменьшить" @click="scale=Math.max(.5,scale-.25)">−</button><button @click="scale=1">Вписать</button><button aria-label="Увеличить" @click="scale=Math.min(4,scale+.25)">+</button></div></div>
<div class="canvas"><svg v-if="drawing" :style="{width:scale*100+'%',height:scale*100+'%',maxHeight:'none',maxWidth:'none'}" :viewBox="drawing.view" role="group" aria-label="BPMN">
<defs><marker id="tip" orient="auto" markerWidth="7" markerHeight="7" refX="6" refY="3"><path d="M0 0 L6 3 L0 6Z" fill="#646471"/></marker></defs>
<polyline v-for="(line,i) in drawing.paths" :key="i" :points="line.map(pt=>pt.join(',')).join(' ')" fill="none" stroke="#646471" stroke-width="2" marker-end="url(#tip)"/>
<g v-for="n in drawing.shapes" :key="n.id" :data-node="n.id" tabindex="0" role="button" :aria-label="n.label" @click="$emit('pick',n.id)" @keydown.enter="$emit('pick',n.id)" :transform="`translate(${n.x+n.w/2},${n.y+n.h/2})`" fill="white" :stroke="selected===n.id||highlight?.includes(n.id)?'#0071e3':'#242429'" :stroke-width="selected===n.id?4:2" style="cursor:pointer"><title>{{n.label}}</title>
<ellipse v-if="n.kind.endsWith('Event')" :rx="n.w/2" :ry="n.h/2" :stroke-width="n.kind==='endEvent'?5:2"/>
<polygon v-else-if="n.kind.endsWith('Gateway')" :points="`0,${-n.h/2} ${n.w/2},0 0,${n.h/2} ${-n.w/2},0`"/>
<rect v-else :x="-n.w/2" :y="-n.h/2" :width="n.w" :height="n.h" rx="10"/>
<text text-anchor="middle" stroke="none" fill="#1d1d1f" :font-size="n.w<70?13:Math.min(18,n.w*1.65/n.label.length)" :y="n.w<70?n.h/2+17:5">{{n.label}}</text></g></svg><p v-else class="note">Нет доступной разметки схемы.</p></div></template>
<style>.zoom button{color:var(--link);min-height:44px;min-width:44px;font-size:15px}.canvas svg g:focus{outline:2px solid var(--blue)}</style>