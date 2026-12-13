"""Backend owns the process row, dialogue, outbox, approvals and command receipts."""
from datetime import UTC, datetime
from uuid import uuid4
import re
import secrets
import json
from urllib.error import URLError

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from fastapi import FastAPI,Request
from fastapi.responses import JSONResponse, Response
from app import contracts as c
from . import inputs, reports
from app.text import ID_PATTERN,is_visible_text

BASE="/api/ui/v1"
AI="/api/v2/runs"


def uid():
    return uuid4().hex


class Refusal(Exception):
    def __init__(self,status,code):
        self.status=status
        self.code=code


def check(ok,code="INVALID_REQUEST",status=422):
    if not ok:
        raise Refusal(status,code)


def current(p):
    return [p["version_id"],p["input_revision"]]


def save(db,p):
    db.execute("""UPDATE diagnostic_processes SET revision=%s,diagnosis_id=%s,state=%s
                  WHERE process_id=%s""",(p["revision"],p["diagnosis_id"],Jsonb(p["state"]),p["process_id"]))


def message(s,role,text,qid=None):
    messages=s.setdefault("messages",[])
    messages.append(dict(message_id=uid(),role=role,text=text,position=len(messages)+1,
                         created_at=datetime.now(UTC).isoformat(),question_id=qid))


def ask(s,kind,prompt,choices=(),node_id=None):
    q=dict(question_id=uid(),kind=kind,node_id=node_id,prompt=prompt,
           answer_type="choice" if choices else "text",choices=[dict(id=k,label=v) for k,v in choices])
    s.update(status="needs_input",question=q)
    message(s,"assistant",prompt,q["question_id"])


def assignments(p,task):
    s=p["state"]
    snap=p["snapshot"]
    ids=[n["id"] for n in snap["model"]["nodes"] if n["kind"]=="task"]
    data={k:snap[k] for k in ("model","evidence","protections")}
    data.update(answers=s["answers"],subject_ids=ids)
    if task=="assess":
        if s.get("decisions"):
            data["previous"]=s["decisions"]
        return "blocker","blocking",data
    if task=="propose":
        allowed=[d for d in s["decisions"] if d["status"]=="allowed"]
        subjects=[d["node_id"] for d in allowed]
        c.require(subjects and not set(subjects).intersection(snap["model"]["intent"]["locked_node_ids"]))
        c.require(s["confirmed_scope"]==s["scope_id"] and current(p)==s["base"])
        data.update(scope_id=s["scope_id"],decisions=allowed,subject_ids=subjects)
        return "variator","variation",data
    if task=="prepare":
        c.require(current(p)==s["base"])
        if s["purpose"]=="optimize":
            c.require(s["confirmed_scope"] and s["confirmed_scope"]==s["scope_id"])
        data.update(scope_id=s["confirmed_scope"],purpose=s["purpose"],decisions=s["decisions"],
                    families=s.get("families",[]),dependencies=s.get("dependencies",[]))
        return "translator","translation",data
    if task in ("explain","interpret_target"):
        report=s["selection"]
        c.require(report["complete"] and current(p)==s["base"])
        details={"report":report}
        if task=="interpret_target":
            details.update(proposal_id=s["agreement"]["proposal_id"],text=s["target_text"])
        return "translator","selection",details
    raise ValueError("unsupported operation")


