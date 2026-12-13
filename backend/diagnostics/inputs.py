"""Translate verified bindings into the four M1 inputs. No search or scoring here."""

import json
import re
from collections import Counter
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from app import contracts as c

BPMN = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"
KINDS = {"startEvent": "start", "endEvent": "end", "exclusiveGateway": "xor",
         "parallelGateway": "and", **dict.fromkeys(
             ("task", "manualTask", "serviceTask", "businessRuleTask", "userTask"), "task")}
FILES = ("process.bpmn", "execution.json", "goals.json", "constraints.json")


class PackageError(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise PackageError(reason)


def validate_route(snapshot, model):
    xml = snapshot["xml"]
    need(snapshot["confirmed"] and "<!DOCTYPE" not in xml and "<!ENTITY" not in xml,
         "Нужна подтверждённая схема без DTD.")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise PackageError("Некорректный XML процесса.") from exc
    ids = [x.get("id") for x in root.iter() if x.get("id") is not None]
    need(all(ids) and len(ids) == len(set(ids)), "Пустой или повторный идентификатор BPMN.")
    proc = next((p for p in root.findall(BPMN + "process") if p.get("id") == snapshot["process_id"]), None)
    need(proc is not None, "Версия BPMN не содержит выбранного процесса.")
    nodes, edges = {}, []
    for elem in proc:
        tag = elem.tag.removeprefix(BPMN)
        if tag == "sequenceFlow":
            edges.append((elem.get("id"), elem.get("sourceRef"), elem.get("targetRef")))
        elif tag in KINDS:
            nodes[elem.get("id")] = KINDS[tag]
        else:
            raise PackageError("Элемент схемы вне поддерживаемого профиля BPMN.")
    need(nodes == {n.id:n.kind for n in model.nodes} and
         edges == [(e.id,e.origin,e.to) for e in model.edges], "Схема и снимок расходятся.")
    for elem in proc:
        for name, pos in (("incoming",2),("outgoing",1)):
            declared = [x.text for x in elem.findall(BPMN+name)]
            expected = [edge[0] for edge in edges if edge[pos] == elem.get("id")]
            need(not declared or Counter(declared)==Counter(expected), "Расхождение ссылок BPMN.")
    ends = snapshot["ends"]
    need(ends and set(ends)=={k for k,v in nodes.items() if v=="end"} and
         set(ends.values()) <= {"good","bad","cancel"}, "Нужно указать исход каждого конца.")
    return {n.id:{} for n in model.nodes if n.kind=="task"}


def exact(raw):
    need(isinstance(raw,str) and len(raw)<=100 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",raw),
         "Нужно неотрицательное десятичное значение.")
    return Decimal(raw)


def normalize(prop, raw, unit, currency):
    value = exact(raw)
    with localcontext() as ctx:
        ctx.prec = len(raw)+8
        if prop=="duration" and unit in ("мин","ч"):
            value *= 60 if unit=="ч" else 1
        elif prop=="cost" and unit==currency:
            pass
        elif prop=="quality" and unit in ("доля","%"):
            value /= 100 if unit=="%" else 1
            need(value<=1,"Вероятность не может превышать единицу.")
        else:
            raise PackageError("Не подтверждены единицы либо свойство задачи.")
    return format(value,"f")


def bind_tasks(snapshot, assignment, translation, tasks):
    facts = {f.fact_id:f for f in assignment.model.facts}
    mapped = {}
    catalog = {e.id:e for e in assignment.evidence+assignment.answers}
    for b in translation.bindings:
        if b.destination!="execution":
            continue
        fact = facts.get(b.fact_id)
        need(fact and fact.status in ("known","estimate") and b.node_id in tasks and
             b.node_id==fact.node_id and b.node_version_id is None and b.denominator and
             b.value==fact.value and b.unit==fact.unit and b.fact_id not in mapped and
             any(catalog[k].ref in {fact.fact_id,*(s.ref for s in fact.sources)} for k in b.evidence_ids),
             "Не удалось сверить факт с источником и операцией.")
        attrs=tasks[b.node_id]
        need(b.property not in attrs,"Повторная привязка свойства задачи.")
        attrs[b.property]=normalize(b.property,b.value,b.unit,snapshot["currency"])
        mapped[b.fact_id]=b.property
    need(mapped.keys()==facts.keys(),"Не все характеристики исходной модели переведены.")
    for attrs in tasks.values():
        need({"duration","cost"}<=attrs.keys(),"Нужны время и затраты всех операций, включая защищённые.")
        # In this profile correctness is expressed by the confirmed terminal outcomes.
        # Never pass a made-up per-task reliability property to M1.
        if "quality" in attrs:
            need(exact(attrs.pop("quality"))==1 and set(snapshot["ends"].values())=={"good"},
                 "Нужна привязка ошибок к подтверждённым эффектам и исходам.")
    return mapped


def coordinates(snapshot, assignment, translation, tasks, mapped):
    need(not assignment.dependencies, "Для совместных правил нужен проверенный формат rules М1.")
    bindings = {(b.node_version_id,b.fact_id): b for b in translation.bindings
                if b.destination=="constraint"}
    need(len(bindings)==sum(b.destination=="constraint" for b in translation.bindings),
         "Повтор привязки изменения.")
    allowed={d.node_id for d in assignment.decisions if d.status=="allowed"}
    params, versions = {}, {}
    for family in assignment.families:
        node=family.node_id
        need(node in allowed and node in tasks and node not in assignment.model.intent.locked_node_ids,
             "Версия вне подтверждённой области.")
        for version in family.versions:
            need(len(version.changes)==1, "Связанные изменения требуют согласованного overrides М1.")
            change=version.changes[0]
            b=bindings.pop((version.id,change.fact_id),None)
            need(b and b.node_id==node and b.property==mapped[change.fact_id] and
                 b.property in tasks[node] and b.value==change.value and b.unit==change.unit and
                 b.denominator and set(b.evidence_ids)<=set(version.evidence_ids),
                 "Изменение не соответствует обоснованной версии операции.")
            value=normalize(b.property,b.value,b.unit,snapshot["currency"])
            param=params.setdefault(node,dict(node=node,name=b.property,property=b.property,
                                              values=[tasks[node][b.property]]))
            need(param["property"]==b.property, "Разные свойства одного узла требуют overrides М1.")
            need(all(exact(value)!=exact(x) for x in param["values"]),"Повтор исходного или ранее заданного режима.")
            param["values"].append(value)
            versions.setdefault(node,[None]).append(version.id)
    need(not bindings,"Есть изменения без версии.")
    order=[params[node] for node in tasks if node in params]
    return dict(parameters=order,rules=[]), versions


def check_intent(assignment, translation):
    intent=assignment.model.intent
    goals=[b for b in translation.bindings if b.destination=="goal"]
    objectives=[b for b in translation.bindings if b.destination=="objective"]
    need(not translation.unsupported,"Есть непереведённые требования.")
    if assignment.purpose=="baseline":
        need(not any((objectives,translation.objective,translation.limits,goals,assignment.families)),
             "Исходный расчёт выполняется без изменений и порогов.")
        return
    need(intent.coverage_decision!="pending" and (intent.coverage_decision!="minimum" or
         any(g.metric=="issue_probability" and g.op in (">=",">") for g in translation.limits)),
         "Не согласован охват.")
    need(translation.objective and len(objectives)==1 and objectives[0].original==intent.objective_text
         and objectives[0].property==translation.objective.metric and objectives[0].denominator,
         "Не подтверждена главная цель.")
    need(Counter(b.original for b in goals)==Counter(intent.limits_text) and
         Counter((b.property,b.value) for b in goals)==Counter((g.metric,g.value) for g in translation.limits),
         "Пропущено или подменено ограничение.")
    for b in goals+objectives:
        need(b.denominator and not any((b.fact_id,b.node_id,b.node_version_id)) and
             any(e.id in b.evidence_ids and e.summary==b.original for e in assignment.evidence+assignment.answers),
             "Нет исходной формулировки цели или ограничения.")
    for limit in translation.limits:
        value=exact(limit.value)
        if limit.metric in ("issue_probability","good_probability","quality"):
            need(value<=1,"Доля должна быть от нуля до единицы.")


def prepare(snapshot, assignment: c.Prepare, translation: c.Translation):
    model=assignment.model
    need(model.model_dump(by_alias=True)==snapshot["model"],"Модель изменилась после подтверждения.")
    check_intent(assignment,translation)
    tasks=validate_route(snapshot,model)
    mapped=bind_tasks(snapshot,assignment,translation,tasks)
    grid,versions=coordinates(snapshot,assignment,translation,tasks,mapped)
    execution=dict(process_id=snapshot["process_id"], mode=model.mode, tasks=tasks,
                   initial_data=snapshot.get("initial_data",{}),resources=snapshot.get("resources",{}),
                   ends=snapshot["ends"])
    if "gateways" in snapshot:
        execution["gateways"]=snapshot["gateways"]
    if model.mode=="scheduled_flow":
        horizon=exact(model.horizon_minutes)
        arrivals=snapshot.get("arrivals")
        need(horizon>0 and isinstance(arrivals,list),"Нужно расписание и положительное окно.")
        times=[exact(str(t)) for t in arrivals if type(t) in (str,int)]
        need(len(times)==len(arrivals) and times==sorted(times) and all(t<horizon for t in times),
             "Проверьте порядок и границы поступлений.")
        execution.update(arrivals=arrivals,horizon_minutes=model.horizon_minutes)
    else:
        need(model.horizon_minutes is None and "arrivals" not in snapshot,"Неожиданная нагрузка в single_case.")
    return {"process.bpmn":snapshot["xml"],"execution.json":execution,
            "goals.json":[g.model_dump() for g in translation.limits],"constraints.json":grid},versions


def export(package,directory):
    need(set(package)==set(FILES),"Неполный комплект входов М1.")
    for name in FILES:
        with (Path(directory)/name).open("x",encoding="utf-8") as stream:
            if name=="process.bpmn":
                stream.write(package[name])
            else:
                json.dump(package[name],stream,ensure_ascii=False,allow_nan=False,indent=2)


def submit(package,find_feasible_configs,*,baseline=False):
    """The caller supplies M1. Never select an alternative engine on failure."""
    with TemporaryDirectory() as tmp:
        export(package,tmp)
        xml=Path(tmp)/FILES[0]
        execution,goals,constraints=(json.loads((Path(tmp)/name).read_text(encoding="utf-8"),
                                               parse_float=Decimal) for name in FILES[1:])
        if baseline:
            goals,constraints=[],dict(parameters=[],rules=[])
        return find_feasible_configs(xml,execution,goals,constraints)
