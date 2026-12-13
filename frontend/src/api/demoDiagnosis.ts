import * as fx from './examples'
import {conflict,missing,say,xml,type Story} from './demoProcess'
import type {Op} from './routes'
import type {Payload} from './client'
export type Run={diagnosis_id:string;version_id:string;report_id:string|null;status:string;target?:string;proposal?:string;coverage?:boolean;question?:'cost'|'coverage'}
export const fragment=(steps=fx.prd.publication.steps)=>xml(
 steps.map(s=>({id:s.step_id,kind:'task',label:s.title,lane:null})),
 steps.slice(1).map((s,i)=>({id:`path${i+1}`,from:steps[i].step_id,to:s.step_id,label:null})))
export function brief(st:Story){const doc=structuredClone(fx.prd.publication);if(st.run?.coverage)doc.constraints.push('Выдача минимум по 90 % заявок.');return doc}
export function diag(st:Story,op:Op,id:string,b?:Payload){const {p,versions}=st,m=versions[0].model
 const body=b as {base_revision:number;version_id:string;question_id:string;text:string;choice_id:string;source:string;proposal_id:string;prd_id:string;report_id:string}
 const act=(action:string)=>{if(!p.actions.includes(action)||body.base_revision!==p.revision)conflict();p.revision++}
 const later=()=>{st.due=Date.now()+400;p.actions=['revise_model']}
 if(op==='D1'){act('start_diagnosis');if(body.version_id!==m.version_id)conflict();p.stage='diagnosis';p.diagnosis_id=versions.length===1?'d'+p.process_id.slice(1):'d'+p.process_id.slice(1)+'_'+versions.length;st.run={diagnosis_id:p.diagnosis_id,version_id:m.version_id,report_id:null,status:'preparing',question:m.facts[0].value?'coverage':'cost'};versions[0].version.diagnoses.push({diagnosis_id:p.diagnosis_id,report_id:null,superseded:false});later();return {...st.run,process_id:p.process_id,revision:p.revision}}
 if(op==='D5'){const v=versions.find(v=>v.version.diagnoses.some(d=>d.diagnosis_id===id&&d.report_id))||missing();return {...fx.report,limits:[...fx.report.limits,...(v.version.diagnoses[0]?.diagnosis_id===st.run?.diagnosis_id&&st.run?.coverage?[{metric:'issue_probability',op:'>=',value:'0.9'}]:[])],diagnosis_id:id,version_id:v.model.version_id,report_id:'r'+id}}
 const r=st.run||missing(),{diagnosis_id,version_id,report_id}=r
 const q=r.question==='cost'?fx.diagnosis.question:{question_id:'coverage',node_id:null,kind:'coverage',prompt:'Ввести минимум выдачи по всем заявкам? Это не качество выданных счетов.',answer_type:'choice',choices:[{id:'no',label:'Без дополнительного минимума'},{id:'yes',label:'Минимум 90 %'}]}
 if(op==='P3'&&st.due&&Date.now()>=st.due&&p.diagnosis_id){st.due=0;p.revision++;const actions=['revise_model'];if(p.stage==='diagnosis'){
 if(r.question==='cost'||r.question==='coverage'&&m.intent.coverage_decision==='pending'){r.status='needs_input';say(st,q.prompt,'assistant',q.question_id);actions.push('answer_question')}
 else{r.status='ready';r.report_id=versions[0].version.diagnoses[0].report_id='r'+diagnosis_id;actions.push('propose_target')}}
 else if(p.stage==='agreement'){r.status=r.target?'preview':'clarify';actions.push('propose_target');if(r.target)actions.push('confirm_target')}
 else if(p.stage==='prds'){r.status='ready';actions.push('publish_prd')}p.actions=actions;return}
 if(op==='P3')return
 const base={diagnosis_id,revision:p.revision,proposal_id:r.proposal,status:r.status},docId='prd'+diagnosis_id
 switch(op){case 'D2':return {...fx.diagnosis,diagnosis_id,process_id:p.process_id,version_id,revision:p.revision,report_id,status:report_id?'ready':r.status,phase:report_id?'finished':'translation',question:r.status==='needs_input'?q:null,node_decisions:r.status==='needs_input'&&r.question==='cost'?fx.diagnosis.node_decisions:[],issues:[]}
 case 'D4':act('retry_diagnosis');r.status='preparing';later();break
 case 'D3':act('answer_question');if(body.question_id!==q.question_id)conflict();say(st,body.text||q.choices.find(c=>c.id===body.choice_id)?.label||'','user',q.question_id);if(q.question_id==='coverage'&&body.choice_id==='yes')r.coverage=true;r.question=r.question==='cost'?'coverage':undefined;r.status='preparing';later();break
 case 'A1':act('propose_target');if(body.report_id!==report_id)conflict();p.stage='agreement';r.proposal='a'+p.revision;r.target=body.source==='suggestion'||/\b9\b/.test(body.text)?'9':undefined;r.status='interpreting';later();break
 case 'A2':return {...fx.proposal,...base,report_id,...(!r.target?{target:null,text:null,prompt:'Учебный сценарий: укажите 9 минут или примите ориентир.',eligible_variant_ids:[]}:{})}
 case 'A3':act('confirm_target');if(body.proposal_id!==r.proposal||body.report_id!==report_id)conflict();p.stage='prds';r.status='generating';later();break
 case 'A4':return {...fx.prds,...base,items:r.status==='generating'?[]:[{...fx.prds.items[0],prd_id:docId}],task_id:p.task_id,selected_prd_id:p.task_id?docId:null}
 case 'A5':return {...fx.prd,publication:brief(st),prd_id:docId,diagnosis_id,proposal_id:r.proposal,fragment_xml:fragment()}
 case 'A6':act('publish_prd');if(body.proposal_id!==r.proposal||body.prd_id!==docId)conflict();p.stage='published';r.status='published';p.task_id='t'+p.process_id.slice(1);p.actions=[];return {...fx.prds,task_id:p.task_id,process_id:p.process_id,revision:p.revision,selected_prd_id:docId}
 default:return missing()}
 return {diagnosis_id,revision:p.revision,process_id:p.process_id,status:r.status,proposal_id:r.proposal}}
