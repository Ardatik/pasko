"""Backend translation boundary, file handoff, selection and target preview."""
import json
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from math import prod
from .engine import DIRECTION,display,find_feasible_configs,matches,need,number


def build(snapshot,payload,data):
    model=payload["model"]
    intent=model["intent"]
    tasks={n["id"]:{} for n in model["nodes"] if n["kind"]=="task"}
    objective=data["objective"]
    goals=data["limits"]
    if objective:
        need(objective["direction"]==DIRECTION[objective["metric"]],"Направление цели")
        need(intent["coverage_decision"]!="pending","Нужно решение об охвате")
        if intent["coverage_decision"]=="minimum":
            need(any(g["metric"]=="issue_probability" and g["op"] in (">",">=") for g in goals),"Пропущен охват")
    need(not data["unsupported"],"Неподдерживаемое условие")
    by_fact={f["fact_id"]:f for f in model["facts"]}
    units={"duration":{"мин":1,"ч":60,"с":Fraction(1,60)},"cost":{snapshot["currency"]:1},"quality":{"доля":1,"%":Fraction(1,100)}}
    changes={}
    parameters={}
    for family in payload["families"]:
        node=family["node_id"]
        need(node in tasks and node not in intent["locked_node_ids"],"Защищённая операция")
        for v in family["versions"]:
            param=parameters.setdefault(node,dict(node=node,values=["base"],overrides={"base":{}}))
            key=v["id"]
            need(key not in param["values"],"Повтор версии")
            param["values"].append(key)
            param["overrides"][key]={}
            for x in v["changes"]:
                changes[key,x["fact_id"]]=x
    goals_seen=[]
    objective_seen=[]
    mapped={}
    adjustments=[]
    for b in data["bindings"]:
        prop=b["property"]
        if b["destination"]=="goal":
            need(b["original"] in intent["limits_text"] and b["denominator"],"Неизвестный предел")
            goals_seen.append((prop,b["value"],b["original"]))
        elif b["destination"]=="objective":
            need(b["original"]==intent["objective_text"] and b["denominator"],"Неизвестная цель")
            objective_seen.append(prop)
        elif b["destination"]=="constraint":
            adjustments.append(b)
        else:
            node=b["node_id"]
            fact=by_fact[b["fact_id"]]
            need(node==fact["node_id"] and not b["node_version_id"] and prop in units and
                 prop not in tasks[node] and b["denominator"] and fact["status"] in ("known","estimate")
                 and fact["value"]==b["value"] and fact["unit"]==b["unit"],"Неверная привязка факта")
            value=number(b["value"])*units[prop][b["unit"]]
            need(value>=0 and (prop!="quality" or value<=1),"Параметр вне диапазона")
            tasks[node][prop]=display(value)
            mapped[fact["fact_id"]]=prop
    need(all(t.keys()==units.keys() for t in tasks.values()),"Не хватает характеристик")
    need(objective_seen==([objective["metric"]] if objective else []),"Не задана цель")
    need(sorted((k,v) for k,v,_ in goals_seen)==sorted((g["metric"],g["value"]) for g in goals),"Не все пределы связаны")
    if objective:
        need(sorted(x[2] for x in goals_seen)==sorted(intent["limits_text"]),"Потерян предел")
    for b in adjustments:
        key,node,prop=b["node_version_id"],b["node_id"],b["property"]
        x=changes.pop((key,b["fact_id"]))
        need(node==by_fact[x["fact_id"]]["node_id"] and mapped[x["fact_id"]]==prop and
             x["value"]==b["value"] and x["unit"]==b["unit"] and b["denominator"],"Подмена версии")
        value=number(x["value"])*units[prop][x["unit"]]
        need(value>=0 and value!=number(tasks[node][prop]) and (prop!="quality" or value<=1),"Недопустимая версия")
        parameters[node]["overrides"][key][prop]=display(value)
    need(not changes,"Пропуск характеристики версии")
    for param in parameters.values():
        values=list(param["overrides"].values())
        need(len(values)==len({tuple(sorted(x.items())) for x in values}),"Одинаковые варианты")
    execution=dict(process_id=snapshot["process_id"],mode=model["mode"],initial_data=snapshot.get("initial_data",{}),
                   resources=snapshot.get("resources",{}),tasks=tasks,ends=snapshot["ends"],gateways=snapshot.get("gateways",{}))
    if model["mode"]=="scheduled_flow":
        execution.update(arrivals=snapshot["arrivals"],horizon_minutes=model["horizon_minutes"])
    constraints=dict(parameters=list(parameters.values()),rules=payload["dependencies"])
    return {"process.bpmn":snapshot["xml"],"execution.json":execution,"goals.json":goals,"constraints.json":constraints}


