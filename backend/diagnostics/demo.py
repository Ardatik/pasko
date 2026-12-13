"""Synthetic confirmed interview and deterministic offline evidence interpreter, not an LLM."""
from xml.etree import ElementTree as ET
import re
from decimal import Decimal
from psycopg.types.json import Jsonb


def diagram(nodes,edges):
    root=ET.Element("definitions",{"xmlns":"http://www.omg.org/spec/BPMN/20100524/MODEL",
        "xmlns:di":"http://www.omg.org/spec/DD/20100524/DI", "xmlns:dc":"http://www.omg.org/spec/DD/20100524/DC",
        "xmlns:bpmndi":"http://www.omg.org/spec/BPMN/20100524/DI", "targetNamespace":"urn:pasko:synthetic"})
    process=ET.SubElement(root,"process",id="call",isExecutable="false")
    plane=ET.SubElement(ET.SubElement(root,"bpmndi:BPMNDiagram",id="diagram"),"bpmndi:BPMNPlane",id="plane",bpmnElement="call")
    for i,n in enumerate(nodes):
        kind={"start":"startEvent","end":"endEvent","task":"task"}[n["kind"]]
        ET.SubElement(process,kind,id=n["id"],name=n["label"])
        shape=ET.SubElement(plane,"bpmndi:BPMNShape",id="s"+str(i),bpmnElement=n["id"])
        ET.SubElement(shape,"dc:Bounds",x=str(i*220),y="40",width="180",height="70")
    for i,e in enumerate(edges):
        ET.SubElement(process,"sequenceFlow",id=e["id"],sourceRef=e["from"],targetRef=e["to"])
        line=ET.SubElement(plane,"bpmndi:BPMNEdge",id="l"+str(i),bpmnElement=e["id"])
        for x in (180,220):
            ET.SubElement(line,"di:waypoint",x=str(i*220+x),y="75")
    return ET.tostring(root,encoding="unicode")


def seed(db):
    nodes=[dict(id=k,kind=t,label=label,lane="Менеджер" if t=="task" else None) for k,t,label in
        [("Start","start","Звонок"),("Negotiate","task","Переговоры о скидке"),
         ("Stock","task","Справка об остатках"),("End","end","Ответ клиенту")]]
    edges=[{"id":f"e{i}","from":n["id"],"to":nodes[i+1]["id"],"label":None} for i,n in enumerate(nodes[:-1])]
    facts=[]
    evidence=[]
    def source(key,kind,ref,text,conditions=()):
        evidence.append(dict(id=key,kind=kind,ref=ref,summary=text,conditions=list(conditions)))
    source("ban","decision","Negotiate","Заказчик: переговоры о скидке не менять")
    source("catalog","fact","Stock","Доступен каталог остатков без выбора цены",["Нет записи — передать сотруднику"])
    source("trial","expert","stock-time","2 мин на всю операцию, включая исключения",["Стоимость и качество сохраняются","Доступ к каталогу"])
    for node,time,cost in [("Negotiate","7","6"),("Stock","5","4")]:
        for prop,label,value,unit in [("time","Время за старт",time,"мин"),("cost","Затраты за старт",cost,"RUB"),
                                     ("quality","Вероятность без ошибки за старт","1","доля")]:
            key=node.lower()+"-"+prop
            facts.append(dict(fact_id=key,node_id=node,label=label,value=value,unit=unit,status="known",
                              sources=[dict(kind="manual",ref=key,excerpt=None)]))
            source(key,"fact",key,label+": "+value+" "+unit)
    intent=dict(objective_text="Сократить среднее время до завершения заявки",limits_text=["Не более 12 RUB за выдачу"],
                locked_node_ids=["Negotiate"],coverage_decision="declined")
    source("goal","decision","intent",intent["objective_text"])
    source("limit","decision","intent",intent["limits_text"][0])
    model=dict(nodes=nodes,edges=edges,facts=facts,intent=intent,mode="single_case",horizon_minutes=None)
    lock=dict(id="lock",node_id="Negotiate",scope="whole",activity=None,evidence_ids=["ban"],inherited_from=[])
    snapshot=dict(process_id="call",title="Звонок клиента",changes=dict(added=[],pending=None),
                  model=model,xml=diagram(nodes,edges),protections=[lock],evidence=evidence,
                  confirmed=True,can_prepare=True,currency="RUB",ends={"End":"good"})
    db.execute("""INSERT INTO diagnostic_processes
        (process_id,profile_id,dialog_id,owner_id,version_id,input_revision,snapshot)
        VALUES('call','demo','call-chat','customer-demo','v1',1,%s)""",(Jsonb(snapshot),))


