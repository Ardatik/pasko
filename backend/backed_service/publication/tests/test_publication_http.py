import json
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from backed_service.publication.tests.local_http import A6, BRIEF, INTENT, running


def state(app):
    with closing(sqlite3.connect(app.path)) as db:
        return (
            db.execute(
                "SELECT revision,stage,selected_prd_id FROM publication_source WHERE diagnosis_id=?",
                ("d1",),
            ).fetchone(),
            db.execute(
                "SELECT task_id,samples_status,sandbox_status FROM published_task"
            ).fetchall(),
            db.execute(
                "SELECT task_id,delivered_at FROM sandbox_registration"
            ).fetchall(),
            db.execute("SELECT COUNT(*) FROM publication_receipt").fetchone()[0],
        )


def change_fixture(app, sql, args=()):
    with closing(sqlite3.connect(app.path)) as db, db:
        db.execute(sql, args)


class PublicationHTTP(unittest.TestCase):
    def error(self, reply, status, code):
        n, out, headers = reply
        self.assertEqual((n, out.get("error", {}).get("code")), (status, code), out)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(
            set(out["error"]),
            {"code", "message", "issues", "current_revision", "request_id"},
        )
        return out

    def test_disconnect_reconcile_replay(self):
        with running() as app:
            app.call("POST", A6, key="one", body=INTENT, discard=True)
            for _ in range(100):
                status, receipt, _ = app.call("GET", "/commands/one")
                if status == 200 and receipt["state"] == "committed":
                    break
                self.assertTrue(
                    (
                        status == 404
                        and receipt.get("error", {}).get("code") == "COMMAND_UNKNOWN"
                    )
                    or (status == 200 and receipt["state"] == "processing"),
                    receipt,
                )
                time.sleep(0.025)
            self.assertEqual(
                (status, receipt["state"], receipt["http_status"]),
                (200, "committed", 201),
            )
            task = receipt["body"]["task_id"]
            app.stop()
            app.start()
            self.assertEqual(app.call("GET", "/commands/one")[:2], (200, receipt))
            # Canonical intent, not the byte order or obsolete process revision.
            replay = app.call(
                "POST", A6, key="one", body=dict(reversed(list(INTENT.items())))
            )
            self.assertEqual(replay[:2], (201, receipt["body"]))
            self.assertEqual(app.call("GET", "/tasks/" + task)[1]["task_id"], task)
            self.error(
                app.call("POST", A6, key="one", body={**INTENT, "prd_id": "prd1"}),
                409,
                "KEY_REUSED",
            )
            self.assertEqual(
                state(app),
                (
                    (16, "published", "prd2"),
                    [(task, "requested", "waiting_samples")],
                    [(task, None)],
                    1,
                ),
            )
            print(
                f"\ndropped A6 -> C2 committed/201 -> replay 201 {task}; tasks=1 receipts=1 registrations=1 delivered=0",
                flush=True,
            )

    def test_denials_leave_no_business_state_or_receipt(self):
        with running() as app:
            before = state(app)
            for who, status, code in [
                ("executor", 403, "FORBIDDEN"),
                ("other", 404, "NOT_FOUND"),
                ("other_space", 404, "NOT_FOUND"),
                (None, 401, "SESSION_REQUIRED"),
            ]:
                self.error(
                    app.call("POST", A6, key="denied", body=INTENT, who=who),
                    status,
                    code,
                )
                self.assertEqual(state(app), before)
            self.error(
                app.call(
                    "POST",
                    A6,
                    key="denied",
                    body=INTENT,
                    headers={"X-CSRF-Token": "wrong"},
                ),
                403,
                "CSRF_INVALID",
            )
            self.error(app.call("GET", "/commands/denied"), 404, "COMMAND_UNKNOWN")
            self.assertEqual(state(app), before)
            print(
                "\nexecutor A6 403 FORBIDDEN; revision=15 tasks=0 registrations=0 receipts=0",
                flush=True,
            )

    def test_c2_reauthorizes_the_object(self):
        with running() as app:
            status, body, _ = app.call("POST", A6, key="one", body=INTENT)
            self.assertEqual(status, 201)
            for who in ("other", "other_space", "executor"):
                self.error(
                    app.call("GET", "/commands/one", who=who), 404, "COMMAND_UNKNOWN"
                )
            path = "/tasks/" + body["task_id"]
            for who in ("other", "other_space"):
                self.error(app.call("GET", path, who=who), 404, "NOT_FOUND")
            self.error(app.call("GET", path, who=None), 401, "SESSION_REQUIRED")
            # Losing object access must revoke even the original user's receipt and replay.
            change_fixture(app, "UPDATE publication_source SET owner_id='new_owner'")
            self.error(app.call("GET", "/commands/one"), 404, "COMMAND_UNKNOWN")
            self.error(app.call("POST", A6, key="one", body=INTENT), 404, "NOT_FOUND")

    def test_rejected_receipt_replays_even_after_revision_changes(self):
        with running() as app:
            bad = {**INTENT, "base_revision": 14}
            error = self.error(
                app.call("POST", A6, key="stale", body=bad), 409, "REVISION_CONFLICT"
            )
            self.assertEqual(error["error"]["current_revision"], 15)
            self.assertEqual(
                app.call("GET", "/commands/stale")[:2],
                (200, {"state": "rejected", "http_status": 409, "body": error}),
            )
            self.assertEqual(app.call("POST", A6, key="fresh", body=INTENT)[0], 201)
            self.assertEqual(
                app.call("POST", A6, key="stale", body=bad)[:2], (409, error)
            )
            self.error(
                app.call("POST", A6, key="other", body={**INTENT, "prd_id": "prd1"}),
                409,
                "ALREADY_PUBLISHED",
            )
            self.assertEqual(state(app)[0], (16, "published", "prd2"))

    def test_processing_is_visible_only_to_owner_and_has_no_result_yet(self):
        with (
            running() as app,
            ThreadPoolExecutor(max_workers=1) as pool,
            closing(sqlite3.connect(app.path)) as barrier,
        ):
            # Hold the writer slot; uncommitted operations cannot leak partial state.
            barrier.execute("BEGIN IMMEDIATE")
            job = pool.submit(app.call, "POST", A6, key="held", body=INTENT)
            try:
                for _ in range(50):
                    status, receipt, _ = app.call("GET", "/commands/held")
                    if status == 200:
                        break
                    time.sleep(0.01)
                self.assertEqual(
                    (status, receipt),
                    (200, {"state": "processing", "http_status": None, "body": None}),
                )
                self.error(
                    app.call("POST", A6, key="held", body=INTENT),
                    409,
                    "COMMAND_PENDING",
                )
                self.error(
                    app.call("POST", A6, key="held", body={**INTENT, "prd_id": "prd1"}),
                    409,
                    "KEY_REUSED",
                )
                self.error(
                    app.call("GET", "/commands/held", who="other"),
                    404,
                    "COMMAND_UNKNOWN",
                )
                self.assertEqual(state(app)[1:], ([], [], 0))
            finally:
                barrier.rollback()
            self.assertEqual(job.result()[0], 201)
            self.assertEqual(app.call("GET", "/commands/held")[1]["state"], "committed")

    def test_competing_intentions_cannot_publish_two_prds(self):
        with running() as app, ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(
                    app.call, "POST", A6, key=prd, body={**INTENT, "prd_id": prd}
                )
                for prd in ("prd1", "prd2")
            ]
            results = sorted(job.result()[:2] for job in jobs)
            self.assertEqual([r[0] for r in results], [201, 409])
            self.assertEqual(results[1][1]["error"]["code"], "ALREADY_PUBLISHED")
            chosen = results[0][1]["selected_prd_id"]
            actual = state(app)
            self.assertEqual(actual[0], (16, "published", chosen))
            self.assertEqual([len(actual[1]), len(actual[2]), actual[3]], [1, 1, 2])

    def test_rollback_on_registration_or_receipt_storage_failure(self):
        with running() as app:
            baseline = state(app)
            for table in ("sandbox_registration", "publication_receipt"):
                change_fixture(
                    app,
                    f"CREATE TRIGGER broken BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT,'test failure'); END",
                )
                self.error(
                    app.call("POST", A6, key="retry", body=INTENT),
                    503,
                    "TEMPORARILY_UNAVAILABLE",
                )
                self.error(app.call("GET", "/commands/retry"), 404, "COMMAND_UNKNOWN")
                self.assertEqual(state(app), baseline)
                change_fixture(app, "DROP TRIGGER broken")
            self.assertEqual(app.call("POST", A6, key="retry", body=INTENT)[0], 201)

    def test_unreviewed_or_malformed_public_snapshot_cannot_be_published(self):
        with running() as app:
            change_fixture(
                app, "UPDATE publication_prd SET reviewed=0 WHERE prd_id='prd2'"
            )
            private_brief = json.loads(json.dumps(BRIEF))
            private_brief["steps"][0]["private_source"] = "PRIVATE_MARKER"
            for idx, mutate in enumerate((None, private_brief)):
                if mutate:
                    change_fixture(
                        app,
                        "UPDATE publication_prd SET reviewed=1,brief=? WHERE prd_id=?",
                        (json.dumps(mutate), "prd2"),
                    )
                denied = self.error(
                    app.call("POST", A6, key=f"unsafe{idx}", body=INTENT),
                    422,
                    "PUBLICATION_NOT_SAFE",
                )
                self.assertNotIn("PRIVATE_MARKER", json.dumps(denied))
                self.assertEqual(state(app)[:3], ((15, "ready", None), [], []))

    def test_invalid_inputs_and_preconditions(self):
        with running() as app:
            for raw, status, code in [
                (b"{", 400, "BAD_REQUEST"),
                (b'{"prd_id":"p","prd_id":"q"}', 400, "BAD_REQUEST"),
                (b"{}", 422, "VALIDATION_FAILED"),
                (
                    json.dumps({**INTENT, "user_id": "other"}).encode(),
                    422,
                    "VALIDATION_FAILED",
                ),
                (
                    json.dumps({**INTENT, "base_revision": True}).encode(),
                    422,
                    "VALIDATION_FAILED",
                ),
            ]:
                self.error(app.call("POST", A6, key="bad", raw=raw), status, code)
            self.error(app.call("POST", A6, key=None, body=INTENT), 400, "BAD_REQUEST")
            self.error(
                app.call(
                    "POST",
                    A6,
                    key="bad",
                    body=INTENT,
                    headers={"Content-Type": "text/plain"},
                ),
                415,
                "UNSUPPORTED_MEDIA",
            )
            self.error(
                app.call("POST", A6 + "?owner=x", key="bad", body=INTENT),
                400,
                "BAD_REQUEST",
            )
            self.error(app.call("GET", "/commands/bad"), 404, "COMMAND_UNKNOWN")
            for field in ("proposal_id", "prd_id"):
                self.error(
                    app.call("POST", A6, key=field, body={**INTENT, field: "old"}),
                    409,
                    "PRD_STALE",
                )
            change_fixture(app, "UPDATE publication_source SET stage='generating'")
            self.error(
                app.call("POST", A6, key="early", body=INTENT), 409, "INVALID_STATE"
            )
            self.assertEqual(state(app)[:3], ((15, "generating", None), [], []))

    def test_selected_prd_survives_server_restart(self):
        with running() as app:
            status, body, _ = app.call("POST", A6, key="intent1", body=INTENT)
            self.assertEqual(status, 201, body)
            task = body["task_id"]
            self.assertRegex(task, r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
            self.assertEqual(
                body,
                dict(
                    process_id="p1",
                    revision=16,
                    selected_prd_id="prd2",
                    task_id=task,
                    publication_status="published",
                    samples_status="requested",
                    sandbox_status="waiting_samples",
                ),
            )
            path = "/tasks/" + task
            status, card, headers = app.call("GET", path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(card["brief"], BRIEF)
            self.assertEqual(card["task_id"], task)
            self.assertEqual(card["task_revision"], 1)
            self.assertEqual(card["state"], "open")
            self.assertEqual(card["sandbox_status"], body["sandbox_status"])
            self.assertIn("view_samples", card["actions"])
            self.assertIsNone(card["participation_status"])
            app.stop()
            app.start()
            self.assertEqual(app.call("GET", path)[:2], (200, card))
            status, public, _ = app.call("GET", path, who="executor")
            self.assertEqual(status, 200)
            self.assertEqual(public["brief"], BRIEF)
            self.assertEqual(public["participation_status"], "none")
            self.assertIn("join", public["actions"])
            self.assertFalse(
                {"view_samples", "run_examples", "run_evaluation"}
                & set(public["actions"])
            )
            self.assertEqual(
                set(public),
                {
                    "task_id",
                    "task_revision",
                    "state",
                    "title",
                    "summary",
                    "published_at",
                    "sandbox_status",
                    "participation_status",
                    "participation_id",
                    "brief",
                    "notice",
                    "actions",
                },
            )
            print(
                f"\nA6 201 {task} requested/waiting_samples; T2 200 before/after restart; executor: {public['actions']}",
                flush=True,
            )
