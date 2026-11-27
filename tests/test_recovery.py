import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID

import psycopg

import test_board as board_tests
import test_foundation as foundation

from asterism.evidence.capture import DEMO_MANIFEST
from asterism.expansion.service import run_follow_up
from asterism.store import ArtifactStore, DomainError, connect
from asterism.workers.queue import LeaseLost, claim_task, finish_attempt, verify_lease


OWNER = board_tests.OWNER
TASK_COUNT = 11
FAULT_EXIT = 87


CRASH_RUNNER = """
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

if __name__ == '__main__':
    from devtools.fixture_cli import main
    from asterism.workers import local

    boundary = sys.argv.pop(1)
    operation_name = 'finish_attempt' if boundary == 'before-commit' else '_settle'
    operation = getattr(local, operation_name)

    def crash(*arguments, **options):
        operation(*arguments, **options)
        os._exit(87)

    setattr(local, operation_name, crash)
    sys.exit(main())
"""


class RecoveryTest(unittest.TestCase):
    board = board_tests.BoardTest.board
    server_command = board_tests.BoardTest.server_command
    request = board_tests.BoardTest.request

    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("ASTERISM_TEST_DSN")
        cls.restore_dsn = os.environ.get("ASTERISM_TEST_RESTORE_DSN")
        if not cls.dsn:
            raise unittest.SkipTest("Set ASTERISM_TEST_DSN to a disposable database")
        with psycopg.connect(cls.dsn) as connection:
            if connection.info.server_version // 10_000 != 16:
                raise RuntimeError("Supply a PostgreSQL 16 test database")
            cls.primary_target = (
                connection.info.host,
                connection.info.port,
                connection.info.dbname,
            )
        with tempfile.TemporaryDirectory() as directory:
            result = foundation.FoundationTest.run_cli(
                cls.dsn, Path(directory), OWNER, "migrate"
            )
        if result.returncode:
            raise RuntimeError(f"Could not migrate test database\n{result.stderr}")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="asterism-recovery-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = self.directory / "artifacts"
        self.restore_artifacts = self.directory / "restored-artifacts"
        self.project_id = self.cli("create-project", "Offline recovery test")[
            "project_id"
        ]
        self.http = build_opener(ProxyHandler({}))

    def run_cli(self, *arguments, owner=OWNER, restore=False):
        dsn = self.restore_dsn if restore else self.dsn
        artifacts = self.restore_artifacts if restore else self.artifacts
        return foundation.FoundationTest.run_cli(dsn, artifacts, owner, *arguments)

    def cli(self, *arguments, owner=OWNER, restore=False):
        result = self.run_cli(*arguments, owner=owner, restore=restore)
        self.assertEqual(
            result.returncode, 0, f"{arguments[0]} failed\n{result.stderr}"
        )
        return json.loads(result.stdout)

    def queue(self, budget=TASK_COUNT):
        self.cli("approve-scope", self.project_id)
        return self.cli(
            "queue-local", self.project_id, DEMO_MANIFEST, "--budget", budget
        )["id"]

    def status(self, batch, *, restore=False):
        return self.cli("worker-status", self.project_id, batch, restore=restore)

    def events(self, after=0, *, restore=False):
        return self.cli(
            "project-events", self.project_id, "--after", after, restore=restore
        )

    def work(self, batch, *options, restore=False):
        return self.cli("work-local", self.project_id, batch, *options, restore=restore)

    def crash_worker(self, batch, boundary):
        runner = self.directory / "crash_worker.py"
        runner.write_text(CRASH_RUNNER, encoding="utf-8")
        command = [
            sys.executable,
            str(runner),
            boundary,
            "--dsn",
            self.dsn,
            "--artifacts",
            str(self.artifacts),
            "--owner",
            OWNER,
            "work-local",
            self.project_id,
            batch,
            "--lease-seconds",
            "120",
        ]
        # The application starts child processes. Clean up their test process group on exit.
        with (
            tempfile.TemporaryFile() as stderr,
            subprocess.Popen(
                command,
                cwd=foundation.ROOT,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                start_new_session=True,
            ) as process,
        ):
            try:
                code = process.wait(timeout=20)
                stderr.seek(0)
                self.assertEqual(code, FAULT_EXIT, stderr.read().decode("utf-8"))
            finally:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def expire(self, attempt_id):
        with connect(self.dsn) as connection:
            changed = connection.execute(
                """
                UPDATE worker_attempt SET leased_at = clock_timestamp() - interval '2 minutes',
                       expires_at = clock_timestamp() - interval '1 minute'
                WHERE project_id = %s AND id = %s AND status = 'leased'
                """,
                (self.project_id, attempt_id),
            )
            self.assertEqual(changed.rowcount, 1)

    def audit(self):
        with connect(self.dsn) as connection:
            return connection.execute(
                """SELECT event_type, claim_revision_id FROM audit_event
                WHERE project_id = %s ORDER BY recorded_at, id""",
                (self.project_id,),
            ).fetchall()

    def test_process_crash_before_and_after_commit_recovers_without_duplicate_results(
        self,
    ):
        batch = self.queue(budget=TASK_COUNT + 1)
        before = self.audit()
        before_cursor = self.events()["cursor"]
        self.crash_worker(batch, "before-commit")
        status = self.status(batch)
        self.assertEqual(status["completed_tasks"], 0)
        self.assertEqual(status["reserved_units"], 1)
        self.assertEqual(status["spent_units"], 0)
        self.assertEqual(self.cli("findings", self.project_id), [])
        self.assertEqual(self.cli("review", self.project_id), [])
        self.assertEqual(self.audit(), before)
        self.assertEqual(
            [event["type"] for event in self.events(after=before_cursor)["events"]],
            ["task_leased"],
        )
        orphan = status["attempts"][0]
        self.expire(orphan["id"])

        self.crash_worker(batch, "after-commit")
        status = self.status(batch)
        self.assertEqual(status["completed_tasks"], 1)
        self.assertEqual(status["spent_units"], 2)
        self.assertEqual(status["reserved_units"], 0)
        self.assertEqual(len(status["attempts"]), 2)
        attempts = {row["attempt_no"]: row for row in status["attempts"]}
        self.assertEqual(
            {row["task_id"] for row in attempts.values()}, {orphan["task_id"]}
        )
        self.assertEqual(attempts[1]["status"], "expired")
        self.assertEqual(attempts[2]["status"], "succeeded")
        committed = self.cli("findings", self.project_id)
        self.assertEqual(len(committed), 1)
        claim = committed[0]["claim_revision_id"]
        exact_evidence = self.cli("evidence", self.project_id, claim)
        crash_events = [
            event["type"] for event in self.events(after=before_cursor)["events"]
        ]
        self.assertEqual(crash_events.count("task_succeeded"), 1)
        self.assertEqual(crash_events.count("task_expired"), 1)

        result = self.work(batch, "--recover")
        self.assertEqual(result["execution_stop"], "completed")
        self.assertEqual(result["spent_units"], TASK_COUNT + 1)
        self.assertEqual(result["completed_tasks"], TASK_COUNT)
        findings = self.cli("findings", self.project_id)
        review = self.cli("review", self.project_id)
        self.assertEqual(len(findings), 2)
        self.assertEqual(len({row["claim_revision_id"] for row in review}), TASK_COUNT)
        self.assertIn(committed[0], findings)
        self.assertEqual(self.cli("evidence", self.project_id, claim), exact_evidence)
        audit = self.audit()
        self.assertEqual(
            sum(row["event_type"] == "finding_published" for row in audit), 2
        )
        self.assertEqual(
            sum(row["event_type"] == "review_recorded" for row in audit), TASK_COUNT
        )
        saved_events = self.events()
        saved_status = self.status(batch)

        self.assertEqual(self.work(batch, "--recover")["execution_stop"], "completed")
        self.assertEqual(self.audit(), audit)
        self.assertEqual(self.events(), saved_events)
        self.assertEqual(self.status(batch), saved_status)

    def cancel_with_settled_and_active_work(self):
        batch = self.queue()
        self.crash_worker(batch, "after-commit")
        findings = self.cli("findings", self.project_id)
        self.assertEqual(len(findings), 1)
        with connect(self.dsn) as connection:
            lease = claim_task(
                connection, UUID(self.project_id), UUID(batch), lease_seconds=120
            )
        self.assertIsNotNone(lease)
        self.assertEqual(self.status(batch)["reserved_units"], 1)
        cancelled = self.cli(
            "cancel-local", self.project_id, batch, "--reason", "Stop this local batch"
        )
        return batch, lease, findings, cancelled

    def test_explicit_recovery_waits_for_an_orphaned_lease_to_expire(self):
        batch = self.queue(budget=TASK_COUNT + 1)
        self.crash_worker(batch, "before-commit")
        attempt = self.status(batch)["attempts"][0]
        with connect(self.dsn) as connection:
            connection.execute(
                """UPDATE worker_attempt SET expires_at = clock_timestamp() + interval '3 seconds'
                WHERE project_id = %s AND id = %s""",
                (self.project_id, attempt["id"]),
            )
        self.assertEqual(self.work(batch)["execution_stop"], "leases_active")
        recovered = self.work(batch, "--recover")
        self.assertEqual(recovered["execution_stop"], "completed")
        first_attempt, retry = recovered["attempts"][:2]
        self.assertEqual(first_attempt["id"], attempt["id"])
        self.assertEqual(first_attempt["status"], "expired")
        self.assertEqual(retry["status"], "succeeded")
        self.assertEqual(retry["task_id"], first_attempt["task_id"])
        self.assertGreaterEqual(retry["leased_at"], first_attempt["expires_at"])
        self.assertEqual(recovered["spent_units"], TASK_COUNT + 1)
        self.assertEqual(len(self.cli("findings", self.project_id)), 2)

    def test_cancellation_fences_active_lease_and_keeps_settled_finding(self):
        batch, lease, findings, cancelled = self.cancel_with_settled_and_active_work()
        self.assertEqual(cancelled["cancellation"]["reason"], "Stop this local batch")
        self.assertEqual(cancelled["completed_tasks"], 1)
        self.assertEqual(cancelled["cancelled_tasks"], TASK_COUNT - 1)
        self.assertEqual(cancelled["reserved_units"], 0)
        self.assertEqual(cancelled["spent_units"], 2)
        self.assertEqual(
            {row["status"] for row in cancelled["attempts"]}, {"succeeded", "cancelled"}
        )
        identifiers = (UUID(self.project_id), UUID(batch))
        with self.assertRaises(LeaseLost), connect(self.dsn) as connection:
            verify_lease(connection, *identifiers, lease)
        with self.assertRaises(LeaseLost), connect(self.dsn) as connection:
            finish_attempt(connection, *identifiers, lease, None)
        with connect(self.dsn) as connection:
            self.assertIsNone(claim_task(connection, *identifiers, lease_seconds=120))

        self.assertEqual(self.work(batch, "--recover")["execution_stop"], "cancelled")
        self.assertEqual(self.status(batch), cancelled)
        self.assertEqual(self.cli("findings", self.project_id), findings)
        events = self.events()
        self.cli(
            "cancel-local", self.project_id, batch, "--reason", "Stop this local batch"
        )
        self.assertEqual(self.status(batch), cancelled)
        self.assertEqual(self.events(), events)

    def test_cancelling_a_follow_up_stops_its_expansion(self):
        self.cli("approve-scope", self.project_id)
        root = self.cli("process-local", self.project_id, DEMO_MANIFEST)
        anchor_id = root["candidates"]["target"]["claim_revision_id"]
        plan = self.cli(
            "start-expansion", self.project_id, anchor_id, "--depth", 3, "--budget", 5
        )
        follow_up_id = plan["follow_ups"][0]["id"]
        self.cli("approve-follow-up", self.project_id, follow_up_id)
        with (
            patch(
                "asterism.expansion.service.work_local",
                side_effect=DomainError("Interrupted before dispatch"),
            ),
            self.assertRaisesRegex(DomainError, "Interrupted before dispatch"),
        ):
            run_follow_up(
                self.dsn,
                ArtifactStore(self.artifacts),
                OWNER,
                UUID(self.project_id),
                UUID(follow_up_id),
            )

        before = self.cli("expansion-status", self.project_id, plan["id"])
        batch = before["follow_ups"][0]["batch_id"]
        self.cli(
            "cancel-local",
            self.project_id,
            batch,
            "--reason",
            "Cancel the approved follow-up",
        )
        stopped = self.cli("run-follow-up", self.project_id, follow_up_id)
        self.assertEqual(stopped["stop"]["reason"], "cancelled")
        self.assertEqual(stopped["stop"]["follow_up_id"], follow_up_id)
        self.assertEqual(stopped["spent_units"], 0)
        self.assertEqual(stopped["follow_ups"], before["follow_ups"])
        self.assertEqual(len(self.cli("findings", self.project_id)), 2)

    def sse(self, base_url, after=0, *, last_event_id=None):
        headers = {} if last_event_id is None else {"Last-Event-ID": str(last_event_id)}
        request = Request(f"{base_url}/api/events?after={after}", headers=headers)
        with self.http.open(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "text/event-stream")
            source = response.read().decode("utf-8")
        frames = []
        for block in source.split("\n\n"):
            frame = {}
            for line in block.splitlines():
                name, _, value = line.partition(":")
                if name:
                    frame[name] = value.lstrip()
            if "event" in frame:
                frames.append(
                    (int(frame["id"]), frame["event"], json.loads(frame["data"]))
                )
        return frames

    def test_board_event_stream_replays_missed_events_after_restart_and_resets_future_cursor(
        self,
    ):
        with self.board() as base_url:
            self.request(base_url, "/api/approve", send=b"{}")
            draft = self.sse(base_url)
            self.assertTrue(draft)
            cursor = draft[-1][0]
            self.request(base_url, "/api/run", send=b"{}")
        missed = self.events(after=cursor)
        self.assertFalse(missed["reset"])
        self.assertGreater(missed["cursor"], cursor)
        self.assertTrue(missed["events"])

        with self.board() as restarted:
            replay = self.sse(restarted, last_event_id=cursor)
            self.assertEqual(
                replay,
                [
                    (event["sequence"], "project_event", event)
                    for event in missed["events"]
                ],
            )
            self.assertEqual(
                [frame[0] for frame in replay], sorted({frame[0] for frame in replay})
            )
            self.assertEqual(self.sse(restarted, last_event_id=missed["cursor"]), [])
            self.assertEqual(
                self.sse(restarted, after=missed["cursor"] + 100),
                [(missed["cursor"], "snapshot_required", {"cursor": missed["cursor"]})],
            )
            self.request(
                restarted,
                "/api/events?after=0",
                headers={"Origin": "https://separate.invalid"},
                expected=403,
            )
            view = self.request(restarted, "/api/workspace")
            self.assertEqual(len(view["findings"]), 2)
            self.assertTrue(
                all(
                    "quotation" not in frame[2] and "statement" not in frame[2]
                    for frame in replay
                )
            )

    def test_private_restore_preserves_events_cancellation_and_artifact_bytes(self):
        if not self.restore_dsn:
            self.skipTest(
                "Set ASTERISM_TEST_RESTORE_DSN to a separate disposable database"
            )
        with psycopg.connect(self.restore_dsn) as connection:
            target = (
                connection.info.host,
                connection.info.port,
                connection.info.dbname,
            )
            if (
                connection.info.server_version // 10_000 != 16
                or target == self.primary_target
            ):
                raise RuntimeError("Supply a separate PostgreSQL 16 restore database")
        self.cli("migrate", restore=True)
        batch, _, findings, cancelled = self.cancel_with_settled_and_active_work()
        claim = findings[0]["claim_revision_id"]
        evidence = self.cli("evidence", self.project_id, claim)
        artifact_bytes = (self.artifacts / evidence["sha256"]).read_bytes()
        original = self.directory / "recovery.json"
        restored = self.directory / "restored.json"
        event_history = self.events()

        self.cli("export", self.project_id, original)
        self.assertEqual(json.loads(original.read_bytes())["manifest"]["version"], 5)
        self.assertEqual(
            self.cli("import", original, restore=True)["project_id"], self.project_id
        )
        self.assertEqual(self.events(restore=True), event_history)
        self.assertEqual(self.status(batch, restore=True), cancelled)
        self.assertEqual(self.cli("findings", self.project_id, restore=True), findings)
        self.assertEqual(
            self.cli("evidence", self.project_id, claim, restore=True), evidence
        )
        self.assertEqual(
            (self.restore_artifacts / evidence["sha256"]).read_bytes(), artifact_bytes
        )
        self.assertEqual(
            self.work(batch, "--recover", restore=True)["execution_stop"], "cancelled"
        )
        self.assertEqual(self.events(restore=True), event_history)
        self.cli("export", self.project_id, restored, restore=True)
        self.assertEqual(restored.read_bytes(), original.read_bytes())
        self.cli("approve-scope", self.project_id, restore=True)
        continuation = self.events(after=event_history["cursor"], restore=True)
        self.assertFalse(continuation["reset"])
        self.assertEqual(continuation["cursor"], event_history["cursor"] + 1)
        self.assertEqual(
            [event["type"] for event in continuation["events"]], ["workspace_changed"]
        )
