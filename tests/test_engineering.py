import json
import unittest
from uuid import UUID

import test_board as board_tests

from asterism.evidence.capture import DEMO_MANIFEST
from asterism.store import connect
from asterism.workers.queue import claim_task


class EngineeringTest(unittest.TestCase):
    setUpClass = classmethod(board_tests.BoardTest.setUpClass.__func__)
    setUp = board_tests.BoardTest.setUp
    cli = board_tests.BoardTest.cli
    server_command = board_tests.BoardTest.server_command
    board = board_tests.BoardTest.board
    request = board_tests.BoardTest.request

    def run_board(self, base_url):
        self.request(base_url, "/api/approve", send=b"{}")
        return self.request(base_url, "/api/run", send=b"{}")

    def test_trace_follows_board_scope_revisions_and_current_access(self):
        with self.board() as base_url:
            workspace = self.run_board(base_url)
            finding = next(
                row
                for row in workspace["findings"]
                if row["predicate"] == "financing_target"
            )
            claim_id = finding["claim_revision_id"]
            path = f"/api/engineering/trace/{claim_id}"
            revision = workspace["run"]["id"]
            engineering = self.request(base_url, "/api/engineering")
            self.assertEqual(
                engineering["findings"],
                [
                    {key: row[key] for key in ("claim_revision_id", "statement")}
                    for row in workspace["findings"]
                ],
            )
            trace = self.request(base_url, path)
            evidence = self.request(base_url, f"/api/evidence/{claim_id}")
            for key in (
                "claim_revision_id",
                "decision_id",
                "evidence_id",
                "snapshot_id",
                "locator",
                "sha256",
                "start_offset",
                "end_offset",
                "quotation",
            ):
                self.assertEqual(trace[key], evidence[key])
            self.assertEqual(trace["quotation"], board_tests.TARGET_QUOTE)
            self.assertEqual(trace["subject"]["id"], finding["subject"]["id"])
            self.assertEqual(trace["work"]["id"], finding["work"]["id"])
            historical = f"{path}?revision={revision}"
            self.assertEqual(
                self.request(base_url, historical)["quotation"], trace["quotation"]
            )

            denied = next(
                row
                for row in self.cli("review", self.project_id)
                if row["status"] != "accepted"
            )
            self.request(
                base_url,
                f"/api/engineering/trace/{denied['claim_revision_id']}",
                expected=404,
            )
            self.request(
                base_url,
                path,
                headers={"Origin": "https://unrelated.example"},
                expected=403,
            )
            self.request(base_url, "/api/engineering", send=b"{}", expected=404)
            self.request(base_url, f"{path}?revision=invalid", expected=400)

            self.cli(
                "correct-source",
                self.project_id,
                trace["snapshot_id"],
                "--reason",
                "Withdraw fixture",
            )
            self.request(base_url, path, expected=404)
            self.assertEqual(self.request(base_url, "/api/engineering")["findings"], [])
            self.assertEqual(
                self.request(base_url, historical)["quotation"],
                board_tests.TARGET_QUOTE,
            )
            self.cli("revoke-source", self.project_id, trace["snapshot_id"])
            self.assertEqual(
                self.request(base_url, f"/api/engineering?revision={revision}")[
                    "findings"
                ],
                [],
            )
            refused = self.request(base_url, historical, expected=404)
            self.assertNotIn(board_tests.TARGET_QUOTE, json.dumps(refused))

        self.project_id = self.cli("create-project", "Separate Engineering workspace")[
            "project_id"
        ]
        with self.board() as base_url:
            self.run_board(base_url)
            self.request(base_url, path, expected=404)
            self.request(
                base_url, f"/api/engineering?revision={revision}", expected=404
            )

    def test_queue_timeline_reports_real_leases_retry_and_budget(self):
        with self.board() as base_url:
            workspace = self.run_board(base_url)
            self.assertIsNone(self.request(base_url, "/api/engineering")["batch"])
            batch = self.cli(
                "queue-local",
                self.project_id,
                DEMO_MANIFEST,
                "--workers",
                "2",
                "--budget",
                "13",
            )
            batch_id = batch["id"]
            identifiers = UUID(self.project_id), UUID(batch_id)
            with connect(self.dsn) as conn:
                leases = [
                    claim_task(conn, *identifiers, lease_seconds=120) for _ in range(2)
                ]
            queue = self.request(base_url, "/api/engineering")["batch"]
            self.assertEqual(queue["id"], batch_id)
            self.assertNotEqual(queue["run_id"], workspace["run"]["id"])
            self.assertEqual(queue["active_tasks"], 2)
            self.assertEqual(queue["reserved_units"], 2)
            self.assertEqual(queue["remaining_units"], 11)
            self.assertEqual(
                {attempt["id"] for attempt in queue["assignments"]},
                {str(lease.attempt_id) for lease in leases},
            )
            historical = self.request(
                base_url, f"/api/engineering?revision={workspace['run']['id']}"
            )
            self.assertIsNone(historical["batch"])

            with connect(self.dsn) as conn:
                conn.execute(
                    """update worker_attempt set expires_at = leased_at + interval '1 microsecond'
                    where project_id = %s and batch_id = %s""",
                    identifiers,
                )
            result = self.cli("work-local", self.project_id, batch_id, "--recover")
            self.assertEqual(result["execution_stop"], "completed")
            queue = self.request(base_url, "/api/engineering")["batch"]
            self.assertEqual(queue["assignments"], [])
            self.assertEqual(queue["completed_tasks"], 11)
            self.assertEqual(queue["retry_count"], 2)
            self.assertEqual(
                (
                    queue["reserved_units"],
                    queue["spent_units"],
                    queue["remaining_units"],
                ),
                (0, 13, 0),
            )
            for lease in leases:
                attempts = [
                    attempt
                    for attempt in queue["attempts"]
                    if attempt["task_id"] == str(lease.task_id)
                ]
                self.assertEqual(
                    {attempt["attempt_no"]: attempt["status"] for attempt in attempts},
                    {1: "expired", 2: "succeeded"},
                )
            for private in (
                "input",
                "task_input",
                "quotation",
                "snapshot_id",
                "claim_revision_id",
            ):
                self.assertNotIn(f'"{private}"', json.dumps(queue))
