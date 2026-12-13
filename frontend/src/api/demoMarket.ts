import type {Choice,Event,Pair,Estimate,Submission,SampleSet,Task,CostInput,RatingRow,Rating} from './types'
import {missing,conflict,now,uuid,page,type Story} from './demoProcess'
import {fragment,brief} from './demoDiagnosis'
import * as fx from './examples'
import type {Op} from './routes'
import type {Payload,Query} from './client'
export interface Cost{owner:string;current:Estimate;history:Estimate[];events:Event[]}
type DemoPair = Pair & {mismatch?: {actual: object; reason: string}}
export interface Attempt{owner:string;sub:Submission;due:number;examples?:DemoPair[]}
export interface Market{members:Record<string,{id:string;active:boolean}>;task:Task;pairs:DemoPair[];due:number;samples:SampleSet;costs:Cost[];attempts:Attempt[];choice:Choice;events:Event[];catalogRating?:Pick<Rating,'target'|'items'>}

function exampleReport(examples: DemoPair[]) {
 const details = examples.map(({ sample_id, step_id, input, output, mismatch }) => ({
  test_id: sample_id, step_id, input: input.value, expected: output.value,
  actual: mismatch?.actual ?? output.value, passed: !mismatch, reason: mismatch?.reason ?? null,
 }))
 const passed = details.filter(d => d.passed).length
 const failed = details.find(d => !d.passed)
 return {
  details,
  notice: failed ? `Демо · ${failed.step_id}: ${failed.reason}` : 'Демо · все открытые примеры пройдены',
  stage_summary: [{stage:'nodes',assigned:details.length,passed,timed_out:0}],
 }
}
export function market(st:Story):Market{const task_id=st.p.task_id||missing();return st.market??={members:{},task:{task_id,title:fx.prd.title,summary:fx.prd.publication.goal,task_revision:1,state:'open',participation_status:null,sandbox_status:'waiting_samples',published_at:now(),actions:[],participation_id:null,notice:null,brief:brief(st)},pairs:[],due:0,samples:{...structuredClone(fx.samples),task_id,process_id:st.p.process_id,revision:st.p.revision},costs:[],attempts:[],choice:{task_id,rating_revision:1,state:'open',selection:null,actions:[]},events:[]}}
export function taskFor(st:Story,user:string):Task{const m=market(st),t=m.task,member=m.members[user],owner=st.owner===user,open=t.state==='open',ready=t.sandbox_status==='ready',actions=['view_fragment','view_rating']
 if(owner){actions.push('view_samples','view_costs','view_selection_history');if(!Object.keys(m.members).length)actions.push('edit_listing')}
 else if(member){actions.push('view_submissions','view_costs');if(member.active){actions.push('withdraw');if(ready)actions.push('view_integration');if(open){actions.push('create_estimate');if(ready)actions.push('run_examples','run_evaluation')}}}
 else if(open)actions.push('join')
 return {...t,actions,participation_id:member?.id||null,participation_status:owner?null:member?.active?'active':member?'withdrawn':'none'}}