def assess(p):
    decisions=[]
    questions=[]
    for node in p["subject_ids"]:
        name=next(n["label"] for n in p["model"]["nodes"] if n["id"]==node)
        lock=next((x for x in p["protections"] if x["node_id"]==node),None)
        evidence=[e for e in p["evidence"]+p["answers"] if e["ref"]==node]
        catalog=next((e for e in evidence if e["summary"]=="Доступен каталог остатков без выбора цены" and e["conditions"]),None)
        row=dict(node_id=node,classification=name,source="system",status="blocked",directions=[],
                 preserve=[name],conditions=[],exceptions=[],uncertain=[],depends_on=[],evidence_ids=[])
        if lock:
            row.update(source="customer",evidence_ids=lock["evidence_ids"],reason="Прямой запрет Заказчика",detail="Сохраняется вся операция: "+name)
        elif any(t in name.lower() for t in ("переговор","убежден","эксперт")):
            row.update(reason="Требуется решение человека",detail="Нельзя заменять самостоятельное суждение")
        elif catalog and "справк" in name.lower():
            row.update(status="allowed",reason="Остаток определяется записью каталога",detail=catalog["summary"],
                       evidence_ids=[catalog["id"]],preserve=["Не менять цену"],directions=[dict(id="dir-"+catalog["id"],
                       change="Получать остаток из каталога",preserve=["Не менять цену"],conditions=["Доступ к каталогу"],exceptions=catalog["conditions"])])
        else:
            row.update(reason="Недостаточно оснований",detail="Не подтверждён источник или регламент")
            if not any(a["ref"]==node for a in p["answers"]):
                row["status"]="needs_input"
                questions.append(dict(kind="missing_fact",node_id=node,prompt="На каком основании выполняется «"+name+"»?",fact_ids=[],depends_on=[]))
        decisions.append(row)
    return {"decisions":decisions},questions,None


class LocalRules:
    model="synthetic-rules"
    demo_only=True

    async def agenerate(self,request):
        cmd=request.command
        handler={"assess":assess,"propose":propose,"prepare":prepare,"explain":explain,"interpret_target":interpret}[cmd.task]
        data,questions,text=handler(request.payload)
        return dict(agent_id=cmd.agent_id,task=cmd.task,input_id=cmd.input_id,text=text,data=data,
                    outcome="needs_input" if questions else "ready",questions=questions)

def question(kind,prompt,node=None):
    return dict(kind=kind,prompt=prompt,node_id=node,fact_ids=[],depends_on=[])


def propose(p):
    families=[]
    questions=[]
    for d in p["decisions"]:
        node=d["node_id"]
        facts={f["fact_id"]:f for f in p["model"]["facts"] if f["node_id"]==node}
        for direction in d["directions"]:
            item=dict(node_id=node,direction_id=direction["id"],basis=[],status="needs_input",
                      boundary=None,step=None,reason="Нужна оценка всей операции",versions=[])
            families.append(item)
            answers=[a for a in p["answers"] if a["ref"]==node]
            for e in p["evidence"]+answers:
                match=re.fullmatch(r"(\d+(?:[.,]\d+)?) мин на всю операцию, включая исключения",e["summary"])
                key=e["ref"]
                if key==node:
                    key=next((k for k,f in facts.items() if f["label"]=="Время за старт"),None)
                if not match or key not in facts or facts[key]["unit"]!="мин" or e["kind"]!="expert":
                    continue
                if "Стоимость и качество сохраняются" not in e["conditions"]:
                    continue
                value=match[1].replace(",",".")
                if value==facts[key]["value"]:
                    continue
                item.update(status="proposed",boundary=e["summary"],reason="Отдельный режим по экспертной оценке, не замер.")
                item["basis"].append(e["id"])
                item["versions"].append(dict(id="v-"+e["id"],evidence_ids=[e["id"]],
                    changes=[dict(fact_id=key,value=value,unit="мин",scope="Вся операция за старт")],
                    preserved_fact_ids=sorted(facts.keys()-{key}), assumptions=e["conditions"]+direction["exceptions"]+direction["preserve"]))
            if not item["versions"]:
                if answers:
                    item.update(status="unchanged",reason="Нет подтверждённой оценки полного режима")
                else:
                    questions.append(question("estimate","Есть оценка времени за старт с исключениями и сохранением затрат и качества?",node))
    return dict(families=families,dependencies=[]),questions,None