def schedule(db,p,task):
    s=p["state"]
    agent,phase,payload=assignments(p,task)
    run=uid()
    db.execute("""INSERT INTO diagnostic_inputs
       (run_id,input_id,agent_id,task,profile_id,dialog_id,process_id,diagnosis_id,version_id,input_revision,payload)
       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
       (run,uid(),agent,task,p["profile_id"],p["dialog_id"],p["process_id"],p["diagnosis_id"],*current(p),Jsonb(payload)))
    s.update(expected=run,task=task,phase=phase,question=None,status="preparing",issues=[])


def apply(db,p,i,result):
    s=p["state"]
    cmd=c.Command.model_validate({k:i[k] for k in c.Command.model_fields})
    payload=i["payload"]
    task=i["task"]
    inp,out=schemas(task)
    parsed=inp.model_validate(payload)
    c.check_input(parsed)
    reply=c.check_output(cmd,parsed,result,out)
    if task=="assess":
        locks={x["node_id"]:x for x in p["snapshot"]["protections"]}
        decisions=reply.data["decisions"]
        for d in decisions:
            ban=locks.get(d["node_id"])
            if ban:
                c.require(d["status"]=="blocked" and d["source"]=="customer" and
                          set(ban["evidence_ids"])<=set(d["evidence_ids"]))
            else:
                c.require(d["source"]=="system")
        s.update(decisions=decisions,scope_id=None,confirmed_scope=None)
    if task=="interpret_target":
        a=s["agreement"]
        c.require(parsed.proposal_id==a["proposal_id"] and parsed.report.report_id==a["report_id"])
        if reply.questions:
            a.update(status="clarify",prompt=reply.questions[0].prompt)
        else:
            reports.preview(s,reply.data["target"])
        s.update(phase="finished",status="ready")
        return
    if task=="explain":
        c.require(not reply.questions and parsed.report.report_id==s["selection"]["report_id"])
        s["report"]["summary"]=reply.text
        message(s,"assistant",reply.text)
        status="ready" if parsed.report.outcome in ("baseline","ranked") else "no_options"
        s.update(phase="finished",status=status)
        return
    if reply.questions:
        q=reply.questions[0]
        ask(s,q.kind,q.prompt,node_id=q.node_id)
        return
    if task=="propose":
        c.require(parsed.scope_id==s["confirmed_scope"]==s["scope_id"])
        s.update(families=reply.data["families"],dependencies=reply.data["dependencies"])
        schedule(db,p,"prepare")
    elif task=="prepare":
        c.require(parsed.scope_id==s["confirmed_scope"] and parsed.purpose==s["purpose"])
        translation=c.Translation.model_validate(reply.data)
        package,versions=inputs.prepare(p["snapshot"], parsed,translation)
        s.update(phase="calculation",status="calculating",package=package,version_map=versions,
                 objective=reply.data["objective"],translation=reply.data,calculation_id=uid())
    elif task=="assess":
        s["scope_id"]=uid()
        choices=[("review","Пересмотреть")]
        if any(d["status"]=="allowed" for d in decisions):
            choices.insert(0,("confirm","Подтверждаю область"))
        ask(s,"confirm_scope","Подтвердить область изменений?" if len(choices)>1 else "Нет доступных изменений. Пересмотреть?",choices)


def accept_report(dsn,calculation_id,selection):
    """Internal handoff from the trusted M1 selection owner, never an HTTP upload.

    The report is the D5 projection defined in 04, not a raw solutions page.
    A stale calculation cannot attach results to a retried or superseded input.
    """
    report=c.Report.model_validate(selection)
    with psycopg.connect(dsn,row_factory=dict_row) as db:
        p=db.execute("""SELECT * FROM diagnostic_processes
                        WHERE active AND diagnosis_id=%s FOR UPDATE""",(report.diagnosis_id,)).fetchone()
        if not p:
            return "stale"
        s=p["state"]
        if not calculation_id or s.get("calculation_id")!=calculation_id or current(p)!=s["base"]:
            return "stale"
        if s.get("selection"):
            return "duplicate" if s["selection"]==report.model_dump() else "conflict"
        if s["status"]!="calculating" or s.get("expected"):
            return "stale"
        eligible=reports.verify(report,p)
        s["selection"]=report.model_dump()
        s["report"]=dict(s["selection"],eligible_node_ids=eligible,
            summary="Пояснение готовится." if report.complete else "Проверены не все варианты.")
        if report.complete:
            schedule(db,p,"explain")
        else:
            s.update(status="incomplete",issues=s["selection"]["issues"])
        p["revision"]+=1
        save(db,p)
        return "applied"


def schemas(task):
    return c.TASKS[task][1:]


def tick(dsn,ai):
    # No transaction crosses HTTP. Outbox rows are idempotent by run_id.
    with psycopg.connect(dsn,row_factory=dict_row) as db:
        i=db.execute("""SELECT i.* FROM diagnostic_inputs i JOIN diagnostic_processes p USING(process_id)
               WHERE i.receipt IS NULL AND p.active AND i.next_poll<=now()
               ORDER BY i.next_poll,i.run_id LIMIT 1""").fetchone()
    if not i:
        return "idle"
    run=i["run_id"]
    poll=i["delivery"]=="poll"
    try:
        r=(ai.get(AI+"/"+run,params={k:i[k] for k in ("profile_id","dialog_id")}) if poll else
           ai.post(AI,json={k:i[k] for k in c.Command.model_fields}))
        code,body=r.status_code,r.json()
        delay=r.headers.get("Retry-After", "1")
    except (TimeoutError,ConnectionError,URLError,ValueError):
        code,body,delay=503,{},"1"
    with psycopg.connect(dsn,row_factory=dict_row) as db:
        p=db.execute("SELECT * FROM diagnostic_processes WHERE process_id=%s AND active FOR UPDATE",(i["process_id"],)).fetchone()
        if not p or p["state"].get("expected")!=run:
            if p:
                db.execute("""UPDATE diagnostic_inputs SET delivery='superseded',receipt=%s
                              WHERE run_id=%s AND receipt IS NULL""",(Jsonb({"outcome":"superseded"}),run))
            return "stale"
        s=p["state"]
        if current(p)!=s["base"] or p["diagnosis_id"]!=i["diagnosis_id"]:
            s.update(status="superseded",question=None)
        elif code>=500 or code==429 or (code==404 and poll and db.execute(
                "SELECT 1 FROM v_ai_inputs_v2 WHERE run_id=%s",(run,)).fetchone()):
            db.execute("UPDATE diagnostic_inputs SET delivery=%s,next_poll=now()+make_interval(secs=>%s) WHERE run_id=%s",
                       ("pending" if code==404 else "poll",int(delay) if delay.isdigit() else 1,run))
            return "deferred"
        elif code in (200,202) and body.get("run_id")==run and body.get("status") in ("queued","running"):
            db.execute("UPDATE diagnostic_inputs SET delivery='poll' WHERE run_id=%s",(run,))
            return body["status"]
        else:
            s["expected"]=None
            before=json.loads(json.dumps(s))
            try:
                c.require(code==200 and body["run_id"]==run and body["status"]=="succeeded" and body["error"] is None)
                with db.transaction():
                    apply(db,p,i,body["result"])
            except (KeyError,ValueError,TypeError) as error:
                s=p["state"]=before
                reason="Результат не применён"
                issue="RESULT_REJECTED"
                if isinstance(error,inputs.PackageError):
                    reason,issue=str(error),"INVALID_PACKAGE"
                elif code==200 and body.get("status")=="failed":
                    issue=(body.get("error") or {}).get("code","RESULT_REJECTED")
                s.update(status="failed",issues=[dict(code=issue,message=reason,node_id=None,field=None,scope="calculate")])
                if i["task"]=="interpret_target":
                    s["agreement"].update(status="failed",issues=s["issues"])
                    s.update(status="ready",phase="finished")
                elif i["task"]=="explain":
                    s["report"]["summary"]="Пояснение не получено. Расчёт сохранён."
        db.execute("UPDATE diagnostic_inputs SET delivery=%s,receipt=%s WHERE run_id=%s",
                   (s["status"],Jsonb({"http_status":code,"outcome":s["status"]}),run))
        p["revision"]+=1
        save(db,p)
        return s["status"] if s["status"] in ("failed","superseded") else "applied"


def answer(db,p,b):
    s=p["state"]
    q=s.get("question")
    check(q and b.get("question_id")==q["question_id"],"QUESTION_CLOSED",409)
    key="text" if q["answer_type"]=="text" else "choice_id"
    check(set(b)=={"base_revision","question_id",key} and is_visible_text(b[key]),"ANSWER_TYPE_MISMATCH")
    value=b[key]
    options={x["id"]:x["label"] for x in q["choices"]}
    check(not options or value in options,"ANSWER_TYPE_MISMATCH")
    message(s,"user",options.get(value,value),q["question_id"])
    s["question"]=None
    if q["kind"]=="confirm_scope":
        if value=="confirm":
            s["confirmed_scope"]=s["scope_id"]
            schedule(db,p,"propose")
        else:
            s["review"]={uid():d["node_id"] for d in s["decisions"]}
            ask(s,"review_scope","Что пересмотреть?",list(s["review"].items()))
    elif q["kind"]=="review_scope" and options:
        ask(s,"review_scope","Укажите новые основания",node_id=s["review"][value])
    else:
        s["answers"].append(dict(id=uid(),ref=q["node_id"] or q["kind"],kind="expert",summary=value,conditions=[]))
        schedule(db,p,s["task"])


def actions(s):
    if not s.get("base"):
        return ["start_diagnosis"]
    if s["status"] in ("failed","incomplete"):
        return ["retry_diagnosis"]
    if s["status"]=="ready" and s.get("report",{}).get("outcome")=="ranked":
        status=s.get("agreement",{}).get("status")
        if status=="confirmed":
            return []
        return ["propose_target"]+(["confirm_target"] if status=="preview" else [])
    return ["answer_question"] if s.get("question") else []


def target_command(db,p,op,b):
    s=p["state"]
    r=s.get("report")
    check(r and r["complete"] and r["report_id"]==b.get("report_id") and
          r["diagnosis_id"]==p["diagnosis_id"],"PROPOSAL_STALE" if op=="confirm" else "REPORT_STALE",409)
    if op=="target":
        check("propose_target" in actions(s),"REPORT_STALE",409)
        custom=b.get("source")=="custom"
        check(b.get("source") in ("custom","suggestion") and set(b)==
              {"base_revision","report_id","source"}|({"text"} if custom else set()))
        a=s["agreement"]=reports.proposal(r,uid())
        if custom:
            check(is_visible_text(b["text"]))
            s["target_text"]=b["text"]
            schedule(db,p,"interpret_target")
        else:
            check(r["suggestion"],"NO_SUGGESTION")
            goal=r["objective"]
            reports.preview(s,dict(metric=goal["metric"],op="<=" if goal["direction"]=="min" else ">=",
                                  value=r["suggestion"]["target_value"]))
        status="interpreting"
    else:
        a=s.get("agreement")
        check(set(b)=={"base_revision","report_id","proposal_id"})
        check(a and a["proposal_id"]==b["proposal_id"] and a["report_id"]==b["report_id"],"PROPOSAL_STALE",409)
        check("confirm_target" in actions(s) and a["eligible_variant_ids"],"TARGET_NOT_FEASIBLE")
        a["status"]="confirmed"
        s["prd_intent"]={k:a[k] for k in ("report_id","proposal_id","target","eligible_variant_ids")}
        status="generating"
    p["revision"]+=1
    return 202,dict(process_id=p["process_id"],revision=p["revision"],proposal_id=a["proposal_id"],status=status)


def mutate(db,p,op,b):
    s=p["state"]
    check(type(b.get("base_revision")) is int and b["base_revision"]==p["revision"],"REVISION_CONFLICT",409)
    if op=="start":
        check(not p["diagnosis_id"],"DIAGNOSIS_EXISTS",409)
        check(set(b)=={"base_revision","version_id","purpose"} and b["purpose"] in ("optimize","baseline"))
        check(p["version_id"]==b["version_id"] and p["snapshot"]["confirmed"] and p["snapshot"]["can_prepare"],"ROUTE_NOT_READY")
        p["diagnosis_id"]=uid()
        s.update(base=current(p),purpose=b["purpose"],answers=[],messages=[],decisions=[],scope_id=None,confirmed_scope=None)
        schedule(db,p,"assess" if b["purpose"]=="optimize" else "prepare")
    else:
        check(s["base"]==current(p),"REVISION_CONFLICT",409)
        if op in ("target","confirm"):
            return target_command(db,p,op,b)
        if op=="answer":
            answer(db,p,b)
        elif op=="retry":
            check("retry_diagnosis" in actions(s) and set(b)=={"base_revision"},"NOT_RETRYABLE",409)
            if s["phase"]=="calculation":
                s.update(status="calculating",calculation_id=uid(),selection=None,report=None,issues=[])
            else:
                schedule(db,p,s["task"])
        else:
            raise Refusal(404,"NOT_FOUND")
    p["revision"]+=1
    return 202,dict(process_id=p["process_id"],diagnosis_id=p["diagnosis_id"],revision=p["revision"],status=s["status"])

def view(p,op):
    s=p["state"]
    snap=p["snapshot"]
    common={k:p[k] for k in ("diagnosis_id","process_id","version_id","revision")}
    if s.get("base") and s["base"]!=current(p):
        s=dict(s,status="superseded",question=None,decisions=[],scope_id=None,report=None,agreement=None,package=None)
        common["version_id"]=s["base"][0]
    if op=="process":
        stage="diagnosis" if s else "interview"
        if s.get("agreement"):
            stage="prds" if s["agreement"]["status"]=="confirmed" else "agreement"
        return dict(**common,title=snap["title"],task_id=None,actions=actions(s),stage=stage,
                    turn=dict(status="idle",message_id=None,issue=None))
    if op=="changes":
        return dict(version_id=p["version_id"],revision=p["revision"],**snap["changes"])
    if op=="agreement":
        check(s.get("report") and s["report"]["outcome"]=="ranked","REPORT_NOT_READY",409)
        return dict(s.get("agreement") or reports.proposal(s["report"]),revision=p["revision"])
    if op=="report":
        check(s.get("report"),"REPORT_NOT_READY",409)
        return s["report"]
    if op=="model":
        return dict(process_id=p["process_id"],revision=p["revision"],
            model=dict(**snap["model"],version_id=p["version_id"],confirmed=snap["confirmed"],arrival_count=None,assumptions=[]),
            readiness=dict(can_confirm=False,can_prepare=snap["can_prepare"],can_calculate=bool(s.get("package")),issues=[]))
    if op=="xml":
        return Response(snap["xml"],media_type="application/xml")
    if op=="messages":
        return dict(items=s.get("messages",[]),next_cursor=None)
    if op=="diagnosis":
        summaries=[]
        details=[]
        evidence={e["id"]:e["summary"] for e in snap["evidence"]+s["answers"]}
        for d in s["decisions"]:
            summaries.append({k:d[k] for k in ("node_id","status","source","reason")})
            details.append(dict({k:v for k,v in d.items() if k!="evidence_ids"},basis=[evidence[x] for x in d["evidence_ids"]]))
        if not summaries:
            for n in snap["model"]["nodes"]:
                if n["kind"]=="task":
                    locked=n["id"] in snap["model"]["intent"]["locked_node_ids"]
                    summaries.append(dict(node_id=n["id"],status="blocked" if locked else "pending",
                        source="customer" if locked else "system",reason="Прямой запрет" if locked else None))
        return dict(**common,**{k:s[k] for k in ("purpose","status","phase","question","scope_id","issues")},
                    scope_details=details,node_decisions=summaries,node_updates=[],progress=None,
                    report_id=(s.get("report") or {}).get("report_id"))
    raise Refusal(404,"NOT_FOUND")


def cabinet(dsn,session,csrf,customer):
    """For a single authenticated customer session injected by the local host."""
    c.require(all(is_visible_text(x) for x in (session,csrf,customer)))
    api=FastAPI(openapi_url=None)
    @api.exception_handler(Refusal)
    async def refusal(request,exc):
        return JSONResponse({"error":dict(code=exc.code,message="Действие недоступно. Обновите состояние.",
            issues=[],request_id=uid(),current_revision=None)},status_code=exc.status)

    @api.middleware("http")
    async def private(request,call_next):
        r=await call_next(request)
        r.headers["Cache-Control"]="no-store"
        return r

    def endpoint(op):
        async def route(request:Request):
            check(secrets.compare_digest(request.cookies.get("session","").encode(),session.encode()),"UNAUTHENTICATED",401)
            write=request.method=="POST"
            args=request.path_params
            if write:
                check(secrets.compare_digest(request.headers.get("X-CSRF-Token","").encode(),csrf.encode()),"CSRF",403)
                key=request.headers.get("Idempotency-Key","")
                check(re.fullmatch(ID_PATTERN,key) and not request.query_params)
                try:
                    body=await request.json()
                except ValueError:
                    raise Refusal(400,"INVALID_JSON") from None
                check(isinstance(body,dict))
            with psycopg.connect(dsn,row_factory=dict_row) as db:
                if op=="receipt":
                    r=db.execute("""SELECT response FROM diagnostic_commands c JOIN diagnostic_processes p
                        USING(process_id,profile_id,owner_id) WHERE owner_id=%s AND active AND key=%s""",
                        (customer,args["key"])).fetchone()
                    check(r,"NOT_FOUND",404)
                    return r["response"]
                p=db.execute("""SELECT * FROM diagnostic_processes WHERE owner_id=%s AND active AND
                    (process_id=%s OR diagnosis_id=%s) FOR UPDATE""",(customer,args.get("process_id"),args.get("diagnosis_id"))).fetchone()
                check(p and args.get("version_id",p["version_id"])==p["version_id"],"NOT_FOUND",404)
                if not write:
                    return view(p,op)
                request_key=(customer,p["profile_id"],key)
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(key,))
                prior=db.execute("SELECT request,response FROM diagnostic_commands WHERE owner_id=%s AND profile_id=%s AND key=%s",request_key).fetchone()
                intent=[request.method,request.url.path,body]
                if prior:
                    check(prior["request"]==intent,"KEY_REUSED",409)
                    receipt=prior["response"]
                else:
                    status,reply=mutate(db,p,op,body)
                    save(db,p)
                    receipt=dict(state="committed",http_status=status,body=reply)
                    db.execute("INSERT INTO diagnostic_commands VALUES(%s,%s,%s,%s,%s,%s)",
                          (*request_key,p["process_id"],Jsonb(intent),Jsonb(receipt)))
                return JSONResponse(receipt["body"],status_code=receipt["http_status"])
        return route

    process="/processes/{process_id}"
    diagnosis="/diagnoses/{diagnosis_id}"
    for op,url in {"changes":process+"/changes","agreement":diagnosis+"/agreement","report":diagnosis+"/report","process":process,"model":process+"/model","messages":process+"/messages",
                   "xml":process+"/versions/{version_id}/bpmn", "diagnosis":diagnosis,"receipt":"/commands/{key}"}.items():
        api.get(BASE+url)(endpoint(op))
    for op,url in {"target":diagnosis+"/targets","confirm":diagnosis+"/agreement/confirm","start":process+"/diagnoses","answer":diagnosis+"/answers","retry":diagnosis+"/retry"}.items():
        api.post(BASE+url)(endpoint(op))
    return api
