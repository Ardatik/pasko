"""Local exact single-case evaluator for serial BPMN and explicit XOR probabilities.
No silent fallback to a serial process for unsupported structures.
"""
import operator
import re
from collections import defaultdict
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import product,islice
from math import prod
from pathlib import Path
from xml.etree import ElementTree as ET

OPS={"<=":operator.le,">=":operator.ge,"<":operator.lt,">":operator.gt,"=":operator.eq,"!=":operator.ne}
DIRECTION={"cost":"min","mean_minutes":"min","quality":"max","throughput":"max",
           "issue_probability":"max","good_probability":"max"}
BPMN="{http://www.omg.org/spec/BPMN/20100524/MODEL}"
TASKS={"task","userTask","manualTask","serviceTask","businessRuleTask"}


def need(ok,why):
    if not ok:
        raise ValueError(why)


def number(s):
    need(isinstance(s,str) and len(s)<=80 and re.fullmatch(r"-?\d+(?:\.\d+)?",s),"Требуется десятичное число")
    return Fraction(s)


def display(x):
    if x is None:
        return None
    with localcontext() as ctx:
        ctx.prec=36
        value=format(Decimal(x.numerator)/Decimal(x.denominator),"f")
        return value.rstrip("0").rstrip(".") if "." in value else value


def matches(metrics,limit):
    x=metrics[limit["metric"]]
    return x is not None and OPS[limit["op"]](x,number(limit["value"]))


def compile_model(path,e):
    text=Path(path).read_text(encoding="utf-8")
    need("<!DOCTYPE" not in text and "<!ENTITY" not in text,"Запрещён DTD")
    root=ET.fromstring(text)
    ids=[n.get("id") for n in root.iter() if n.get("id") is not None]
    need(len(ids)==len(set(ids)) and all(ids),"Неуникальные ID")
    process=next((x for x in root.findall(BPMN+"process") if x.get("id")==e["process_id"]),None)
    need(process is not None,"Нет выбранного процесса")
    nodes={}
    edges=defaultdict(list)
    incoming=defaultdict(list)
    for item in process:
        tag=item.tag.removeprefix(BPMN)
        key=item.get("id")
        if tag=="sequenceFlow":
            need(key and item.find(BPMN+"conditionExpression") is None,"Неподдерживаемое условие")
            edges[item.get("sourceRef")].append((key,item.get("targetRef")))
            incoming[item.get("targetRef")].append(key)
        else:
            need(key and tag in TASKS|{"startEvent","endEvent","exclusiveGateway"},"Не поддержан элемент: "+tag)
            need(all(x.tag in (BPMN+"incoming",BPMN+"outgoing",BPMN+"documentation") for x in item),"Неподдерживаемая семантика")
            nodes[key]=tag
    need(edges.keys()<=nodes.keys() and incoming.keys()<=nodes.keys(),"Оборванная связь")
    starts=[k for k,t in nodes.items() if t=="startEvent"]
    need(len(starts)==1 and set(e["tasks"])=={k for k,v in nodes.items() if v in TASKS},"Проверьте задачи и начало")
    need(set(e["ends"])=={k for k,v in nodes.items() if v=="endEvent"} and e["ends"] and
         set(e["ends"].values())<={"good","bad","cancel"},"Не определён исход")
    for item in process:
        key=item.get("id")
        if key not in nodes:
            continue
        for label,actual in [("incoming",incoming[key]),("outgoing",[x for x,_ in edges[key]])]:
            declared=[x.text for x in item.findall(BPMN+label)]
            need(not declared or sorted(declared)==sorted(actual),"Неверная ссылка BPMN")
        need(bool(incoming[key])==(key!=starts[0]) and bool(edges[key])==(key not in e["ends"]),"Некорректный маршрут")
        need(len(edges[key])<=1 or nodes[key]=="exclusiveGateway","Параллельность не поддержана")
    return starts[0],edges


