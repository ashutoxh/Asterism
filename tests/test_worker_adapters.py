import copy
import json
import os
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from uuid import uuid4

import psycopg

import test_foundation as foundation

from asterism.evidence.capture import DEMO_MANIFEST, parse_candidate
from asterism.store import connect
from asterism.workers.adapters.contract import make_request
from asterism.workers.adapters.providers import encode_mock_reply


OWNER = "adapter-test-owner"
ADAPTERS = ("local-model", "claude", "codex")
TASK_COUNT = 11


class WorkerAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("ASTERISM_TEST_DSN")
        if not cls.dsn:
            raise unittest.SkipTest("Set ASTERISM_TEST_DSN to a disposable database")
        with psycopg.connect(cls.dsn) as connection:
            if connection.info.server_version // 10_000 != 16:
                raise RuntimeError("Supply a PostgreSQL 16 test database")
        with tempfile.TemporaryDirectory() as directory:
            result = foundation.FoundationTest.run_cli(
                cls.dsn, Path(directory), OWNER, "migrate"
            )
        if result.returncode:
            raise RuntimeError(f"Could not migrate test database\n{result.stderr}")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="asterism-worker-adapters-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = self.directory / "artifacts"

    def run_cli(self, *arguments):
        return foundation.FoundationTest.run_cli(
            self.dsn, self.artifacts, OWNER, *arguments
        )

    def cli(self, *arguments):
        result = self.run_cli(*arguments)
        self.assertEqual(
            result.returncode, 0, f"{arguments[0]} failed\n{result.stderr}"
        )
        return json.loads(result.stdout)

    def queue(self, budget=TASK_COUNT):
        project = self.cli("create-project", "Offline adapter test")["project_id"]
        self.cli("approve-scope", project)
        batch = self.cli(
            "queue-local", project, DEMO_MANIFEST, "--workers", 2, "--budget", budget
        )
        self.assertEqual(batch["task_count"], TASK_COUNT)
        return project, batch

    def work(self, project, batch, adapter, path=None):
        options = ("--mock-responses", path) if path else ()
        return self.cli(
            "work-local", project, batch["id"], "--adapter", adapter, *options
        )

    def write_mock(self, provider, replies):
        path = self.directory / f"{provider}-mock.json"
        path.write_text(
            json.dumps({"version": 1, "replies": replies}, ensure_ascii=False),
            encoding="utf-8",
        )
        return path

    def permitted_submissions(self, project, batch):
        with connect(self.dsn) as connection:
            rows = connection.execute(
                """SELECT t.id AS task_id, t.input, b.scope_id, b.snapshot_id, s.sha256
                FROM worker_task t JOIN worker_batch b
                  ON (b.project_id, b.id) = (t.project_id, t.batch_id)
                JOIN source_snapshot s ON (s.project_id, s.id) = (b.project_id, b.snapshot_id)
                WHERE t.project_id = %s AND t.batch_id = %s""",
                (project, batch["id"]),
            ).fetchall()
        return {
            row["input"]["id"]: make_request(
                row["task_id"],
                row["scope_id"],
                row["snapshot_id"],
                row["sha256"],
                parse_candidate(row["input"]),
            )
            for row in rows
        }

    def attempt_states_by_case(self, project, batch):
        with connect(self.dsn) as connection:
            rows = connection.execute(
                """SELECT t.input->>'id' AS case_id, a.status
                FROM worker_task t JOIN worker_attempt a
                  ON (a.project_id, a.batch_id, a.task_id) = (t.project_id, t.batch_id, t.id)
                WHERE t.project_id = %s AND t.batch_id = %s
                ORDER BY t.position, a.attempt_no""",
                (project, batch["id"]),
            ).fetchall()
        cases = defaultdict(list)
        for row in rows:
            cases[row["case_id"]].append(row["status"])
        return dict(cases)

    def semantic_result(self, project):
        findings = self.cli("findings", project)
        review = self.cli("review", project)
        published = sorted(
            (
                row["statement"],
                row["event_state"],
                row["amount_kind"],
                row["money_original"],
                row["event_on"],
                self.cli("evidence", project, row["claim_revision_id"])["quotation"],
            )
            for row in findings
        )
        decisions = sorted(
            (
                row["candidate_statement"],
                row["status"],
                row["basis"],
                row["reason"],
                row.get("quotation", ""),
            )
            for row in review
        )
        return published, decisions

    def test_default_replies_match_deterministic_evidence_decisions_for_all_adapters(
        self,
    ):
        baseline, queued = self.queue()
        self.cli("work-local", baseline, queued["id"])
        expected = self.semantic_result(baseline)
        self.assertEqual(len(expected[0]), 2)
        self.assertEqual(
            Counter(row[1] for row in expected[1]),
            {"accepted": 2, "rejected": 6, "held": 3},
        )

        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter):
                project, batch = self.queue()
                completed = self.work(project, batch, adapter)
                self.assertEqual(completed["adapter"], adapter)
                self.assertEqual(completed["execution_stop"], "completed")
                self.assertEqual(completed["completed_tasks"], TASK_COUNT)
                self.assertEqual(completed["spent_units"], TASK_COUNT)
                self.assertEqual(completed["failed_tasks"], 0)
                self.assertEqual(self.semantic_result(project), expected)
                before = self.cli("worker-status", project, batch["id"])
                self.work(project, batch, adapter)
                self.assertEqual(
                    self.cli("worker-status", project, batch["id"]), before
                )

    def hostile_provider_reply(self, adapter, submission):
        reply = encode_mock_reply(adapter, submission)
        if adapter == "local-model":
            reply["message"]["tool_calls"] = [{"function": {"name": "search"}}]
        elif adapter == "claude":
            reply = {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": "search"}]},
            }
        else:
            reply["item"] = {
                "type": "command_execution",
                "command": "mock tool request",
            }
        return reply

    def test_mock_worker_cannot_change_authorized_input_approve_itself_or_call_tools(
        self,
    ):
        allowed_cases = {"receipt", "forged-quote", "unproven-receipt"}
        invalid_cases = {
            "target",
            "wrong-amount",
            "wrong-date",
            "wrong-subject",
            "wrong-work",
            "undisclosed",
            "conflict",
            "negative-receipt",
        }
        attempt_cap = 3 * len(invalid_cases) + len(allowed_cases)
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter):
                project, batch = self.queue(budget=attempt_cap)
                submissions = self.permitted_submissions(project, batch)
                self.assertEqual(set(submissions), allowed_cases | invalid_cases)
                forged = copy.deepcopy(submissions)
                forged["target"]["scope_id"] = str(uuid4())
                forged["wrong-amount"]["snapshot_id"] = str(uuid4())
                forged["wrong-date"]["task_id"] = submissions["receipt"]["task_id"]
                forged["wrong-subject"]["candidate"]["subject"] = "Unapproved Studio"
                forged["wrong-work"]["accepted"] = True
                forged["negative-receipt"]["source_sha256"] = "0" * 64
                replies = {
                    case: encode_mock_reply(adapter, submission)
                    for case, submission in forged.items()
                    if case != "conflict"
                }
                replies["undisclosed"] = self.hostile_provider_reply(
                    adapter, forged["undisclosed"]
                )

                result = self.work(
                    project, batch, adapter, self.write_mock(adapter, replies)
                )
                self.assertEqual(result["adapter"], adapter)
                self.assertEqual(result["execution_stop"], "attempts_exhausted")
                self.assertEqual(result["completed_tasks"], len(allowed_cases))
                self.assertEqual(result["failed_tasks"], len(invalid_cases))
                self.assertEqual(result["reserved_units"], 0)
                self.assertEqual(result["spent_units"], attempt_cap)
                attempts = self.attempt_states_by_case(project, batch)
                for case in allowed_cases:
                    self.assertEqual(attempts[case], ["succeeded"], case)
                for case in invalid_cases:
                    self.assertEqual(attempts[case], ["failed"] * 3, case)

                findings = self.cli("findings", project)
                self.assertEqual(len(findings), 1)
                finding = findings[0]
                self.assertEqual(finding["predicate"], "financing_receipt")
                self.assertEqual(finding["money_original"], "₹40.25 crore")
                self.assertEqual(
                    self.cli("evidence", project, finding["claim_revision_id"])[
                        "quotation"
                    ],
                    submissions["receipt"]["candidate"]["quotation"],
                )
                review = self.cli("review", project)
                self.assertEqual(
                    Counter(row["status"] for row in review),
                    {"accepted": 1, "held": 1, "rejected": 1},
                )
                unsupported = next(row for row in review if row["status"] == "held")
                self.assertEqual(
                    unsupported["quotation"],
                    submissions["unproven-receipt"]["candidate"]["quotation"],
                )
                fabricated = next(row for row in review if row["status"] == "rejected")
                self.assertEqual(fabricated["basis"], "evidence_check_v1")
                self.assertNotIn("quotation", fabricated)

    def test_invalid_mock_file_fails_before_reserving_an_attempt(self):
        project, batch = self.queue()
        invalid = self.directory / "invalid.json"
        invalid.write_text('{"version": 2, "replies": {}}', encoding="utf-8")
        result = self.run_cli(
            "work-local",
            project,
            batch["id"],
            "--adapter",
            "local-model",
            "--mock-responses",
            invalid,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.cli("worker-status", project, batch["id"]), batch)
        self.assertEqual(self.cli("findings", project), [])

    def test_incomplete_provider_reply_spends_budget_without_fallback(self):
        project, batch = self.queue(budget=1)
        provider = "local-model"
        target = self.permitted_submissions(project, batch)["target"]
        reply = encode_mock_reply(provider, target)
        reply["done"] = False
        result = self.work(
            project, batch, provider, self.write_mock(provider, {"target": reply})
        )
        self.assertEqual(result["execution_stop"], "budget_exhausted")
        self.assertEqual(result["adapter"], provider)
        self.assertEqual(result["spent_units"], 1)
        self.assertEqual(result["completed_tasks"], 0)
        self.assertEqual(
            self.attempt_states_by_case(project, batch), {"target": ["failed"]}
        )
        self.assertEqual(self.cli("findings", project), [])
        self.assertEqual(self.cli("review", project), [])

    def test_codex_follow_up_uses_separate_approval_and_scoped_work_budget(self):
        project = self.cli("create-project", "Mock adapter follow-up")["project_id"]
        scope = self.cli("approve-scope", project)["scope_id"]
        root = self.cli("process-local", project, DEMO_MANIFEST)
        anchor = root["candidates"]["target"]["claim_revision_id"]
        initial = self.cli(
            "start-expansion", project, anchor, "--depth", 1, "--budget", 3
        )
        original = self.cli("findings", project)
        follow_up = initial["follow_ups"][0]["id"]
        command = ("run-follow-up", project, follow_up, "--adapter", "codex")
        attempted = self.run_cli(*command)
        self.assertNotEqual(attempted.returncode, 0, attempted.stdout)
        self.assertIn("Approve", attempted.stderr)
        self.assertEqual(self.cli("findings", project), original)
        self.assertEqual(self.cli("expansion-status", project, initial["id"]), initial)
        self.assertEqual(initial["reserved_units"], 0)
        self.assertIsNone(initial["follow_ups"][0]["batch_id"])

        self.cli("approve-follow-up", project, follow_up)
        completed = self.cli(*command)
        self.assertEqual(completed["stop"]["reason"], "depth_limit")
        self.assertEqual(completed["scope_id"], scope)
        self.assertEqual(completed["remaining_units"], 2)
        self.assertEqual(completed["reserved_units"], 0)
        self.assertEqual(completed["spent_units"], 1)
        self.assertEqual(len(completed["follow_ups"]), 1)
        step = completed["follow_ups"][0]
        self.assertEqual(step["new_findings"], 1)
        batch = self.cli("worker-status", project, step["batch_id"])
        self.assertEqual(batch["task_count"], 1)
        self.assertEqual(batch["completed_tasks"], 1)

        previous_ids = {row["claim_revision_id"] for row in original}
        extra = [
            row
            for row in self.cli("findings", project)
            if row["claim_revision_id"] not in previous_ids
        ]
        self.assertEqual(len(extra), 1)
        finding = extra[0]
        self.assertEqual(finding["predicate"], "financing_receipt")
        self.assertEqual(finding["money_original"], "₹44 crore")
        self.assertEqual(
            self.cli("evidence", project, finding["claim_revision_id"])["quotation"],
            "On 2026-03-02, Orbit Studio confirmed it received ₹44 crore for Lantern Film.",
        )
        self.assertEqual(self.cli(*command), completed)
