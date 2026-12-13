"""Synthetic local S1→S2→S3 walkthrough. Never prints attempt credentials."""

import json
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from sandbox.api import make_app
from sandbox.core import Sandbox


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 13, 10, tzinfo=UTC)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def answer(job):
    value = job["input"]
    if job["node_id"] == "s1":
        complete = value["order_ref"] is not None
        return {
            "order_ref": value["order_ref"],
            "valid": complete,
            "missing": [] if complete else ["order_ref"],
        }
    complete = (
        value["order_ref"] is not None and value["valid"] and not value["missing"]
    )
    return {"sent": complete, "reason": None if complete else "order_ref"}


def main():
    clock = Clock()
    box = Sandbox(clock=clock)
    # Explicit TEST-ONLY stand-ins for Backend A12 (confirmed four scenarios) and T4.
    box.prepare_sch1("t1", confirmed=True, scenario_ids={"sc1", "sc2", "sc3", "sc4"})
    client = TestClient(make_app(box), raise_server_exceptions=False)
    info = client.get("/info?task_id=t1")
    assert info.status_code == 200
    token, _ = box.start_attempt(
        task_id="t1",
        submission_id="example1",
        participant_id="synthetic",
        title="Открытые примеры",
        mode="examples",
    )
    headers = {"Authorization": f"Bearer {token}"}

    def pull(request_id):
        reply = client.get(
            "/input", headers={**headers, "Input-Request-Id": request_id}
        )
        assert reply.status_code == 200, reply.json()
        return reply.json()

    def submit(job, output):
        reply = client.post(
            "/output",
            headers=headers,
            json={
                "test_id": job["test_id"],
                "node_id": job["node_id"],
                "schema_version": job["schema_version"],
                "output": output,
            },
        )
        assert reply.status_code == 200, reply.json()
        return reply.json()

    examples = []
    for i in range(8):
        job = pull(f"example{i}")
        examples.append((job["node_id"], job["input"]["order_ref"] is not None))
        submit(job, answer(job))
    assert pull("exampleDone") == {"state": "finished"}
    assert box.results("example1")["stage_summary"][0]["passed"] == 8

    token, _ = box.start_attempt(
        task_id="t1",
        submission_id="evaluation1",
        participant_id="synthetic",
        title="Закрытая оценка",
        mode="evaluation",
        implementation_id="impl1",
        estimate_id="est1",
        estimate_revision=1,
    )
    headers = {"Authorization": f"Bearer {token}"}
    for i in range(40):
        job = pull(f"node{i}")
        submit(job, answer(job))
    representative = None
    for i in range(20):
        first = pull(f"chain{i}first")
        actual = answer(first)
        if i == 0:  # form-valid but incorrect; next step MUST see this exact value
            actual["valid"] = False
            actual["missing"] = ["order_ref"]
        receipt = submit(first, actual)
        second = pull(f"chain{i}second")
        assert second["input"] == actual
        submit(second, answer(second))
        if i == 0:
            representative = {
                "s1_input": first["input"],
                "s1_output": actual,
                "receipt": receipt,
                "s2_input": second["input"],
                "s2_output": answer(second),
            }
        clock.advance(3)
    assert pull("chainDone") == {"state": "finished"}
    print(
        json.dumps(
            {
                "info": {
                    "task_id": info.json()["task_id"],
                    "schema_version": info.json()["schema_version"],
                    "nodes": [n["node_id"] for n in info.json()["nodes"]],
                },
                "examples_branches": sorted(set(examples)),
                "exchange": representative,
                "business": box.observations("evaluation1")["business"],
                "stage_summary": box.results("evaluation1")["stage_summary"],
                "evaluation_details": box.results("evaluation1")["details"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
