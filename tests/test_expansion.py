import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import psycopg

import test_foundation as foundation

from asterism.evidence.capture import DEMO_MANIFEST
from asterism.expansion.service import run_follow_up
from asterism.store import ArtifactStore, DomainError


OWNER = "expansion-test-owner"


class ExpansionTest(unittest.TestCase):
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
        temporary = tempfile.TemporaryDirectory(prefix="asterism-expansion-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = self.directory / "artifacts"
        self.restore_artifacts = self.directory / "restore-artifacts"
        self.project_id = self.cli("create-project", "Offline research expansion test")[
            "project_id"
        ]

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

    def rejected_cli(self, *arguments, owner=OWNER, restore=False):
        result = self.run_cli(*arguments, owner=owner, restore=restore)
        self.assertGreater(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def load_root(self, project=None):
        project = project or self.project_id
        scope_id = self.cli("approve-scope", project)["scope_id"]
        outcome = self.cli("process-local", project, DEMO_MANIFEST)
        candidates = outcome["candidates"]
        self.assertEqual(candidates["target"]["status"], "accepted")
        self.assertEqual(candidates["undisclosed"]["status"], "held")
        self.assertEqual(len(self.cli("findings", project)), 2)
        return scope_id, candidates

    def start(self, anchor, depth=3, budget=9):
        return self.cli(
            "start-expansion",
            self.project_id,
            anchor,
            "--depth",
            depth,
            "--budget",
            budget,
            "--workers",
            1,
        )

    def status(self, plan, *, restore=False):
        return self.cli(
            "expansion-status", self.project_id, plan["id"], restore=restore
        )

    def approve_current(self, plan):
        follow_up = plan["follow_ups"][-1]
        self.assertIsNone(follow_up["approved_at"])
        self.assertIsNone(follow_up["batch_id"])
        self.assertIsNone(follow_up["completed_at"])
        before = self.cli("findings", self.project_id)
        self.rejected_cli("run-follow-up", self.project_id, follow_up["id"])
        self.assertEqual(self.status(plan), plan)
        self.assertEqual(self.cli("findings", self.project_id), before)
        approved = self.cli("approve-follow-up", self.project_id, follow_up["id"])
        self.assertEqual(approved["follow_ups"][-1]["id"], follow_up["id"])
        self.assertIsNotNone(approved["follow_ups"][-1]["approved_at"])
        self.assertIsNone(approved["follow_ups"][-1]["completed_at"])
        self.assertEqual(approved["spent_units"], plan["spent_units"])
        self.assertEqual(approved["reserved_units"], plan["reserved_units"])
        self.assertEqual(
            self.cli("approve-follow-up", self.project_id, follow_up["id"]), approved
        )
        return self.cli("run-follow-up", self.project_id, follow_up["id"])

    def assert_no_extra_work(self, plan):
        follow_up = plan["follow_ups"][-1]
        self.assertEqual(self.status(plan), plan)
        self.assertEqual(
            self.cli("run-follow-up", self.project_id, follow_up["id"]), plan
        )
        self.assertEqual(plan["reserved_units"], 0)
        self.assertEqual(
            plan["remaining_units"], plan["budget_units"] - plan["spent_units"]
        )

    def test_each_depth_requires_its_own_approval_and_plan_stops_on_diminishing_returns(
        self,
    ):
        scope, candidates = self.load_root()
        anchor = candidates["target"]["claim_revision_id"]
        original_findings = self.cli("findings", self.project_id)
        original_evidence = self.cli("evidence", self.project_id, anchor)
        plan = self.start(anchor)
        self.assertEqual(plan["anchor_claim_id"], anchor)
        self.assertEqual(plan["scope_id"], scope)
        root_finding = next(
            row for row in original_findings if row["claim_revision_id"] == anchor
        )
        subject_id, work_id = plan["subject_id"], plan["work_id"]
        self.assertEqual(subject_id, root_finding["canonical_subject_id"])
        self.assertEqual(work_id, root_finding["canonical_work_id"])
        self.assertEqual(plan["max_depth"], 3)
        self.assertEqual(plan["spent_units"], 0)
        self.assertEqual(plan["remaining_units"], 9)
        self.assertEqual(len(plan["follow_ups"]), 1)
        self.assertIsNone(plan["stop"])
        self.assertEqual(self.start(anchor), plan)
        self.rejected_cli(
            "start-expansion", self.project_id, anchor, "--depth", 3, "--budget", 10
        )
        self.assertEqual(self.status(plan), plan)

        for expected_depth, branch in enumerate(
            ("receipts", "target", "corroboration"), 1
        ):
            previous = plan["follow_ups"][-1]
            with self.subTest(depth=expected_depth):
                self.assertEqual(len(plan["follow_ups"]), expected_depth)
                self.assertEqual(previous["branch_key"], branch)
                self.assertEqual(previous["depth"], expected_depth)
                if expected_depth == 1:
                    self.assertIsNone(previous["parent_id"])
                else:
                    self.assertEqual(
                        previous["parent_id"], plan["follow_ups"][-2]["id"]
                    )
                plan = self.approve_current(plan)
                completed = plan["follow_ups"][expected_depth - 1]
                self.assertEqual(completed["id"], previous["id"])
                self.assertIsNotNone(completed["approved_at"])
                self.assertIsNotNone(completed["batch_id"])
                self.assertEqual(
                    self.cli("worker-status", self.project_id, completed["batch_id"])[
                        "task_count"
                    ],
                    1,
                )
                self.assertIsNotNone(completed["completed_at"])
                self.assertEqual(completed["new_findings"], int(expected_depth < 3))
                self.assertEqual(plan["scope_id"], scope)
                self.assertEqual(plan["anchor_claim_id"], anchor)
                self.assertEqual(plan["subject_id"], subject_id)
                self.assertEqual(plan["work_id"], work_id)
                self.assertEqual(plan["spent_units"], expected_depth)
                self.assertEqual(plan["reserved_units"], 0)
                self.assertEqual(plan["remaining_units"], 9 - expected_depth)
                if expected_depth < 3:
                    self.assertIsNone(plan["stop"])

        self.assertEqual(plan["stop"]["reason"], "diminishing_returns")
        self.assertEqual(len({row["question_id"] for row in plan["follow_ups"]}), 3)
        self.assert_no_extra_work(plan)
        findings = self.cli("findings", self.project_id)
        self.assertTrue(
            {row["claim_revision_id"] for row in original_findings}
            <= {row["claim_revision_id"] for row in findings}
        )
        self.assertEqual(
            self.cli("evidence", self.project_id, anchor), original_evidence
        )
        self.assertTrue(
            {
                ("financing_receipt", "₹44 crore"),
                ("financing_target", "up to ₹18 crore"),
            }
            <= {(row["predicate"], row["money_original"]) for row in findings}
        )
        self.assertNotIn("up to ₹15 crore", {row["money_original"] for row in findings})
        self.assertTrue(
            all(
                "Orbit Studio" in row["statement"]
                and "Lantern Film" in row["statement"]
                for row in findings
            )
        )

    def test_depth_cap_stops_before_proposing_another_question(self):
        _, candidates = self.load_root()
        plan = self.start(candidates["receipt"]["claim_revision_id"], depth=1, budget=5)
        plan = self.approve_current(plan)
        self.assertEqual(len(plan["follow_ups"]), 1)
        self.assertEqual(plan["spent_units"], 1)
        self.assertEqual(plan["remaining_units"], 4)
        self.assertEqual(plan["stop"]["reason"], "depth_limit")
        self.assert_no_extra_work(plan)

    def test_cumulative_budget_stops_an_unfunded_next_branch(self):
        _, candidates = self.load_root()
        plan = self.start(candidates["target"]["claim_revision_id"], depth=3, budget=1)
        plan = self.approve_current(plan)
        self.assertEqual(len(plan["follow_ups"]), 1)
        self.assertEqual(plan["spent_units"], 1)
        self.assertEqual(plan["remaining_units"], 0)
        self.assertEqual(plan["stop"]["reason"], "budget_limit")
        self.assert_no_extra_work(plan)

    def test_new_scope_stops_pending_expansion_and_preserves_earlier_findings(self):
        old_scope, candidates = self.load_root()
        root = candidates["target"]["claim_revision_id"]
        plan = self.start(root)
        initial = self.approve_current(plan)
        question = initial["follow_ups"][-1]
        self.assertIsNone(question["approved_at"])
        self.assertIsNone(question["batch_id"])
        original = self.cli("findings", self.project_id)
        cutoff = max(row["published_at"] for row in original)
        self.assertNotEqual(
            self.cli("approve-scope", self.project_id)["scope_id"], old_scope
        )
        stopped = self.cli("approve-follow-up", self.project_id, question["id"])
        self.assertEqual(stopped["scope_id"], old_scope)
        self.assertEqual(stopped["stop"]["reason"], "scope_changed")
        self.assertEqual(stopped["spent_units"], initial["spent_units"])
        self.assertEqual(stopped["follow_ups"], initial["follow_ups"])
        self.assertEqual(
            self.cli("run-follow-up", self.project_id, question["id"]), stopped
        )
        self.assertEqual(self.status(stopped), stopped)
        self.assertEqual(self.cli("findings", self.project_id), [])
        self.assertEqual(
            self.cli("findings", self.project_id, "--known-at", cutoff), original
        )

    def test_anchors_must_be_eligible_and_match_the_supported_project_and_entities(
        self,
    ):
        _, candidates = self.load_root()
        other = self.cli("create-project", "Separate investigation")["project_id"]
        self.cli("approve-scope", other)
        other_fixture = self.cli("load-fixture", other)
        legacy = self.cli("load-fixture", self.project_id)
        prior = self.cli("findings", self.project_id)
        invalid = (
            ("held claim", candidates["undisclosed"]["claim_revision_id"]),
            ("rejected claim", candidates["wrong-amount"]["claim_revision_id"]),
            ("wrong entity family", legacy["accepted_candidate_id"]),
            ("foreign project", other_fixture["accepted_candidate_id"]),
        )
        for label, anchor in invalid:
            with self.subTest(anchor=label):
                self.rejected_cli(
                    "start-expansion",
                    self.project_id,
                    anchor,
                    "--depth",
                    3,
                    "--budget",
                    9,
                )
        self.assertEqual(self.cli("findings", self.project_id), prior)

        anchor = candidates["target"]["claim_revision_id"]
        self.rejected_cli(
            "start-expansion", self.project_id, anchor, "--depth", 4, "--budget", 9
        )
        self.rejected_cli(
            "start-expansion",
            self.project_id,
            anchor,
            "--depth",
            3,
            "--budget",
            9,
            owner="different-owner",
        )
        plan = self.start(anchor)
        self.rejected_cli("expansion-status", other, plan["id"])
        self.rejected_cli(
            "expansion-status", self.project_id, plan["id"], owner="different-owner"
        )
        self.rejected_cli("approve-follow-up", other, plan["follow_ups"][0]["id"])
        self.rejected_cli("approve-follow-up", self.project_id, uuid4())
        self.assertEqual(self.status(plan), plan)

    def test_anchor_revocation_stops_an_approved_branch_before_dispatch(self):
        _, candidates = self.load_root()
        anchor = candidates["target"]["claim_revision_id"]
        snapshot = self.cli("evidence", self.project_id, anchor)["snapshot_id"]
        plan = self.start(anchor)
        question = plan["follow_ups"][0]["id"]
        approved = self.cli("approve-follow-up", self.project_id, question)
        self.assertIsNotNone(approved["follow_ups"][0]["approved_at"])
        self.cli("revoke-source", self.project_id, snapshot)

        stopped = self.cli("run-follow-up", self.project_id, question)
        self.assertEqual(stopped["stop"]["reason"], "anchor_unavailable")
        self.assertEqual(stopped["spent_units"], 0)
        self.assertEqual(stopped["reserved_units"], 0)
        self.assertEqual(stopped["follow_ups"], approved["follow_ups"])
        self.assertEqual(self.status(stopped), stopped)
        self.assertEqual(self.cli("run-follow-up", self.project_id, question), stopped)
        self.assertEqual(self.cli("findings", self.project_id), [])

    def migrate_restore(self):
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

    def test_private_restore_rejects_pending_tasks_outside_the_approved_question(self):
        self.migrate_restore()
        _, candidates = self.load_root()
        plan = self.start(candidates["target"]["claim_revision_id"])
        step_id = plan["follow_ups"][0]["id"]
        self.cli("approve-follow-up", self.project_id, step_id)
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
                UUID(step_id),
            )

        pending = self.status(plan)
        batch_id = pending["follow_ups"][0]["batch_id"]
        self.assertIsNotNone(batch_id)
        self.assertEqual(pending["spent_units"], 0)
        self.assertIn(
            "Use run-follow-up",
            self.rejected_cli("work-local", self.project_id, batch_id),
        )
        self.assertEqual(self.status(plan), pending)

        bundle_path = self.directory / "pending.json"
        self.cli("export", self.project_id, bundle_path)
        bundle = json.loads(bundle_path.read_bytes())
        records = bundle["private_records"]
        task = records["worker_task"][0]["input"]
        task.update(
            {
                "work": "Lantern Sequel",
                "money_original": "₹12 crore",
                "quotation": "On 2026-03-02, Orbit Studio confirmed it received ₹12 crore for Lantern Sequel.",
            }
        )
        canonical = json.dumps(
            records, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        bundle["manifest"]["records_sha256"] = hashlib.sha256(canonical).hexdigest()
        tampered = self.directory / "out-of-scope.json"
        tampered.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
        self.assertIn(
            "approved question", self.rejected_cli("import", tampered, restore=True)
        )
        self.cli("import", bundle_path, restore=True)
        restored = self.cli("run-follow-up", self.project_id, step_id, restore=True)
        self.assertEqual(restored["spent_units"], 1)
        self.assertEqual(restored["follow_ups"][0]["new_findings"], 1)
        self.assertTrue(
            all(
                "Lantern Sequel" not in row["statement"]
                for row in self.cli("findings", self.project_id, restore=True)
            )
        )

    def test_private_backup_preserves_completed_follow_up_and_terminal_state(self):
        self.migrate_restore()

        _, candidates = self.load_root()
        plan = self.start(candidates["target"]["claim_revision_id"], depth=1)
        stopped = self.approve_current(plan)
        original = self.directory / "expansion.json"
        restored = self.directory / "restored-expansion.json"
        self.cli("export", self.project_id, original)
        self.assertEqual(json.loads(original.read_bytes())["manifest"]["version"], 5)
        self.assertEqual(
            self.cli("import", original, restore=True)["project_id"], self.project_id
        )
        self.assertEqual(self.status(stopped, restore=True), stopped)
        self.assertEqual(
            self.cli(
                "run-follow-up",
                self.project_id,
                stopped["follow_ups"][-1]["id"],
                restore=True,
            ),
            stopped,
        )
        self.assertEqual(
            self.cli("findings", self.project_id, restore=True),
            self.cli("findings", self.project_id),
        )
        self.cli("export", self.project_id, restored, restore=True)
        self.assertEqual(restored.read_bytes(), original.read_bytes())
