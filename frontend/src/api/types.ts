export type Role='customer'|'executor'
export interface Session {role:Role;user_id:string;workspace_id:string;actions:string[];csrf_token:string}
export interface Page<T>{items:T[];next_cursor:string|null}
export interface Receipt {state:'processing'|'committed'|'rejected';http_status:number|null;body:unknown}
export interface Responses {C1:Session;C2:Receipt;C3:{access_code:string;role:Role;user_id:string};C4:{user_id:string;role:Role};C5:void}
export interface Issue {message:string;code:string;node_id:string|null;field:string|null;scope:string}
export interface Proc{process_id:string;title:string;stage:string;revision:number;version_id:string|null;diagnosis_id:string|null;task_id:string|null;actions:string[];turn:{status:string;message_id:string|null;issue:Issue|null}}
export interface Message {message_id:string;position:number;role:string;text:string;question_id:string|null;created_at:string}
export interface Intent{objective_text:string|null;limits_text:string[];locked_node_ids:string[];coverage_decision:string}
export interface Fact{fact_id:string;node_id:string|null;label:string;value:string|null;unit:string|null;status:string;sources:{kind:string;ref:string;excerpt:string|null}[]}
export interface Model{version_id:string;confirmed:boolean;nodes:{id:string;kind:string;label:string;lane:string|null}[];edges:{id:string;from:string;to:string;label:string|null}[];facts:Fact[];intent:Intent;assumptions:{id:string;text:string;accepted:boolean}[];mode:string;horizon_minutes:string|null;arrival_count:number|null}
export interface Version{version_id:string;created_at:string;confirmed:boolean;current:boolean;diagnoses:{diagnosis_id:string;report_id:string|null;superseded:boolean}[]}
export interface Changes{revision:number;version_id:string|null;added:string[];pending:null|{change_id:string;summary:string;remove:string[];add_labels:string[]}}
export interface Responses{P1:Page<Proc>;P2:Proc;P3:Proc;P4:Page<Message>;P6:{process_id:string;revision:number;model:Model|null;readiness:{can_prepare:boolean;can_confirm:boolean;can_calculate:boolean;issues:Issue[]}};P7:string;P14:Changes;P17:Page<Version>;P18:{version:Version;model:Model}}
export interface Diagnosis {diagnosis_id:string;process_id:string;version_id:string;revision:number;status:string;phase:string;report_id:string|null;question:null|{question_id:string;node_id:string|null;prompt:string;answer_type:string;choices:{id:string;label:string}[]};node_decisions:{node_id:string;status:string;reason:string|null}[];node_updates:{node_id:string;summary:string;basis:string}[];issues:Issue[];progress:{checked:string;total:string|null}|null}
export interface Limit{metric:string;op:string;value:string}
export type Metrics=Record<string,string|null>
export interface Report{report_id:string;diagnosis_id:string;version_id:string;complete:boolean;outcome:string;summary:string;baseline:Metrics|null;currency:string;limits:Limit[];best_by_count:{variant_id:string;metrics:Metrics;summary:string;changed_node_ids:string[]}[];suggestion:{text:string}|null;issues:Issue[]}
export interface Agreement{diagnosis_id:string;report_id:string;revision:number;proposal_id:string|null;status:string;text:string|null;prompt:string|null;target:Limit|null;eligible_variant_ids:string[];issues:Issue[]}
export interface Brief{title:string;goal:string;constraints:string[];steps:{step_id:string;title:string;description:string;input_description:string;output_description:string;scenarios:{scenario_id:string;label:string;required:boolean}[]}[]}
export interface PrdRef{prd_id:string;variant_id:string;title:string;changed_node_ids:string[]}
export interface Prd extends PrdRef{diagnosis_id:string;proposal_id:string;target:Limit;limits:Limit[];publication:Brief;fragment_xml:string}
export interface Task{task_id:string;task_revision:number;state:string;title:string;summary:string;published_at:string;sandbox_status:string;participation_status:string|null;brief:Brief;participation_id:string|null;notice:string|null;actions:string[]}
export interface Responses{D2:Diagnosis;D5:Report;A2:Agreement;A4:{diagnosis_id:string;proposal_id:string;revision:number;status:string;items:PrdRef[];selected_prd_id:string|null;task_id:string|null;issues:Issue[]};A5:Prd;A6:{task_id:string};T2:Task;T9:string;T13:{task_id:string;sandbox_origin:string;schema_version:string|null;step_ids:string[];cost_required:boolean;notice:string|null}}
export interface Requirement{step_id:string;node_id:string;scenario_id:string;instructions:string;required:boolean;input_formats:string[];output_formats:string[];accepted_ids:string[];warnings:string[]}
export interface SampleSet {task_id:string;revision:number;process_id:string;samples_status:string;sandbox_status:string;requirements:Requirement[];actions:string[];issues:Issue[]}
export type Part={format:string;value?:unknown;filename?:string;size_bytes?:number;part?:string}
export interface Pair {input:Part;output:Part;warnings:string[];sample_id:string;step_id:string;scenario_id:string}
export interface EstimateRef{task_id:string;estimate_id:string;estimate_revision:number;implementation_id:string;version_label:string;approval_required:boolean;status:string}
export interface CostInput{version_label:string;currency:string;implementation_price:string;lines:{step_id:string;per_start:string;basis:string;conditions:string}[]}
export interface Estimate extends EstimateRef,CostInput{reason:string|null;actions:string[];locked:boolean}
export interface Submission{submission_id:string;task_id:string;implementation_id:string;title:string;mode:string;schema_version:string;status:string;stage:string|null;estimate_id:string|null;estimate_revision:number|null;eligibility:string;solution_id:string|null;notice:string|null}
export interface Choice{task_id:string;rating_revision:number;state:string;selection:null|{selection_id:string;solution_id:string;status:string;selected_at:string;snapshot_id:string};actions:string[];terms?:{estimate_id:string;estimate_revision:number;implementation_id:string}}
export interface RatingRow{solution_id:string;rank:number;title:string;executor_label:string;value:string;score_label:string;explanation:string|null;estimate_id?:string;estimate_revision?:number}
export interface Rating extends Choice{objective:{metric:string;direction:string};target:Limit;items:RatingRow[];below_target?:{title:string;executor_label:string;value:string|null;explanation:string}[]}
export interface Event{event:string;at:string;snapshot_id:string|null;selection_id?:string;solution_id?:string;estimate_revision?:number;reason?:string|null}
export interface Responses{A7:SampleSet;A9:Pair;E3:Estimate;E2:EstimateRef;E4:EstimateRef;T4:{submission:Submission;attempt_token:string;expires_at:string};T5:Submission;T6:Rating;T7:Choice;T14:{submission_id:string;mode:string;stage_summary:{stage:string;assigned:number;passed:number;timed_out:number}[];details:unknown[]|null;eligibility:string;estimate_revision:number|null;notice:string|null}}
type ProcessRevision={process_id:string;revision:number}
type ModelChange=ProcessRevision&{version_id:string;confirmed:boolean}
type DiagnosisAccepted=ProcessRevision&{diagnosis_id:string;status:string}
type SampleSaved=Pick<SampleSet,'task_id'|'revision'|'samples_status'|'sandbox_status'>&Pick<Pair,'sample_id'|'step_id'|'scenario_id'>
type Membership=Pick<Task,'task_id'|'task_revision'|'participation_id'|'participation_status'|'state'|'sandbox_status'>
export interface Responses {
 P5:ProcessRevision&{message_id:string;status:'processing'};P8:ModelChange;P9:ModelChange;P10:ModelChange;P13:Proc;P15:ModelChange;P16:ModelChange
 D1:DiagnosisAccepted;D3:DiagnosisAccepted;D4:DiagnosisAccepted
 A1:ProcessRevision&{proposal_id:string;status:string};A3:ProcessRevision&{proposal_id:string;status:string};A8:SampleSaved;A10:SampleSaved;A11:SampleSet;A12:Pick<SampleSet,'task_id'|'revision'|'samples_status'|'sandbox_status'>
 T1:Page<Omit<Task,'brief'|'actions'|'notice'|'participation_id'>>;T3:Page<Submission>;T8:Choice;T10:Task;T11:Membership;T12:Membership;T15:Choice;T16:Choice;T17:Page<Event>
 E1:Page<EstimateRef>;E5:EstimateRef;E6:EstimateRef;E7:Page<Event>
}
