"""D5 and A2 consume the already selected results; they never rank configurations."""

from decimal import Decimal

from app import contracts as c


def verify(report: c.Report, process):
    s=process["state"]
    pkg=s["package"]
    execution=pkg["execution.json"]
    c.require(report.diagnosis_id==process["diagnosis_id"] and report.version_id==process["version_id"])
    c.require(report.mode==execution["mode"] and report.currency==process["snapshot"]["currency"]
              and report.horizon_minutes==execution.get("horizon_minutes"))
    c.require(report.objective==(c.Goal.model_validate(s["objective"]) if s["objective"] else None))
    c.require([g.model_dump() for g in report.limits]==pkg["goals.json"])
    c.require(report.complete==(report.outcome!="incomplete"))
    c.require(not report.complete or (report.outcome=="baseline")== (s["purpose"]=="baseline"))
    c.require((report.outcome=="ranked")==bool(report.best_by_count))
    c.require(not report.suggestion or report.best_by_count and report.suggestion.text)
    eligible=[x["node"] for x in pkg["constraints.json"]["parameters"]]
    c.unique(v.variant_id for v in report.best_by_count)
    previous=0
    for variant in report.best_by_count:
        changed=c.unique(variant.changed_node_ids)
        c.require(changed<=set(eligible) and len(changed)>previous)
        previous=len(changed)
        c.require(report.objective and report.baseline and
                  getattr(report.baseline,report.objective.metric) is not None and
                  getattr(variant.metrics,report.objective.metric) is not None)
    for metrics in [report.baseline,*(v.metrics for v in report.best_by_count)]:
        if metrics is not None:
            for k,value in metrics.model_dump().items():
                if value is not None:
                    c.require(Decimal(value)>=0)
                    if k in ("quality","good_probability","issue_probability"):
                        c.require(Decimal(value)<=1)
    return eligible


def proposal(report,proposal_id=None):
    return dict(diagnosis_id=report["diagnosis_id"],report_id=report["report_id"],
                proposal_id=proposal_id,status="interpreting" if proposal_id else "empty",
                target=None,eligible_variant_ids=[],text=None,prompt=None,issues=[])


LABELS={"mean_minutes":"Среднее время до завершения, мин", "cost":"Затраты на выдачу",
        "throughput":"Выдач в час", "quality":"Доля правильных среди выдач",
        "issue_probability":"Доля выдач среди поступлений",
        "good_probability":"Доля правильных выдач среди поступлений"}


def preview(s,target):
    # Only the already selected, unrounded D5 values are admissible here.
    report=s["report"]
    goal=report["objective"]
    op="<=" if goal["direction"]=="min" else ">="
    metric=goal["metric"]
    c.require(report["complete"] and target["metric"]==metric and target["op"]==op)
    threshold=Decimal(target["value"])
    a=s["agreement"]
    if threshold<0 or (metric in ("quality","issue_probability","good_probability") and threshold>1):
        a.update(status="clarify",prompt="Уточните величину и единицу целевого уровня.")
        return
    eligible=[]
    for variant in report["best_by_count"]:
        value=variant["metrics"][metric]
        if value is not None and (Decimal(value)<=threshold if op=="<=" else Decimal(value)>=threshold):
            eligible.append(variant["variant_id"])
    def describe(limit):
        unit=" "+report["currency"] if limit["metric"]=="cost" else ""
        return f"{LABELS[limit['metric']]} {limit['op']} {limit['value']}{unit}"
    text=describe(target)
    if report["limits"]:
        text+=". Сохраняются условия: "+"; ".join(map(describe,report["limits"]))
    a.update(target=target,text=text,eligible_variant_ids=eligible,
             status="preview" if eligible else "unattainable",
             prompt=None if eligible else "Среди предложенных вариантов такого нет. Уточните цель.")