def evaluate_config(model,execution,tasks,max_states):
    # Expected total cost, time, issues and correct issues. Quality is the
    # conditional probability of preserving correctness on this visit.
    start,edges=model
    nodes=[start]
    for k in nodes:
        for _,dest in edges[k]:
            if dest not in nodes:
                nodes.append(dest)
    size=len(nodes)
    need(size<=min(256,max_states),"Превышен предел состояний локального вычислителя")
    index={k:i for i,k in enumerate(nodes)}
    def solve(good):
        matrix=[]
        for k in nodes:
            row=[Fraction(0)]*(size+4)
            row[index[k]]=Fraction(1)
            task=tasks.get(k)
            q=Fraction(1)
            if task:
                row[-4]=number(task["duration"])
                row[-3]=number(task["cost"])
                q=number(task["quality"])
                need(min(row[-4],row[-3],q)>=0 and q<=1,"Параметры вне диапазона")
            end=execution["ends"].get(k)
            row[-2]=Fraction(end in ("good","bad"))
            row[-1]=Fraction(end=="good")
            branches=edges[k]
            probs=execution.get("gateways",{}).get(k,{}).get("probabilities",{})
            if len(branches)>1:
                need(set(probs)=={edge for edge,_ in branches},"Нет полного распределения XOR")
                need(sum(number(x) for x in probs.values())==1,"Неверная сумма вероятностей")
            for edge,dest in branches:
                prob=number(probs[edge]) if len(branches)>1 else Fraction(1)
                need(0<=prob<=1,"Неверная вероятность")
                row[index[dest]]-=prob*(q if good else 1)
            matrix.append(row)
        for col in range(size):
            pivot=next((r for r in range(col,size) if matrix[r][col]),None)
            need(pivot is not None,"Незавершаемый маршрут")
            matrix[col],matrix[pivot]=matrix[pivot],matrix[col]
            scale=matrix[col][col]
            matrix[col]=[x/scale for x in matrix[col]]
            for r in range(size):
                factor=matrix[r][col]
                if r!=col and factor:
                    matrix[r]=[v-factor*w for v,w in zip(matrix[r],matrix[col],strict=True)]
        return matrix[0][-4:]
    t,cost,issued,_=solve(False)
    good=solve(True)[-1]
    return dict(throughput=60*issued/t if t else None,quality=good/issued if issued else None,
                cost=cost/issued if issued else None,mean_minutes=t,issue_probability=issued,good_probability=good)


def find_feasible_configs(bpmn_path,execution,goals,constraints,*,max_states=2000,max_configs=None,start_rank=0):
    need(execution["mode"]=="single_case" and not execution["resources"] and not execution["initial_data"]
         and "arrivals" not in execution,"Нужен вычислитель с поддержкой расписания или данных")
    model=compile_model(bpmn_path,execution)
    for limit in goals:
        need(limit["op"] in OPS and limit["metric"] in DIRECTION,"Неизвестный порог")
        number(limit["value"])
    params=constraints["parameters"]
    coords=[p["node"] for p in params]
    need(len(coords)==len(set(coords)) and set(coords)<=execution["tasks"].keys(),"Повтор координаты")
    choices=[p["values"] for p in params]
    total=prod(map(len,choices))
    need(0<=start_rank<=total and (max_configs is None or max_configs>0),"Граница обхода")
    counts=dict(total=total,infeasible=0,pruned=0,evaluated=0)
    solutions=[]
    unresolved=[]
    stop=total
    for rank,vector in enumerate(islice(product(*choices),start_rank,None),start_rank):
        if max_configs is not None and counts["evaluated"]>=max_configs:
            stop=rank
            break
        if any(d["if_version_id"] in vector and ((d["other_version_id"] in vector)!=(d["relation"]=="requires")) for d in constraints["rules"]):
            counts["pruned"]+=1
            continue
        tasks=execution["tasks"].copy()
        for param,selected in zip(params,vector,strict=True):
            node=param["node"]
            tasks[node]=tasks[node]|param["overrides"][selected]
        counts["evaluated"]+=1
        try:
            metrics=evaluate_config(model,execution,tasks,max_states)
        except ValueError as exc:
            unresolved.append(dict(vector=vector,reason=str(exc)))
            continue
        if all(matches(metrics,g) for g in goals):
            solutions.append(dict(vector=vector,metrics=metrics,rank=rank))
        else:
            counts["infeasible"]+=1
    return dict(coordinates=coords,counts=counts,solutions=solutions,estimated_solutions=[],diagnostics=[],
                coverage=dict(start_rank=start_rank,end_rank=stop,next_rank=stop if stop<total else None),
                unresolved=unresolved,complete=not unresolved and start_rank==0 and stop==total)
