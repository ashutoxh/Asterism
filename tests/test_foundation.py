import base64
import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg


ROOT = Path(__file__).resolve().parents[1]
OWNER = "foundation-test-owner"
EXCERPT = (
    "Studio A plans to seek up to ₹100 crore for Project B. "
    "No financing agreement has been signed."
)
EVENT_DATE = "2026-01-15"


def canonical_digest(value):
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class FoundationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("ASTERISM_TEST_DSN")
        cls.restore_dsn = os.environ.get("ASTERISM_TEST_RESTORE_DSN")
        if not cls.dsn and not cls.restore_dsn:
            raise unittest.SkipTest(
                "Set ASTERISM_TEST_DSN and ASTERISM_TEST_RESTORE_DSN"
            )
        if not cls.dsn or not cls.restore_dsn:
            raise RuntimeError("Set both PostgreSQL integration test DSNs")

        with (
            psycopg.connect(cls.dsn) as primary,
            psycopg.connect(cls.restore_dsn) as restore,
        ):
            primary_target = (primary.info.host, primary.info.port, primary.info.dbname)
            restore_target = (restore.info.host, restore.info.port, restore.info.dbname)
            if primary_target == restore_target:
                raise RuntimeError(
                    "Supply separate PostgreSQL test and restore databases"
                )
            for connection in (primary, restore):
                if connection.info.server_version // 10_000 != 16:
                    raise RuntimeError("Supply PostgreSQL 16 test databases")

        with tempfile.TemporaryDirectory() as directory:
            for dsn in (cls.dsn, cls.restore_dsn):
                result = cls.run_cli(dsn, Path(directory), OWNER, "migrate")
                if result.returncode:
                    raise RuntimeError(
                        f"Could not migrate test database\n{result.stderr}"
                    )

    @staticmethod
    def run_cli(dsn, artifact_path, owner, *arguments):
        command = [
            sys.executable,
            "-m",
            "devtools.fixture_cli",
            "--dsn",
            dsn,
            "--artifacts",
            str(artifact_path),
            "--owner",
            owner,
            *map(str, arguments),
        ]
        return subprocess.run(
            command,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="asterism-foundation-test-")
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.artifacts = self.directory / "artifacts"
        self.restore_artifacts = self.directory / "restore-artifacts"

    def cli(self, *arguments, restore=False, owner=OWNER):
        dsn = self.restore_dsn if restore else self.dsn
        artifact_path = self.restore_artifacts if restore else self.artifacts
        result = self.run_cli(dsn, artifact_path, owner, *arguments)
        self.assertEqual(
            result.returncode, 0, f"{arguments[0]} failed\n{result.stderr}"
        )
        return json.loads(result.stdout)

    def rejected_cli(self, *arguments, restore=False, owner=OWNER):
        dsn = self.restore_dsn if restore else self.dsn
        artifact_path = self.restore_artifacts if restore else self.artifacts
        result = self.run_cli(dsn, artifact_path, owner, *arguments)
        self.assertGreater(result.returncode, 0, arguments[0])
        self.assertNotIn(EXCERPT, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def project(self, title="Synthetic financing investigation", owner=OWNER):
        project_id = self.cli("create-project", title, owner=owner)["project_id"]
        scope_id = self.cli("approve-scope", project_id, owner=owner)["scope_id"]
        return project_id, scope_id

    def fixture(self, project_id, *flags, owner=OWNER):
        return self.cli("load-fixture", project_id, *flags, owner=owner)

    def assert_finding(self, project_id, claim_id, *flags, restore=False):
        findings = self.cli("findings", project_id, *flags, restore=restore)
        self.assertEqual([row["claim_revision_id"] for row in findings], [claim_id])
        finding = findings[0]
        self.assertEqual(
            finding["statement"],
            "Studio A announced it plans to seek up to ₹100 crore for Project B.",
        )
        self.assertEqual(finding["event_state"], "proposed")
        self.assertEqual(finding["amount_kind"], "upper_bound")
        self.assertEqual(finding["money_original"], "up to ₹100 crore")
        self.assertIsInstance(finding["amount"], str)
        self.assertEqual(Decimal(finding["amount"]), Decimal("1000000000"))
        return finding

    def test_supported_claim_and_rejected_claim_survive_process_restart(self):
        project_id, scope_id = self.project()
        fixture = self.fixture(project_id)
        accepted = fixture["accepted_candidate_id"]
        rejected = fixture["rejected_candidate_id"]
        self.assertEqual(scope_id, fixture["scope_id"])
        self.assert_finding(project_id, accepted)
        self.assertEqual(self.fixture(project_id), fixture)
        self.assert_finding(project_id, accepted)

        evidence = self.cli("evidence", project_id, accepted)
        self.assertEqual(evidence["quotation"], EXCERPT)
        self.assertEqual(evidence["snapshot_id"], fixture["snapshot_id"])
        artifact = (self.artifacts / evidence["sha256"]).read_bytes()
        self.assertEqual(hashlib.sha256(artifact).hexdigest(), evidence["sha256"])
        self.rejected_cli("evidence", project_id, rejected)

        rows = self.cli("review", project_id)
        self.assertEqual(len(rows), 2)
        states = {row["claim_revision_id"]: row["status"] for row in rows}
        self.assertEqual(states, {accepted: "accepted", rejected: "rejected"})
        self.assertTrue(all(row["basis"] and row["reason"] for row in rows))

    def test_hold_and_obsolete_scope_cannot_publish(self):
        held_project, _ = self.project()
        fixture = self.fixture(held_project, "--hold-review")
        self.assertEqual(self.cli("findings", held_project), [])
        review = self.cli("review", held_project)
        self.assertEqual(len(review), 2)
        self.assertEqual({row["status"] for row in review}, {"held"})
        self.rejected_cli("evidence", held_project, fixture["accepted_candidate_id"])

        active_project, scope_id = self.project()
        fixture = self.fixture(active_project)
        claim_id = fixture["accepted_candidate_id"]
        self.assert_finding(active_project, claim_id)
        self.assertNotEqual(
            self.cli("approve-scope", active_project)["scope_id"], scope_id
        )
        self.assertEqual(self.cli("findings", active_project), [])
        self.rejected_cli("evidence", active_project, claim_id)
        export_file = self.directory / "obsolete.json"
        self.cli("export", active_project, export_file)
        self.assertEqual(
            json.loads(export_file.read_text())["published_claim_revision_ids"], []
        )

    def test_event_and_investigation_dates_and_current_access(self):
        project_id, _ = self.project()
        with psycopg.connect(self.dsn) as connection:
            before_capture = (
                connection.execute("SELECT clock_timestamp()").fetchone()[0].isoformat()
            )
        fixture = self.fixture(project_id)
        claim_id = fixture["accepted_candidate_id"]
        finding = self.assert_finding(project_id, claim_id, "--event-on", EVENT_DATE)
        published_at = finding["published_at"]
        self.assertEqual(finding["event_on"], EVENT_DATE)
        self.assertEqual(
            self.cli("findings", project_id, "--event-on", "2026-01-14"), []
        )
        self.assertEqual(
            self.cli(
                "findings",
                project_id,
                "--known-at",
                before_capture,
                "--event-on",
                EVENT_DATE,
            ),
            [],
        )
        self.rejected_cli(
            "evidence", project_id, claim_id, "--known-at", before_capture
        )
        self.assert_finding(project_id, claim_id, "--known-at", published_at)
        self.assertEqual(
            self.cli("evidence", project_id, claim_id, "--known-at", published_at)[
                "quotation"
            ],
            EXCERPT,
        )
        self.assertEqual(
            self.cli("review", project_id, "--known-at", before_capture), []
        )
        review_at_publication = self.cli(
            "review", project_id, "--known-at", published_at
        )
        self.assertTrue(review_at_publication)
        self.assertTrue(
            all(row["quotation"] == EXCERPT for row in review_at_publication)
        )

        second_project, _ = self.project(owner="separate-owner")
        self.rejected_cli("findings", project_id, owner="separate-owner")
        self.rejected_cli("evidence", project_id, claim_id, owner="separate-owner")
        self.rejected_cli("evidence", second_project, claim_id, owner="separate-owner")
        self.rejected_cli("review", project_id, owner="separate-owner")
        unauthorized_export = self.directory / "unauthorized.json"
        self.rejected_cli(
            "export", project_id, unauthorized_export, owner="separate-owner"
        )
        self.assertFalse(unauthorized_export.exists())

        self.cli("revoke-source", project_id, fixture["snapshot_id"])
        self.assertEqual(self.cli("findings", project_id), [])
        self.assertEqual(
            self.cli("findings", project_id, "--known-at", published_at), []
        )
        self.rejected_cli("evidence", project_id, claim_id, "--known-at", published_at)
        audit = self.cli("review", project_id, "--known-at", published_at)
        self.assertEqual(len(audit), len(review_at_publication))
        for row in audit:
            self.assertFalse(row["evidence_available"])
            self.assertTrue(
                {"quotation", "locator", "sha256", "snapshot_id"}.isdisjoint(row)
            )
        revoked_export = self.directory / "revoked.json"
        self.rejected_cli("export", project_id, revoked_export)
        self.assertFalse(revoked_export.exists())

    def test_snapshot_is_immutable_and_missing_or_corrupt_artifact_fails_closed(self):
        project_id, _ = self.project()
        fixture = self.fixture(project_id)
        claim_id = fixture["accepted_candidate_id"]
        old_snapshot = fixture["snapshot_id"]
        evidence = self.cli("evidence", project_id, claim_id)
        artifact = self.artifacts / evidence["sha256"]
        original = artifact.read_bytes()
        changed_bytes = original + b"\nA later captured version."
        changed_digest = hashlib.sha256(changed_bytes).hexdigest()
        changed_snapshot = uuid4()

        with (
            self.assertRaises(psycopg.errors.CheckViolation),
            psycopg.connect(self.dsn) as connection,
        ):
            connection.execute(
                "UPDATE asterism.source_snapshot SET sha256 = %s WHERE project_id = %s AND id = %s",
                (changed_digest, project_id, old_snapshot),
            )
        (self.artifacts / changed_digest).write_bytes(changed_bytes)
        with psycopg.connect(self.dsn) as connection:
            updated = connection.execute(
                """
                INSERT INTO asterism.source_snapshot
                    (project_id, id, locator, sha256, source_published_on, captured_at)
                SELECT project_id, %s, locator, %s, source_published_on, clock_timestamp()
                FROM asterism.source_snapshot WHERE project_id = %s AND id = %s
                """,
                (changed_snapshot, changed_digest, project_id, old_snapshot),
            )
            self.assertEqual(updated.rowcount, 1)
        self.assertEqual(self.cli("evidence", project_id, claim_id), evidence)

        for bad_data in (None, b"tampered evidence"):
            with self.subTest(
                artifact_state="missing" if bad_data is None else "corrupt"
            ):
                if bad_data is None:
                    artifact.unlink()
                else:
                    artifact.write_bytes(bad_data)
                self.assertEqual(self.cli("findings", project_id), [])
                self.rejected_cli("evidence", project_id, claim_id)
        artifact.write_bytes(original)
        self.assert_finding(project_id, claim_id)
        self.assertEqual(
            self.cli("evidence", project_id, claim_id)["quotation"], EXCERPT
        )

    def test_publication_requires_intact_claim_provenance_and_required_decision(self):
        project_id, _ = self.project()
        fixture = self.fixture(project_id)
        accepted = fixture["accepted_candidate_id"]
        other_project, _ = self.project(owner="separate-owner")
        other_fixture = self.fixture(other_project, owner="separate-owner")
        missing_evidence, forged_anchor, missing_decision = (uuid4() for _ in range(3))
        unsupported_receipt, wrong_review = uuid4(), uuid4()
        copy_claim = """
            INSERT INTO asterism.claim_revision
                (project_id, id, claim_id, revision, run_id, scope_id, subject_id, work_id,
                 predicate, event_state, attribution, money_original, amount, currency,
                 unit, amount_kind, event_on)
            SELECT project_id, %(candidate)s, %(candidate)s, revision, run_id, scope_id,
                   subject_id, work_id, coalesce(%(predicate)s, predicate), event_state, attribution,
                   money_original, amount, currency, unit, amount_kind, event_on
            FROM asterism.claim_revision WHERE project_id = %(project)s AND id = %(seed)s
        """
        with psycopg.connect(self.dsn) as connection:
            # Inject inconsistent persisted states that the normal fixture writer never creates.
            for candidate, seed in (
                (missing_evidence, accepted),
                (forged_anchor, accepted),
                (missing_decision, accepted),
                (wrong_review, accepted),
                (unsupported_receipt, fixture["rejected_candidate_id"]),
            ):
                connection.execute(
                    copy_claim,
                    {
                        "candidate": candidate,
                        "project": project_id,
                        "seed": seed,
                        "predicate": None,
                    },
                )
            with (
                self.assertRaises(psycopg.errors.CheckViolation),
                connection.transaction(),
            ):
                connection.execute(
                    copy_claim,
                    {
                        "candidate": uuid4(),
                        "project": project_id,
                        "seed": accepted,
                        "predicate": "unknown_relationship",
                    },
                )
            foreign_evidence = connection.execute(
                "SELECT id FROM asterism.evidence_item WHERE project_id = %s AND snapshot_id = %s",
                (other_project, other_fixture["snapshot_id"]),
            ).fetchone()[0]
            with (
                self.assertRaises(psycopg.errors.ForeignKeyViolation),
                connection.transaction(),
            ):
                connection.execute(
                    "INSERT INTO asterism.evidence_link VALUES (%s, %s, %s)",
                    (project_id, missing_evidence, foreign_evidence),
                )

            invented_passage = "Studio A received ₹100 crore."
            forged_evidence = uuid4()
            connection.execute(
                """
                INSERT INTO asterism.evidence_item
                    (project_id, id, snapshot_id, start_offset, end_offset, quotation)
                VALUES (%s, %s, %s, 0, %s, %s)
                """,
                (
                    project_id,
                    forged_evidence,
                    fixture["snapshot_id"],
                    len(invented_passage),
                    invented_passage,
                ),
            )
            connection.execute(
                "INSERT INTO asterism.evidence_link VALUES (%s, %s, %s)",
                (project_id, forged_anchor, forged_evidence),
            )
            for candidate in (missing_decision, wrong_review, unsupported_receipt):
                connection.execute(
                    """
                    INSERT INTO asterism.evidence_link
                    SELECT project_id, %s, evidence_id FROM asterism.evidence_link
                    WHERE project_id = %s AND claim_revision_id = %s
                    """,
                    (candidate, project_id, accepted),
                )
            with (
                self.assertRaises(psycopg.errors.ForeignKeyViolation),
                connection.transaction(),
            ):
                connection.execute(
                    """
                    INSERT INTO asterism.publication (project_id, claim_revision_id, decision_id)
                    VALUES (%s, %s, %s)
                    """,
                    (project_id, missing_decision, uuid4()),
                )
            for candidate, basis in (
                (missing_evidence, "prerecorded_fixture_v1"),
                (forged_anchor, "prerecorded_fixture_v1"),
                (wrong_review, "evidence_check_v1"),
                (unsupported_receipt, "prerecorded_fixture_v1"),
            ):
                decision_id = uuid4()
                connection.execute(
                    """
                    INSERT INTO asterism.review_decision
                        (project_id, id, claim_revision_id, status, basis, reason)
                    VALUES (%s, %s, %s, 'accepted', %s, 'invalid fixture state')
                    """,
                    (project_id, decision_id, candidate, basis),
                )
                connection.execute(
                    """
                    INSERT INTO asterism.publication (project_id, claim_revision_id, decision_id)
                    VALUES (%s, %s, %s)
                    """,
                    (project_id, candidate, decision_id),
                )

        self.assert_finding(project_id, accepted)
        for label, candidate in (
            ("missing evidence", missing_evidence),
            ("forged anchor", forged_anchor),
            ("missing decision", missing_decision),
            ("wrong review basis", wrong_review),
            ("unsupported receipt", unsupported_receipt),
        ):
            with self.subTest(candidate=label):
                self.rejected_cli("evidence", project_id, candidate)
        bundle_path = self.directory / "unrestorable-provenance.json"
        self.rejected_cli("export", project_id, bundle_path)
        self.assertFalse(bundle_path.exists())

    def test_private_bundle_rejects_invalid_inputs_and_clean_restore_round_trips(self):
        project_id, _ = self.project()
        fixture = self.fixture(project_id)
        accepted = fixture["accepted_candidate_id"]
        rejected = fixture["rejected_candidate_id"]
        export_file = self.directory / "original.json"
        self.cli("export", project_id, export_file)
        self.assertEqual(stat.S_IMODE(export_file.stat().st_mode), 0o600)
        original = json.loads(export_file.read_text())
        self.assertEqual(
            original["manifest"]["format"], "asterism-private-research-bundle"
        )
        self.assertEqual(original["manifest"]["version"], 5)
        self.assertEqual(original["manifest"]["project_id"], project_id)
        self.assertEqual(original["published_claim_revision_ids"], [accepted])
        records = original["private_records"]
        self.assertTrue(records["audit_event"])
        self.assertEqual(
            {
                row["claim_revision_id"]: row["status"]
                for row in records["review_decision"]
            },
            {accepted: "accepted", rejected: "rejected"},
        )
        self.assertEqual(
            original["manifest"]["records_sha256"], canonical_digest(records)
        )
        self.assertEqual(
            original["manifest"]["published_sha256"], canonical_digest([accepted])
        )
        self.assertEqual(
            set(original["manifest"]["artifact_sha256"]), set(original["artifacts"])
        )
        self.assertTrue(original["artifacts"])
        for digest, encoded in original["artifacts"].items():
            self.assertEqual(
                hashlib.sha256(base64.b64decode(encoded)).hexdigest(), digest
            )

        incompatible = copy.deepcopy(original)
        incompatible["manifest"]["version"] += 1
        corrupt = copy.deepcopy(original)
        digest = next(iter(corrupt["artifacts"]))
        corrupt["artifacts"][digest] = base64.b64encode(b"different artifact").decode(
            "ascii"
        )
        broken_reference = copy.deepcopy(original)
        invalid_records = broken_reference["private_records"]
        invalid_records["evidence_item"][0]["snapshot_id"] = str(uuid4())
        broken_reference["manifest"]["records_sha256"] = canonical_digest(
            invalid_records
        )
        bogus_projection = copy.deepcopy(original)
        bogus_projection["published_claim_revision_ids"] = sorted([accepted, rejected])
        bogus_projection["manifest"]["published_sha256"] = canonical_digest(
            bogus_projection["published_claim_revision_ids"]
        )
        for label, bundle, reason in (
            (
                "incompatible-version",
                incompatible,
                "Unsupported bundle format or version",
            ),
            ("bad-artifact", corrupt, "Bundle artifact checksum mismatch"),
            ("broken-reference", broken_reference, "broken references"),
            ("wrong-projection", bogus_projection, "does not match eligible findings"),
        ):
            with self.subTest(bundle=label):
                bad_path = self.directory / f"{label}.json"
                bad_path.write_text(
                    json.dumps(bundle, ensure_ascii=False), encoding="utf-8"
                )
                self.assertIn(
                    reason, self.rejected_cli("import", bad_path, restore=True)
                )
                with psycopg.connect(self.restore_dsn) as connection:
                    self.assertIsNone(
                        connection.execute(
                            "SELECT id FROM asterism.project WHERE id = %s",
                            (project_id,),
                        ).fetchone()
                    )

        self.assertEqual(
            self.cli("import", export_file, restore=True)["project_id"], project_id
        )
        self.assert_finding(project_id, accepted, restore=True)
        self.assertEqual(
            self.cli("evidence", project_id, accepted, restore=True),
            self.cli("evidence", project_id, accepted),
        )
        self.assertEqual(
            self.cli("review", project_id, restore=True), self.cli("review", project_id)
        )
        self.assertIn(
            "identifier collision",
            self.rejected_cli("import", export_file, restore=True),
        )
        restored_file = self.directory / "restored.json"
        self.cli("export", project_id, restored_file, restore=True)
        self.assertEqual(json.loads(restored_file.read_text()), original)
