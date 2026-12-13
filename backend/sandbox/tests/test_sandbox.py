"""Synthetic, test-only A12/T4 fixtures; no backend publication or real data."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from sandbox.api import make_app
from sandbox.core import Sandbox, SandboxError


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


@pytest.fixture
def rig():
    clock = Clock()
    box = Sandbox(clock=clock)
    box.prepare_sch1("t1", confirmed=True, scenario_ids={"sc1", "sc2", "sc3", "sc4"})
    client = TestClient(make_app(box), raise_server_exceptions=False)

    def start(mode="examples", user="u1", submission="sub1"):
        token, expiry = box.start_attempt(
            task_id="t1",
            submission_id=submission,
            participant_id=user,
            title="Синтетический прогон",
            mode=mode,
            implementation_id="impl1" if mode == "evaluation" else None,
            estimate_id="est1" if mode == "evaluation" else None,
            estimate_revision=1 if mode == "evaluation" else None,
        )
        return {"Authorization": f"Bearer {token}"}, expiry

    return clock, box, client, start


def pull(client, headers, request_id):
    return client.get("/input", headers={**headers, "Input-Request-Id": request_id})


def post(client, headers, job, output, **extras):
    return client.post(
        "/output",
        headers=headers,
        json={
            "test_id": job["test_id"],
            "node_id": job["node_id"],
            "schema_version": job["schema_version"],
            "output": output,
            **extras,
        },
    )


def correct(job):
    value = job["input"]
    if job["node_id"] == "s1":
        valid = value["order_ref"] is not None
        return {
            "order_ref": value["order_ref"],
            "valid": valid,
            "missing": [] if valid else ["order_ref"],
        }
    return {"sent": value["valid"], "reason": None if value["valid"] else "order_ref"}


def test_info_and_example_exchange_both_order_branches(rig):
    _, box, client, start = rig
    headers, _ = start()
    info = client.get("/info?task_id=t1")
    assert info.status_code == 200
    assert info.json()["schema_version"] == "sch1"
    assert {node["node_id"] for node in info.json()["nodes"]} == {"s1", "s2"}
    assert "expected" not in info.text and "token" not in info.text
    seen = {"s1": set(), "s2": set()}
    for i in range(8):
        response = pull(client, headers, f"get{i}")
        assert response.status_code == 200
        job = response.json()
        assert job["state"] == "job"
        seen[job["node_id"]].add(job["input"]["order_ref"] is not None)
        out = post(client, headers, job, correct(job), reported_ms="12.5")
        assert out.json() == {"test_id": job["test_id"], "status": "accepted"}
    assert seen == {"s1": {True, False}, "s2": {True, False}}
    assert pull(client, headers, "end").json() == {"state": "finished"}
    result = box.results("sub1")
    assert result["mode"] == "examples" and len(result["details"]) == 8
    assert result["stage_summary"][0]["passed"] == 8
    assert box.submission("sub1")["eligibility"] == "not_applicable"


def node_stage(client, headers):
    for i in range(40):
        job = pull(client, headers, f"node{i}").json()
        assert job["state"] == "job"
        assert post(client, headers, job, correct(job)).status_code == 200


def test_chain_uses_actual_wrong_but_schema_valid_s1_result(rig):
    clock, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    observed = set()
    for i in range(20):
        first = pull(client, headers, f"chain{i}first").json()
        assert first["node_id"] == "s1"
        observed.add(first["input"]["order_ref"] is not None)
        actual = correct(first)
        if i == 0:
            actual["valid"] = False  # valid shape, incorrect for an existing order
            actual["missing"] = ["order_ref"]
        assert post(client, headers, first, actual).json()["status"] == "accepted"
        second = pull(client, headers, f"chain{i}second").json()
        assert second["node_id"] == "s2" and second["test_id"] != first["test_id"]
        assert second["input"] == actual
        result = correct(second)
        if i == 0:
            result = {"sent": False, "reason": "order_ref"}
        assert post(client, headers, second, result).status_code == 200
        clock.advance(3)
    assert observed == {True, False}
    assert pull(client, headers, "end").json() == {"state": "finished"}
    report = box.observations("sub1")
    assert report["business"] == {
        "arrived": 20,
        "completed_in_window": 20,
        "correct_in_window": 19,
    }
    assert report["schedule_source"] == "demo_0_3_57"
    assert box.results("sub1")["details"] is None
    assert box.results("sub1")["stage_summary"][1]["assigned"] == 40
    assert box.results("sub1")["stage_summary"][1]["passed"] == 39
    assert (
        box.submission("sub1")["eligibility"] == "pending"
    )  # Backend decides, not sandbox


def test_duplicate_input_and_lost_receipt_then_conflict(rig):
    clock, box, client, start = rig
    headers, _ = start()
    first = pull(client, headers, "same").json()
    clock.advance(5)
    assert pull(client, headers, "same").json() == first
    out = correct(first)
    assert post(client, headers, first, out).json() == {
        "test_id": first["test_id"],
        "status": "accepted",
    }
    clock.advance(121)
    assert post(client, headers, first, out).json() == {
        "test_id": first["test_id"],
        "status": "accepted",
    }
    assert (
        post(client, headers, first, {**out, "valid": not out["valid"]}).json()[
            "error"
        ]["code"]
        == "OUTPUT_CONFLICT"
    )
    assert pull(client, headers, "same").json()["error"]["code"] == "JOB_CLOSED"
    assert (
        len(
            [
                j
                for j in box.observations("sub1")["jobs"]
                if j["test_id"] == first["test_id"] and j["accepted_at"]
            ]
        )
        == 1
    )


def test_concurrent_pulls_bound_to_distinct_jobs_and_four_slots(rig):
    from concurrent.futures import ThreadPoolExecutor

    _, _, client, start = rig
    headers, _ = start()
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(
            pool.map(lambda i: pull(client, headers, f"parallel{i}").json(), range(8))
        )
    jobs = [answer for answer in answers if answer["state"] == "job"]
    assert len(jobs) == 4 and len({j["test_id"] for j in jobs}) == 4
    assert len([a for a in answers if a["state"] == "wait"]) == 4
    assert pull(client, headers, "parallel0").json() == answers[0]


def test_invalid_output_cross_attempt_and_expiry(rig):
    clock, _, client, start = rig
    one, _ = start()
    two, _ = start(user="u2", submission="sub2")
    job = pull(client, one, "pull").json()
    assert (
        post(client, two, job, correct(job)).json()["error"]["code"] == "TEST_NOT_FOUND"
    )
    bad = post(client, one, job, {"order_ref": None, "valid": True})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "OUTPUT_INVALID"
    assert post(client, one, job, correct(job)).status_code == 200
    other = pull(client, one, "other").json()
    clock.advance(121)
    assert (
        post(client, one, other, correct(other)).json()["error"]["code"]
        == "TEST_EXPIRED"
    )
    assert pull(client, one, "other").json()["error"]["code"] == "TEST_EXPIRED"
    clock.advance(7080)
    assert (
        pull(client, one, "expired").json()["error"]["code"] == "ATTEMPT_TOKEN_INVALID"
    )


def test_connection_clock_only_starts_on_input_and_window_is_not_test_timeout(rig):
    clock, box, client, start = rig
    headers, _ = start("evaluation")
    assert client.get("/info?task_id=t1").status_code == 200
    assert box.submission("sub1")["status"] == "waiting_for_connection"
    clock.advance(120)
    assert pull(client, headers, "atBoundary").json()["state"] == "job"
    node_stage_already_first = pull(client, headers, "atBoundary").json()
    assert node_stage_already_first["state"] == "job"


def test_unissued_business_arrivals_remain_arrivals_not_wrong_answers(rig):
    clock, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    clock.advance(60)
    assert pull(client, headers, "windowEnd").json() == {"state": "finished"}
    report = box.observations("sub1")
    assert report["business"] == {
        "arrived": 20,
        "completed_in_window": 0,
        "correct_in_window": 0,
    }
    assert box.results("sub1")["stage_summary"][1]["assigned"] == 0
    assert all(
        j["outcome"] == "unissued" for j in report["jobs"] if j["stage"] == "chain"
    )


def test_platform_failure_yields_safe_report_without_fake_measurements(rig):
    _, box, client, start = rig
    headers, _ = start("evaluation")
    pull(client, headers, "issued")
    box.mark_platform_failed("sub1", "SCHEDULER_FAILURE")
    assert box.submission("sub1")["status"] == "failed"
    assert box.submission("sub1")["eligibility"] == "unresolved"
    assert box.results("sub1")["stage_summary"] == []
    assert box.results("sub1")["details"] is None
    assert box.observations("sub1")["measurements"] is None
    assert "token" not in str(box.results("sub1"))
    assert pull(client, headers, "again").json()["error"]["code"] == "JOB_CLOSED"


def test_request_validation_and_version_binding(rig):
    _, box, client, start = rig
    headers, _ = start()
    assert client.get("/info?task_id=t1&task_id=t2").status_code == 400
    assert (
        client.request("GET", "/info?task_id=t1", content=b"unexpected").status_code
        == 400
    )
    assert client.get("/info?task_id=t1&schema_version=sch2").status_code == 404
    assert pull(client, headers, "bad id").status_code == 400
    assert (
        client.get(
            "/input?attempt_token=secret", headers={**headers, "Input-Request-Id": "x"}
        ).status_code
        == 400
    )
    job = pull(client, headers, "good").json()
    wrong_node = {**correct(job), "extra": 1}
    assert post(client, headers, job, wrong_node).status_code == 422
    assert (
        post(client, headers, {**job, "node_id": "s2"}, correct(job)).json()["error"][
            "code"
        ]
        == "NODE_MISMATCH"
    )
    assert (
        post(client, headers, {**job, "schema_version": "sch2"}, correct(job)).json()[
            "error"
        ]["code"]
        == "SCHEMA_MISMATCH"
    )
    assert (
        post(client, headers, job, correct(job), reported_ms="1e3").status_code == 400
    )
    duplicate = (
        f'{{"test_id":"{job["test_id"]}","test_id":"{job["test_id"]}",'
        '"node_id":"s1","schema_version":"sch1","output":{}}'
    )
    assert client.post("/output", headers=headers, content=duplicate).status_code == 400
    assert post(client, headers, job, correct(job)).status_code == 200
    with pytest.raises(SandboxError, match="RESULTS_NOT_READY"):
        box.results("sub1")


def test_chain_job_has_ten_second_deadline_and_window_is_separate(rig):
    clock, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    job = pull(client, headers, "chain1").json()
    assert job["state"] == "job"
    assert job["deadline_at"] == (
        clock.value + timedelta(seconds=10)
    ).isoformat().replace("+00:00", "Z")
    clock.advance(10)
    assert post(client, headers, job, correct(job)).status_code == 200
    second = pull(client, headers, "chain2").json()
    clock.advance(11)
    assert (
        post(client, headers, second, correct(second)).json()["error"]["code"]
        == "TEST_EXPIRED"
    )
    assert box.submission("sub1")["status"] == "running"
    assert box.observations("sub1")["business"]["arrived"] == 8


def test_concurrent_output_conflict_keeps_first_and_only_one_progression(rig):
    from concurrent.futures import ThreadPoolExecutor

    _, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    job = pull(client, headers, "chain1").json()
    good = correct(job)
    bad = {**good, "valid": not good["valid"]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(
            pool.map(lambda value: post(client, headers, job, value), [good, bad])
        )
    assert sorted(reply.status_code for reply in replies) == [200, 409]
    assert (
        sum(
            j["case_id"] == "case1" and j["step_id"] == "s2"
            for j in box.observations("sub1")["jobs"]
        )
        == 1
    )
    assert post(client, headers, job, good).status_code in {200, 409}


def test_preparation_and_t4_guards(rig):
    _, box, _, start = rig
    with pytest.raises(ValueError, match="A12"):
        box.prepare_sch1("t2", confirmed=True, scenario_ids={"sc1"})
    with pytest.raises(ValueError, match="estimate"):
        box.start_attempt(
            task_id="t1",
            submission_id="subMissing",
            participant_id="u1",
            title="Без оценки",
            mode="evaluation",
        )
    start("evaluation")
    with pytest.raises(ValueError, match="active evaluation"):
        start("evaluation", submission="subSecond")


def test_active_evaluation_released_after_connection_timeout(rig):
    clock, box, client, start = rig
    first, _ = start("evaluation")
    clock.advance(121)
    second, _ = start("evaluation", submission="subNext")
    assert first != second
    assert box.submission("sub1")["status"] == "evaluated"
    assert pull(client, first, "old").json() == {"state": "finished"}
    assert pull(client, second, "new").json()["state"] == "job"


def test_token_lifetime_covers_slow_serial_node_stage_and_chain(rig):
    clock, box, client, start = rig
    headers, expiry = start("evaluation")
    assert datetime.fromisoformat(
        expiry.replace("Z", "+00:00")
    ) - clock.value > timedelta(seconds=40 * 120 + 60 + 120)
    assert pull(client, headers, "first").json()["state"] == "job"


def test_started_evaluation_releases_slot_when_key_expires(rig):
    clock, box, client, start = rig
    headers, expiry = start("evaluation")
    completed = pull(client, headers, "first").json()
    assert post(client, headers, completed, correct(completed)).status_code == 200
    clock.advance(7199)
    last = pull(client, headers, "last").json()
    assert last["deadline_at"] == expiry
    clock.advance(1)
    assert post(client, headers, last, correct(last)).status_code == 401
    next_headers, _ = start("evaluation", submission="subNext")
    assert pull(client, next_headers, "new").json()["state"] == "job"
    assert box.submission("sub1")["status"] == "evaluated"
    nodes, chain = box.results("sub1")["stage_summary"]
    assert (nodes["assigned"], nodes["passed"], nodes["timed_out"]) == (2, 1, 1)
    assert chain["assigned"] == 0


def test_chain_stops_counting_arrivals_after_the_key_expires(rig):
    clock, box, client, start = rig
    headers, _ = start("evaluation")
    first = pull(client, headers, "first").json()
    assert post(client, headers, first, correct(first)).status_code == 200
    clock.advance(7198)
    for i in range(39):
        job = pull(client, headers, f"node{i}").json()
        assert post(client, headers, job, correct(job)).status_code == 200
    clock.advance(60)
    assert box.submission("sub1")["status"] == "evaluated"
    assert box.observations("sub1")["business"]["arrived"] == 1


def test_duplicate_output_requires_same_json_types(rig):
    _, _, client, start = rig
    headers, _ = start()
    job = pull(client, headers, "first").json()
    output = correct(job)
    receipt = post(client, headers, job, output).json()
    changed = {**output, "valid": int(output["valid"])}
    response = post(client, headers, job, changed)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "OUTPUT_CONFLICT"
    assert post(client, headers, job, output).json() == receipt


def test_long_submission_id_still_generates_valid_public_test_id(rig):
    _, _, client, start = rig
    headers, _ = start(submission="a" * 64)
    job = pull(client, headers, "one").json()
    assert len(job["test_id"]) <= 64
    assert post(client, headers, job, correct(job)).status_code == 200


def test_arrivals_follow_schedule_instead_of_counting_future_jobs(rig):
    clock, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    assert box.observations("sub1")["business"]["arrived"] == 1
    clock.advance(3)
    assert box.observations("sub1")["business"]["arrived"] == 2


def test_unauthorized_requests_do_not_issue_or_accept_jobs(rig):
    _, box, client, start = rig
    headers, _ = start()
    missing = client.get("/input", headers={"Input-Request-Id": "one"})
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "ATTEMPT_TOKEN_INVALID"
    assert box.submission("sub1")["status"] == "waiting_for_connection"
    job = pull(client, headers, "one").json()
    assert client.post("/output", json={"test_id": job["test_id"]}).status_code == 401
    assert post(client, headers, job, correct(job)).status_code == 200


def test_missing_order_cannot_be_reported_as_successful_send(rig):
    _, box, client, start = rig
    headers, _ = start()
    for i in range(8):
        job = pull(client, headers, f"step{i}").json()
        output = correct(job)
        if job["node_id"] == "s2" and job["input"]["order_ref"] is None:
            output = {"sent": True, "reason": None}
        assert post(client, headers, job, output).status_code == 200
    details = box.results("sub1")["details"]
    incorrect = [
        d for d in details if d["step_id"] == "s2" and d["input"]["order_ref"] is None
    ]
    assert len(incorrect) == 2
    assert all(not d["passed"] and d["reason"] == "INCORRECT_RESULT" for d in incorrect)
    assert box.results("sub1")["stage_summary"][0]["passed"] == 6


def test_reported_time_is_diagnostic_and_does_not_replace_server_elapsed(rig):
    clock, box, client, start = rig
    headers, _ = start()
    first = pull(client, headers, "first").json()
    clock.advance(2)
    post(client, headers, first, correct(first), reported_ms="99999")
    second = pull(client, headers, "second").json()
    post(client, headers, second, correct(second), reported_ms="99999")
    for i in range(6):
        job = pull(client, headers, f"remaining{i}").json()
        post(client, headers, job, correct(job))
    summary = box.results("sub1")["stage_summary"][0]
    assert summary["mean_reported_ms"] == "99999"
    assert summary["mean_elapsed_ms"] == "250.0"
    assert summary["mean_wait_ms"] == "1750.0"


def test_error_after_platform_failure_does_not_return_stale_wait(rig):
    _, box, client, start = rig
    headers, _ = start()
    for i in range(4):
        pull(client, headers, f"slot{i}")
    assert pull(client, headers, "waiting").json()["state"] == "wait"
    box.mark_platform_failed("sub1", "INTERNAL_FAILURE")
    assert pull(client, headers, "waiting").json()["error"]["code"] == "JOB_CLOSED"


def test_deadline_serialization_preserves_fractional_issuance_time(rig):
    clock, _, client, start = rig
    clock.value += timedelta(microseconds=500000)
    headers, _ = start()
    job = pull(client, headers, "fractional").json()
    assert job["deadline_at"] == "2026-12-13T10:02:00.500000Z"
    clock.advance(120)
    assert post(client, headers, job, correct(job)).status_code == 200


def test_simultaneous_identical_posts_share_one_receipt_and_one_continuation(rig):
    from concurrent.futures import ThreadPoolExecutor

    _, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    job = pull(client, headers, "chain1").json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(
            pool.map(lambda _: post(client, headers, job, correct(job)), range(2))
        )
    assert [r.json() for r in replies] == [
        {"test_id": job["test_id"], "status": "accepted"}
    ] * 2
    report = box.observations("sub1")
    assert (
        sum(j["case_id"] == "case1" and j["step_id"] == "s2" for j in report["jobs"])
        == 1
    )
    assert (
        sum(
            j["test_id"] == job["test_id"] and j["accepted_at"] is not None
            for j in report["jobs"]
        )
        == 1
    )


def test_expired_issued_node_counts_failure_and_does_not_stop_remaining_jobs(rig):
    clock, box, client, start = rig
    headers, _ = start()
    for i in range(4):
        assert pull(client, headers, f"first{i}").json()["state"] == "job"
    waiting = pull(client, headers, "waiting").json()
    assert waiting == {"state": "wait", "retry_after_ms": 500}
    clock.advance(121)
    assert pull(client, headers, "waiting").json() == waiting
    for i in range(4):
        job = pull(client, headers, f"next{i}").json()
        assert job["state"] == "job"
        assert post(client, headers, job, correct(job)).status_code == 200
    assert pull(client, headers, "done").json() == {"state": "finished"}
    assert pull(client, headers, "done").json() == {"state": "finished"}
    summary = box.results("sub1")["stage_summary"][0]
    assert summary["assigned"] == 8 and summary["passed"] == 4
    assert summary["timed_out"] == 4
    assert (
        sum(d["reason"] == "TEST_EXPIRED" for d in box.results("sub1")["details"]) == 4
    )


def test_explicit_schedule_is_not_mislabeled_as_default(rig):
    _, box, client, _ = rig
    token, _ = box.start_attempt(
        task_id="t1",
        submission_id="explicit1",
        participant_id="u1",
        title="Явное расписание",
        mode="evaluation",
        implementation_id="impl1",
        estimate_id="est1",
        estimate_revision=1,
        schedule=tuple(range(0, 60, 3)),
    )
    headers = {"Authorization": f"Bearer {token}"}
    node_stage(client, headers)
    assert box.observations("explicit1")["schedule_source"] == "supplied_test_schedule"


@pytest.mark.parametrize("delay, expected_completed", [(3, 20), (4, 19)])
def test_chain_window_boundary_counts_completion_separately_from_test_success(
    rig, delay, expected_completed
):
    clock, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    for i in range(20):
        first = pull(client, headers, f"business{i}first").json()
        assert post(client, headers, first, correct(first)).status_code == 200
        second = pull(client, headers, f"business{i}second").json()
        if i == 19:
            clock.advance(delay)
        assert post(client, headers, second, correct(second)).status_code == 200
        if i < 19:
            clock.advance(3)
    assert pull(client, headers, "end").json() == {"state": "finished"}
    business = box.observations("sub1")["business"]
    assert business == {
        "arrived": 20,
        "completed_in_window": expected_completed,
        "correct_in_window": expected_completed,
    }
    assert box.results("sub1")["stage_summary"][1]["passed"] == 40


def test_t14_does_not_claim_current_cost_revision_without_backend(rig):
    _, box, client, start = rig
    headers, _ = start("evaluation")
    node_stage(client, headers)
    assert box.submission("sub1")["estimate_revision"] == 1  # T4 binding
    box.mark_platform_failed("sub1", "SCHEDULER_FAILURE")
    assert box.results("sub1")["estimate_revision"] is None  # E4/E5 not integrated


def test_closed_node_tests_do_not_reuse_open_order_numbers(rig):
    _, box, _, start = rig
    start("examples", submission="public")
    start("evaluation", submission="hidden")
    assert len(box.attempts["public"].jobs) == 8
    # Null-only scenarios cannot be disjoint under the public sch1 schema.
    open_refs = {
        j.input["order_ref"]
        for j in box.attempts["public"].jobs
        if j.input["order_ref"] is not None
    }
    closed_refs = {
        j.input["order_ref"]
        for j in box.attempts["hidden"].jobs
        if j.input["order_ref"] is not None
    }
    assert len(open_refs) == 4 and len(closed_refs) == 20
    assert open_refs.isdisjoint(closed_refs)


def test_submission_title_is_t4_title_not_synthetic_placeholder(rig):
    _, box, _, _ = rig
    box.start_attempt(
        task_id="t1",
        submission_id="titled",
        participant_id="u1",
        mode="examples",
        title="Проверка · Б",
    )
    assert box.submission("titled")["title"] == "Проверка · Б"