function costsEvent(c:Cost,event:string,snapshot_id:string|null=null){c.events.unshift({event,at:now(),estimate_revision:c.current.estimate_revision,reason:c.current.reason,snapshot_id})}
export function taskOp(st:Story,user:string,op:Op,ids:string[],data:Payload|undefined,q:Query){
 const m=market(st),{task:t,choice:c,samples:set}=m,owner=st.owner===user,member=m.members[user],task_id=t.task_id
 if(m.due&&Date.now()>=m.due){m.due=0;t.sandbox_status=set.sandbox_status='ready';t.task_revision++;set.samples_status='completed';set.revision=++st.p.revision
 // Synthetic reference competitor for a manual second-place choice.
 const seed:Cost={owner:'reference',history:[],events:[],current:{...fx.estimate,task_id,estimate_id:uuid(),implementation_id:uuid(),version_label:'А-1',status:'approved',actions:[],implementation_price:'140000'}};m.costs.push(seed);costsEvent(seed,'approved')}
 const view=taskFor(st,user),can=(action:string)=>view.actions.includes(action),b=(data||{}) as Record<string,string|number>&CostInput&Pair
 const change=(action:string)=>{if(!can(action)||Number(b.task_revision??q.task_revision)!==t.task_revision)conflict();t.task_revision++}
 if(op==='T2')return view
 if(op==='T9')return fragment(t.brief.steps)
 if(op==='T10'){change('edit_listing');t.title=String(b.title||t.title);t.summary=String(b.summary||t.summary);return taskFor(st,user)}
 if(op==='T11'){change('join');m.members[user]={id:uuid(),active:true};return taskFor(st,user)}
 if(op==='T13'&&can('view_integration'))return {task_id,sandbox_origin:'demo.invalid',schema_version:'sch1',step_ids:t.brief.steps.map(s=>s.step_id),cost_required:true,notice:'Синтетические результаты. Подключение отключено.'}
 if(owner&&op.startsWith('A')){const pair=m.pairs.find(p=>p.sample_id===ids[1]);if(op==='A7')return set;if(op==='A9')return pair||missing()
 if(Number(b.base_revision??q.base_revision)!==set.revision||!set.actions.includes(({A8:'add_sample',A10:'replace_sample',A11:'delete_sample',A12:'confirm_samples'} as Record<string,string>)[op]))conflict()
 set.revision=++st.p.revision
 if(op==='A12'){set.actions=[];set.samples_status='confirmed';set.sandbox_status=t.sandbox_status='preparing';t.task_revision++;m.due=Date.now()+480;return set}
 if(op==='A11')m.pairs=m.pairs.filter(p=>p!==pair)
 else{const p={step_id:b.step_id,scenario_id:b.scenario_id,input:b.input,output:b.output,sample_id:pair?.sample_id||uuid(),warnings:[]};if(pair)Object.assign(pair,p);else m.pairs.push(p)}
 for(const r of set.requirements)r.accepted_ids=m.pairs.filter(p=>p.scenario_id===r.scenario_id).map(p=>p.sample_id)
 const full=set.requirements.every(r=>!r.required||r.accepted_ids.length);set.samples_status=full?'ready_for_confirmation':m.pairs.length?'partial':'requested';set.actions=['add_sample','replace_sample','delete_sample',...(full?['confirm_samples']:[])];return set}
 const cost=(id:unknown)=>m.costs.find(x=>x.current.estimate_id===id)
 for(const a of m.attempts){const s=a.sub,k=cost(s.estimate_id)
 if(a.due&&Date.now()>=a.due){a.due=0;s.status='evaluated';s.stage=null;s.eligibility='not_applicable';if(k){if(t.state!=='open'){s.eligibility='deferred';continue}if(k.current.status==='declared'){k.current.status='pending';costsEvent(k,'submitted')}s.solution_id=uuid();c.rating_revision++}}
 if(k&&s.status==='evaluated'&&s.eligibility!=='deferred')s.eligibility=k.current.status==='approved'?'eligible':'awaiting_cost'}
 const visible=m.costs.filter(k=>owner?k.current.status!=='declared':k.owner===user)
 if(op==='E1'&&can('view_costs'))return page(visible.map(({current:{actions,reason,lines,locked,currency,implementation_price,...ref}})=>ref))
 if(op==='E2'&&can('create_estimate')){if(b.task_revision!==t.task_revision||visible.some(x=>x.current.version_label===b.version_label))conflict();const {version_label,currency,implementation_price,lines}=b
 const current:Estimate={task_id,implementation_id:uuid(),estimate_id:uuid(),estimate_revision:1,status:'declared',approval_required:true,version_label,currency,implementation_price,lines,actions:[],locked:false,reason:null};const k={current,owner:user,events:[],history:[]};costsEvent(k,'created');m.costs.unshift(k);return current}
 if(op.startsWith('E')){const k=visible.find(k=>k.current.estimate_id===ids[0])||missing(),e=k.current
 if(op==='E7')return page(k.events)
 const editable=!owner&&!e.locked&&member?.active&&t.state==='open',pending=owner&&e.status==='pending'&&!e.locked&&t.state==='open'
 if(op==='E3'){if(q.estimate_revision&&Number(q.estimate_revision)!==e.estimate_revision)return k.history.find(x=>x.estimate_revision===Number(q.estimate_revision))||missing();return {...e,actions:editable?['revise_cost']:pending?['approve_cost','reject_cost']:[]}}
 if(e.estimate_revision!==b.estimate_revision)conflict()
 if(op==='E4'&&editable&&b.version_label===e.version_label){k.history.unshift({...e,status:'superseded',actions:[]});const same=JSON.stringify(e.lines)===JSON.stringify(b.lines)&&e.currency===b.currency
 if(!same&&e.status!=='declared'){e.status='pending';e.reason=null}e.estimate_revision++;e.implementation_price=b.implementation_price;e.currency=b.currency;e.lines=b.lines;costsEvent(k,'revised')}
 else if(pending&&(op==='E5'||op==='E6')){e.status=op==='E5'?'approved':'rejected';e.reason=op==='E6'?String(b.reason):null;costsEvent(k,e.status)}else conflict();c.rating_revision++;return e}
 const mine=m.attempts.filter(x=>x.owner===user).map(x=>x.sub)
 if(op==='T3'&&can('view_submissions'))return page(mine)
 if(op==='T4'&&can('run_'+b.mode)){
 const k=visible.find(k=>k.current.estimate_id===b.estimate_id)?.current;if(t.task_revision!==b.task_revision||b.mode==='evaluation'&&(!k||k.estimate_revision!==b.estimate_revision||k.implementation_id!==b.implementation_id))conflict()
 const submission:Submission={submission_id:uuid(),task_id,title:String(b.title),implementation_id:k?.implementation_id||uuid(),schema_version:'sch1',mode:String(b.mode),status:'running',stage:'nodes',estimate_id:k?.estimate_id??null,estimate_revision:k?.estimate_revision??null,solution_id:null,notice:'Учебный прогон без подключения',eligibility:'pending'};m.attempts.unshift({owner:user,sub:submission,due:Date.now()+600});return {submission,attempt_token:uuid(),expires_at:new Date(Date.now()+60000).toISOString()}}
 if(op==='T5'||op==='T14'){
  const attempt=m.attempts.find(a=>a.owner===user&&a.sub.submission_id===ids[1])||missing()
  const s=attempt.sub
  if(op==='T5')return s
  const result={submission_id:s.submission_id,mode:s.mode,eligibility:s.eligibility,estimate_revision:cost(s.estimate_id)?.current.estimate_revision??null}
  if(s.mode!=='examples')return {...result,stage_summary:fx.results.stage_summary,notice:s.notice,details:null}
  // Only catalog fixtures are public. Never return the customer's private samples.
  const examples=m.catalogRating?(attempt.examples??m.pairs):[{...fx.sample,sample_id:'example',warnings:[]}]
  return {...result,...exampleReport(examples)}
 }
 if(op==='T6'&&m.catalogRating)return {...c,actions:[],objective:fx.rating.objective,...m.catalogRating}
 const rows:{row:RatingRow;k:Cost}[]=[]
 const add=(k:Cost,first:boolean,sub?:Submission)=>{const e=k.current,base=fx.rating.items[first?0:1];rows.push({row:{...base,title:sub?.title||base.title,solution_id:sub?.solution_id||e.implementation_id,estimate_id:e.estimate_id,estimate_revision:e.estimate_revision},k})}
 const seed=m.costs.find(k=>k.owner==='reference');if(seed)add(seed,true)
 for(const a of [...m.attempts].reverse()){if(a.sub.eligibility==='eligible'&&m.members[a.owner]?.active&&!rows.some(x=>x.k.owner===a.owner))add(cost(a.sub.estimate_id)!,rows.length===0,a.sub)}
 const chosen=rows.find(x=>x.row.solution_id===c.selection?.solution_id),selected=chosen?.k.owner===user
 const actions=owner?t.state==='open'?['select_solution']:t.state==='awaiting_confirmation'?['replace_selection']:[]:selected&&t.state==='awaiting_confirmation'?['confirm_readiness']:[]
 const choice={...c,actions,...(chosen&&(selected||owner)?{terms:{estimate_id:chosen.k.current.estimate_id,estimate_revision:chosen.k.current.estimate_revision,implementation_id:chosen.k.current.implementation_id}}:{})}
 if(op==='T6')return {...c,actions,objective:fx.rating.objective,target:fx.rating.target,items:rows.map(({row,k})=>{const {estimate_id,estimate_revision,...rest}=row;return owner||k.owner===user?row:rest}),...(owner&&seed?{below_target:fx.rating.below_target}:{})}
 if(op==='T7')return choice
 if(op==='T17'&&owner)return page(m.events)
 const record=(event:string)=>{if(c.selection)m.events.unshift({...c.selection,event,at:now()})}
 const state=(value:string)=>{c.state=t.state=value;t.task_revision++;c.rating_revision++}
 if(op==='T12'){change('withdraw');if(member.id!==q.participation_id||selected&&q.selection_id!==c.selection?.selection_id)conflict();member.active=false;c.rating_revision++;if(selected){record('withdrawn');c.selection=null;state('open')}return taskFor(st,user)}
 if(b.rating_revision!==c.rating_revision)conflict()
 if(op==='T16'&&actions.includes('confirm_readiness')&&c.selection&&b.selection_id===c.selection.selection_id){c.selection.status='confirmed';state('confirmed');record('confirmed');return c}
 if(op==='T8'&&actions.includes('select_solution')||op==='T15'&&actions.includes('replace_selection')&&b.selection_id===c.selection?.selection_id){const item=rows.find(x=>x.row.solution_id===b.solution_id);if(!item||item.row.estimate_revision!==b.estimate_revision||item===chosen)return conflict();record('replaced');state('awaiting_confirmation');c.selection={selection_id:uuid(),solution_id:item.row.solution_id,status:t.state,selected_at:now(),snapshot_id:uuid()};item.k.current.locked=true;costsEvent(item.k,'frozen',c.selection.snapshot_id);record('selected');return c}
 return missing()}