def prepare(p):
    bindings=[]
    questions=[]
    unknown=[]
    objective=None
    limits=[]
    def bind(evidence,original,meaning,destination,prop,value,unit,denominator,fact=None,version=None):
        bindings.append(dict(evidence_ids=evidence,original=original,meaning=meaning,destination=destination,
            property=prop,value=value,unit=unit,denominator=denominator,fact_id=fact["fact_id"] if fact else None,
            node_id=fact["node_id"] if fact else None,node_version_id=version))
    model=p["model"]
    props={"Время за старт":"duration","Затраты за старт":"cost","Вероятность без ошибки за старт":"quality"}
    for f in model["facts"]:
        if f["label"] not in props:
            unknown.append(f["label"])
            continue
        if f["value"] is None:
            questions.append(question("missing_fact","Уточните: "+f["label"],f["node_id"]))
            continue
        prop=props[f["label"]]
        bind([f["fact_id"]],f["value"],f["label"],"execution",prop,f["value"],f["unit"],"На один старт",f)
        for family in p["families"]:
            for v in family["versions"]:
                for x in v["changes"]:
                    if x["fact_id"]==f["fact_id"]:
                        bind(v["evidence_ids"],x["value"],f["label"],"constraint",prop,x["value"],x["unit"],x["scope"],f,v["id"])
    intent=model["intent"]
    if p["purpose"]=="optimize":
        if intent["coverage_decision"]=="pending":
            questions.append(question("coverage","Качество среди выдач не гарантирует охват. Нужен минимум доли заявок с выдачей?"))
        goal=intent["objective_text"]
        if goal=="Сократить среднее время до завершения заявки":
            objective=dict(metric="mean_minutes",direction="min")
            bind(["goal"],goal,"Среднее до завершения","objective","mean_minutes",None,"мин","На заявку")
        else:
            unknown.append(goal or "Главная цель")
        for text in intent["limits_text"]:
            m=re.fullmatch(r"Не более (\d+(?:\.\d+)?) RUB за выдачу",text)
            if not m:
                unknown.append(text)
                continue
            limits.append(dict(metric="cost",op="<=",value=m[1]))
            bind(["limit"],text,"Максимальная стоимость выдачи","goal","cost",m[1],"RUB","На выдачу")
    if unknown:
        questions.append(question("clarify_goal","Нельзя подменять условие средним. Уточните: "+unknown[0]))
    return dict(bindings=bindings,objective=objective,limits=limits,unsupported=unknown),questions,None


def explain(p):
    r=p["report"]
    best=r["best_by_count"]
    text="Нет обоснованных улучшений при заданных условиях."
    if r["outcome"]=="baseline":
        text="Показатели исходной модели без изменений."
    if best:
        text="Прогноз, не замер. "+"; ".join(v["summary"] for v in best)+". Ограничения сохраняются."
    return dict(report_id=r["report_id"],variant_ids=[v["variant_id"] for v in best]),[],text


def interpret(p):
    r=p["report"]
    text=p["text"].strip().lower().rstrip(".")
    result=dict(report_id=r["report_id"],proposal_id=p["proposal_id"],target=None)
    m=re.fullmatch(r"(?:в среднем |сократить среднее время )?(до|не дольше|не более|на) (\d+(?:[.,]\d+)?) мин(?:ут[аы]?)?",text)
    if r["objective"]["metric"]!="mean_minutes" or not m:
        return result,[question("clarify_goal","Укажите среднее время, например: до 9 минут.")],None
    value=Decimal(m[2].replace(",","."))
    if m[1]=="на":
        value=Decimal(r["baseline"]["mean_minutes"])-value
    result["target"]=dict(metric="mean_minutes",op="<=",value=format(value,"f"))
    return result,[],None