def export(package,directory):
    for key in ("process.bpmn","execution.json","goals.json","constraints.json"):
        path=Path(directory)/key
        with path.open("x",encoding="utf-8") as f:
            if key.endswith(".json"):
                json.dump(package[key],f,ensure_ascii=False,indent=2)
            else:
                f.write(package[key])


def exact_dict(metrics):
    return {k:display(v) for k,v in metrics.items()}


def calculate(p):
    s=p["state"]
    package=s["package"]
    goal=s["objective"]
    with TemporaryDirectory() as tmp:
        export(package,tmp)
        xml=Path(tmp)/"process.bpmn"
        execution,limits,grid=[json.loads((Path(tmp)/(x+".json")).read_text()) for x in ("execution","goals","constraints")]
        base=find_feasible_configs(xml,execution,[],dict(parameters=[],rules=[]))
        need(base["complete"],"Не рассчитана база")
        baseline=base["solutions"][0]["metrics"]
        result=find_feasible_configs(xml,execution,limits,grid,max_configs=2000)
    # Store every feasible vector, not just displayed winners. Preserve exact ratios.
    s["search"]=json.loads(json.dumps(result,default=str))
    report=dict(report_id=uuid4().hex,diagnosis_id=p["diagnosis_id"],version_id=p["version_id"],
                complete=result["complete"],outcome="baseline",currency=p["snapshot"]["currency"],mode=execution["mode"],
                horizon_minutes=execution.get("horizon_minutes"),objective=goal,limits=limits,baseline=exact_dict(baseline),
                best_by_count=[],suggestion=None,issues=[],eligible_node_ids=result["coordinates"],summary="Исходный процесс")
    s["report"]=report
    if not result["complete"]:
        report.update(outcome="incomplete",summary="Не все конфигурации проверены")
        return
    if not goal:
        return
    metric=goal["metric"]
    sign=1 if goal["direction"]=="max" else -1
    groups={}
    need(baseline[metric] is not None,"База несопоставима")
    for sol in result["solutions"]:
        changed=[n for n,k in zip(result["coordinates"],sol["vector"],strict=True) if k!="base"]
        target=sol["metrics"][metric]
        if not changed or target is None:
            continue
        groups.setdefault(len(changed),[]).append((sign*(target-baseline[metric]),changed,sol))
    report["outcome"]=("no_changeable_nodes" if not result["coordinates"] else
                       "no_improvement" if result["solutions"] else "no_feasible")
    improvements=[]
    for count,group in sorted(groups.items()):
        group.sort(key=lambda t:t[0],reverse=True)
        delta,nodes,sol=group[0]
        need(len(group)==1 or delta!=group[1][0],"Не согласовано разрешение равенства")
        if delta<=0:
            need(all(max(x[0] for x in g)<=0 for g in groups.values()),"Нужно правило для группы без улучшения")
            continue
        improvements.append(delta)
        metrics=exact_dict(sol["metrics"])
        report["best_by_count"].append(dict(variant_id="v"+str(sol["rank"]),changed_node_ids=nodes,metrics=metrics,
            summary=f"{', '.join(nodes)}: {metric} {display(baseline[metric])} → {metrics[metric]}"))
    if improvements:
        avg=sum(improvements)/len(improvements)
        level=baseline[metric]+sign*avg
        need(number(display(level))==level,"Требуется правило точности ориентира")
        report.update(outcome="ranked",suggestion=dict(target_value=display(level),improvement=display(avg),
                      text="Ориентир по среднему улучшению, не отдельная конфигурация"))


def preview(s,target):
    a=s["agreement"]
    r=s["report"]
    goal=r["objective"]
    need(r["complete"] and target["metric"]==goal["metric"] and target["op"]==("<=" if goal["direction"]=="min" else ">="),"Другая цель")
    scope={v["variant_id"] for v in r["best_by_count"]}
    ids=["v"+str(x["rank"]) for x in s["search"]["solutions"] if "v"+str(x["rank"]) in scope and
         matches({k:Fraction(v) if v is not None else None for k,v in x["metrics"].items()},target)]
    name="Среднее время (мин)" if goal["metric"]=="mean_minutes" else goal["metric"]
    a.update(status="preview" if ids else "unattainable",target=target,eligible_variant_ids=ids,
        text=f"{name} {target['op']} {target['value']}. Остальные ограничения отчёта сохраняются.",
        prompt=None if ids else "Порог недостижим среди предложенных вариантов. Уточните цель.")
