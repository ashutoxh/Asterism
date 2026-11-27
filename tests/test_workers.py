import hashlib
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import UUID

import psycopg

import test_foundation as foundation

from asterism.evidence.capture import DEMO_MANIFEST, capture
from asterism.evidence.pipeline import prepare_candidate, store_prepared_candidate
from asterism.store import ArtifactStore, connect
from asterism.workers.local import _settle
from asterism.workers.queue import (
    LeaseLost,
    batch_status,
    claim_task,
    finish_attempt,
    verify_lease,
)


OWNER = "workers-test-owner"
TASK_COUNT = 11


class WorkersTest(unittest.TestCase):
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
        temporary = tempfile.TemporaryDirectory(prefix="asterism-workers-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = self.directory / "artifacts"
        self.restored_artifacts = self.directory / "restored-artifacts"
        self.project_id = self.create_project()

    def cli(self, *arguments, restore=False):
        dsn = self.restore_dsn if restore else self.dsn
        artifacts = self.restored_artifacts if restore else self.artifacts
        result = foundation.FoundationTest.run_cli(dsn, artifacts, OWNER, *arguments)
        self.assertEqual(
            result.returncode, 0, f"{arguments[0]} failed\n{result.stderr}"
        )
        return json.loads(result.stdout)

    def create_project(self):
        project_id = self.cli("create-project", "Offline workers test")["project_id"]
        self.cli("approve-scope", project_id)
        return project_id

    def queue(self, project, workers=1, budget=TASK_COUNT):
        return self.cli(
            "queue-local",
            project,
            DEMO_MANIFEST,
            "--workers",
            workers,
            "--budget",
            budget,
        )

    def status(self, batch):
        return self.cli("worker-status", self.project_id, batch)

    def claim(self, batch):
        with connect(self.dsn) as connection:
            return claim_task(
                connection, UUID(self.project_id), UUID(batch), lease_seconds=120
            )

    def expire(self, lease):
        # Move the lease beyond its deadline without relying on a wall-clock wait.
        with connect(self.dsn) as connection:
            changed = connection.execute(
                """
                UPDATE worker_attempt SET leased_at = clock_timestamp() - interval '2 minutes',
                       expires_at = clock_timestamp() - interval '1 minute'
                WHERE project_id = %s AND id = %s
                """,
                (self.project_id, lease.attempt_id),
            )
            self.assertEqual(changed.rowcount, 1)

    def claim_concurrently(self, batch, count):
        barrier = Barrier(count)

        def reserve():
            with connect(self.dsn) as connection:
                barrier.wait(timeout=10)
                return claim_task(
                    connection, UUID(self.project_id), UUID(batch), lease_seconds=120
                )

        with ThreadPoolExecutor(max_workers=count) as executor:
            requests = [executor.submit(reserve) for _ in range(count)]
            leases = [request.result(timeout=20) for request in requests]
        return [lease for lease in leases if lease is not None]

    def test_concurrent_reservations_enforce_the_worker_limit(self):
        batch = self.queue(self.project_id, workers=3)["id"]
        leases = self.claim_concurrently(batch, 6)
        self.assertEqual(len(leases), 3)
        self.assertEqual(len({lease.task_id for lease in leases}), 3)
        status = self.status(batch)
        self.assertEqual(status["reserved_units"], 3)
        self.assertEqual(status["spent_units"], 0)
        self.assertEqual(status["active_tasks"], 3)
        self.assertEqual(status["pending_tasks"], TASK_COUNT - 3)
        self.assertIsNone(self.claim(batch))

    def test_final_attempt_budget_cannot_be_overdrawn_by_parallel_workers(self):
        batch = self.queue(self.project_id, workers=3, budget=2)["id"]
        leases = self.claim_concurrently(batch, 5)
        self.assertEqual(len(leases), 2)
        status = self.status(batch)
        self.assertEqual(status["active_tasks"], 2)
        self.assertEqual(status["reserved_units"], 2)
        self.assertEqual(status["spent_units"], 0)
        with connect(self.dsn) as connection:
            finish_attempt(
                connection, UUID(self.project_id), UUID(batch), leases[0], None
            )
        self.assertIsNone(self.claim(batch))
        status = self.status(batch)
        self.assertEqual(status["reserved_units"], 1)
        self.assertEqual(status["spent_units"], 1)
        self.assertEqual(
            status["reserved_units"] + status["spent_units"], status["budget_units"]
        )
        self.assertEqual(len(status["attempts"]), 2)
        self.expire(leases[1])
        stopped = self.cli("work-local", self.project_id, batch)
        self.assertEqual(stopped["execution_stop"], "budget_exhausted")
        self.assertEqual(stopped["spent_units"], 2)
        self.assertEqual(stopped["reserved_units"], 0)
        self.assertEqual(stopped["pending_tasks"], TASK_COUNT)
        self.assertEqual(len(stopped["attempts"]), 2)

    def test_expired_lease_reserves_a_retry_and_rejects_the_stale_worker(self):
        batch = self.queue(self.project_id, budget=TASK_COUNT + 2)["id"]
        original = self.claim(batch)
        self.assertIsNotNone(original)
        self.assertEqual(original.attempt_no, 1)
        self.expire(original)
        retry = self.claim(batch)
        self.assertIsNotNone(retry)
        self.assertEqual(retry.task_id, original.task_id)
        self.assertEqual(retry.task_input, original.task_input)
        self.assertEqual(retry.attempt_no, 2)
        self.assertNotEqual(retry.attempt_id, original.attempt_id)

        identifiers = (UUID(self.project_id), UUID(batch))
        with self.assertRaises(LeaseLost), connect(self.dsn) as connection:
            verify_lease(connection, *identifiers, original)
        with self.assertRaises(LeaseLost), connect(self.dsn) as connection:
            finish_attempt(connection, *identifiers, original, None)
        with connect(self.dsn) as connection:
            verify_lease(connection, *identifiers, retry)
        status = self.status(batch)
        self.assertEqual(status["reserved_units"], 1)
        self.assertEqual(status["spent_units"], 1)
        self.assertEqual(
            {row["id"]: row["status"] for row in status["attempts"]},
            {str(original.attempt_id): "expired", str(retry.attempt_id): "leased"},
        )
        self.assertEqual(self.cli("findings", self.project_id), [])

        self.expire(retry)
        recovered = self.cli("work-local", self.project_id, batch)
        self.assertEqual(recovered["execution_stop"], "completed")
        self.assertEqual(recovered["spent_units"], TASK_COUNT + 2)
        self.assertEqual(recovered["reserved_units"], 0)
        self.assertEqual(recovered["completed_tasks"], TASK_COUNT)
        first_task_attempts = {
            row["attempt_no"]: row["status"]
            for row in recovered["attempts"]
            if row["task_id"] == str(original.task_id)
        }
        self.assertEqual(
            first_task_attempts, {1: "expired", 2: "expired", 3: "succeeded"}
        )
        findings = self.cli("findings", self.project_id)
        review = self.cli("review", self.project_id)
        self.assertEqual(len(findings), 2)
        self.assertEqual(len(review), TASK_COUNT)
        self.cli("work-local", self.project_id, batch)
        self.assertEqual(self.status(batch)["attempts"], recovered["attempts"])
        self.assertEqual(self.cli("findings", self.project_id), findings)
        self.assertEqual(self.cli("review", self.project_id), review)

    def test_superseded_scope_cannot_dispatch_or_settle_an_existing_lease(self):
        batch = self.queue(self.project_id)["id"]
        lease = self.claim(batch)
        self.assertIsNotNone(lease)
        self.cli("approve-scope", self.project_id)
        self.assertIsNone(self.claim(batch))
        with (
            self.assertRaisesRegex(LeaseLost, "scope"),
            connect(self.dsn) as connection,
        ):
            finish_attempt(connection, UUID(self.project_id), UUID(batch), lease, None)
        self.assertEqual(self.cli("findings", self.project_id), [])
        self.assertEqual(len(self.status(batch)["attempts"]), 1)

    def test_retries_stop_at_three_attempts_for_the_same_task(self):
        batch = self.queue(self.project_id, budget=TASK_COUNT + 3)["id"]
        first = self.claim(batch)
        task_id = first.task_id
        for attempt in range(1, 4):
            lease = first if attempt == 1 else self.claim(batch)
            self.assertEqual(lease.attempt_no, attempt)
            self.assertEqual(lease.task_id, task_id)
            with connect(self.dsn) as connection:
                finish_attempt(
                    connection, UUID(self.project_id), UUID(batch), lease, None
                )
        status = self.status(batch)
        self.assertEqual(status["spent_units"], 3)
        self.assertEqual(status["failed_tasks"], 1)
        self.assertEqual(status["pending_tasks"], TASK_COUNT - 1)
        self.assertNotEqual(self.claim(batch).task_id, task_id)

    def test_expiry_during_commit_rolls_back_the_finding_before_retry(self):
        batch_id = self.queue(self.project_id, budget=TASK_COUNT + 1)["id"]
        lease = self.claim(batch_id)
        with connect(self.dsn) as connection:
            batch = batch_status(connection, UUID(self.project_id), UUID(batch_id))
        source = capture(DEMO_MANIFEST)
        prepared = prepare_candidate(source, source.candidates[0])

        def expire_during_commit(connection, *args):
            stored = store_prepared_candidate(connection, *args)
            connection.execute(
                """update worker_attempt set leased_at = clock_timestamp() - interval '2 minutes',
                       expires_at = clock_timestamp() - interval '1 minute' where id = %s""",
                (lease.attempt_id,),
            )
            return stored

        with (
            connect(self.dsn) as connection,
            patch(
                "asterism.workers.local.store_prepared_candidate",
                new=expire_during_commit,
            ),
            self.assertRaises(LeaseLost),
        ):
            _settle(
                connection,
                ArtifactStore(self.artifacts),
                OWNER,
                UUID(self.project_id),
                batch,
                lease,
                prepared,
            )

        self.assertEqual(self.cli("findings", self.project_id), [])
        self.assertEqual(self.cli("review", self.project_id), [])
        with connect(self.dsn) as connection:
            connection.execute(
                """update worker_attempt set leased_at = clock_timestamp() - interval '2 minutes',
                       expires_at = clock_timestamp() - interval '1 minute' where id = %s""",
                (lease.attempt_id,),
            )
        self.cli("work-local", self.project_id, batch_id)
        self.assertEqual(len(self.cli("findings", self.project_id)), 2)
        self.assertEqual(len(self.cli("review", self.project_id)), TASK_COUNT)
        self.assertEqual(self.status(batch_id)["spent_units"], TASK_COUNT + 1)

    def test_one_and_three_workers_persist_equal_results_and_replay_without_new_attempts(
        self,
    ):
        serial_project = self.project_id
        parallel_project = self.create_project()
        results = []
        for workers, project in ((1, serial_project), (3, parallel_project)):
            with self.subTest(workers=workers):
                queued = self.queue(project, workers=workers)
                batch = queued["id"]
                self.assertEqual(queued["task_count"], TASK_COUNT)
                self.assertEqual(queued["pending_tasks"], TASK_COUNT)
                self.assertEqual(queued["max_workers"], workers)
                self.assertEqual(self.cli("findings", project), [])
                self.cli("work-local", project, batch)
                saved = self.cli("worker-status", project, batch)
                self.assertEqual(saved["completed_tasks"], TASK_COUNT)
                self.assertEqual(saved["pending_tasks"], 0)
                self.assertEqual(saved["failed_tasks"], 0)
                self.assertEqual(saved["active_tasks"], 0)
                self.assertEqual(saved["reserved_units"], 0)
                self.assertEqual(saved["spent_units"], TASK_COUNT)
                self.assertEqual(len(saved["attempts"]), TASK_COUNT)

                findings = self.cli("findings", project)
                history = self.cli("review", project)
                self.assertEqual(len(findings), 2)
                self.assertEqual(len(history), TASK_COUNT)
                self.assertEqual(
                    {row["status"] for row in history}, {"accepted", "rejected", "held"}
                )
                self.assertEqual(self.queue(project, workers=workers)["id"], batch)
                self.cli("work-local", project, batch)
                self.assertEqual(self.cli("worker-status", project, batch), saved)
                self.assertEqual(self.cli("findings", project), findings)
                self.assertEqual(self.cli("review", project), history)

                published = sorted(
                    (
                        row["statement"],
                        row["predicate"],
                        row["event_state"],
                        row["money_original"],
                        row["event_on"],
                        self.cli("evidence", project, row["claim_revision_id"])[
                            "quotation"
                        ],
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
                    for row in history
                )
                results.append((published, decisions))
        self.assertEqual(len(results), 2)
        self.assertEqual(*results)

    def test_private_backup_restores_worker_budget_and_allows_idempotent_resume(self):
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

        batch = self.queue(self.project_id, workers=3)["id"]
        self.cli("work-local", self.project_id, batch)
        saved = self.status(batch)
        original = self.directory / "worker-project.json"
        restored = self.directory / "restored-worker-project.json"
        self.cli("export", self.project_id, original)
        modified = json.loads(original.read_bytes())
        self.assertEqual(modified["manifest"]["version"], 5)
        records = modified["private_records"]
        first, second = records["worker_task"][:2]
        first["claim_revision_id"] = second["claim_revision_id"]
        recorded_bytes = json.dumps(
            records, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        modified["manifest"]["records_sha256"] = hashlib.sha256(
            recorded_bytes
        ).hexdigest()
        broken = self.directory / "wrong-worker-claim.json"
        broken.write_text(json.dumps(modified, ensure_ascii=False), encoding="utf-8")
        refusal = foundation.FoundationTest.run_cli(
            self.restore_dsn, self.restored_artifacts, OWNER, "import", broken
        )
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn("completion", refusal.stderr)
        self.assertEqual(
            self.cli("import", original, restore=True)["project_id"], self.project_id
        )
        self.assertEqual(
            self.cli("worker-status", self.project_id, batch, restore=True), saved
        )
        self.cli("work-local", self.project_id, batch, restore=True)
        self.assertEqual(
            self.cli("worker-status", self.project_id, batch, restore=True), saved
        )
        self.assertEqual(
            self.cli("findings", self.project_id, restore=True),
            self.cli("findings", self.project_id),
        )
        self.cli("export", self.project_id, restored, restore=True)
        self.assertEqual(restored.read_bytes(), original.read_bytes())
