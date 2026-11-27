import hashlib
import json
import os
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg

import test_foundation as foundation


OWNER = "pipeline-test-owner"
MANIFEST = foundation.ROOT / "asterism/evidence/fixtures/announcement.json"
EXPECTED = {
    "target": "accepted",
    "receipt": "accepted",
    "wrong-amount": "rejected",
    "wrong-date": "rejected",
    "wrong-subject": "rejected",
    "wrong-work": "rejected",
    "forged-quote": "rejected",
    "unproven-receipt": "held",
    "undisclosed": "held",
    "conflict": "held",
    "negative-receipt": "rejected",
}
SUPPORTED = {
    "target": (
        "financing_target",
        "proposed",
        "upper_bound",
        "up to ₹127.50 crore",
        "1275000000",
        "2026-02-20",
        "Orbit Studio announced it plans to seek up to ₹127.50 crore for Lantern Film.",
    ),
    "receipt": (
        "financing_receipt",
        "completed",
        "exact",
        "₹40.25 crore",
        "402500000",
        "2026-02-21",
        "Orbit Studio confirmed it received ₹40.25 crore for Lantern Film.",
    ),
}


class EvidencePipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("ASTERISM_TEST_DSN")
        cls.restore_dsn = os.environ.get("ASTERISM_TEST_RESTORE_DSN")
        if not cls.dsn and not cls.restore_dsn:
            raise unittest.SkipTest(
                "Set ASTERISM_TEST_DSN and ASTERISM_TEST_RESTORE_DSN"
            )
        if not cls.dsn or not cls.restore_dsn or cls.dsn == cls.restore_dsn:
            raise RuntimeError("Supply distinct PostgreSQL integration test DSNs")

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
            if any(
                conn.info.server_version // 10_000 != 16 for conn in (primary, restore)
            ):
                raise RuntimeError("Supply PostgreSQL 16 test databases")

        with tempfile.TemporaryDirectory() as directory:
            for dsn in (cls.dsn, cls.restore_dsn):
                result = foundation.FoundationTest.run_cli(
                    dsn, Path(directory), OWNER, "migrate"
                )
                if result.returncode:
                    raise RuntimeError(
                        f"Could not migrate test database\n{result.stderr}"
                    )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="asterism-pipeline-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = self.directory / "artifacts"
        self.restore_artifacts = self.directory / "restore-artifacts"
        self.project_id = self.cli("create-project", "Offline evidence pipeline")[
            "project_id"
        ]
        self.cli("approve-scope", self.project_id)

    def run_cli(self, *arguments, restore=False):
        dsn = self.restore_dsn if restore else self.dsn
        artifacts = self.restore_artifacts if restore else self.artifacts
        return foundation.FoundationTest.run_cli(dsn, artifacts, OWNER, *arguments)

    def cli(self, *arguments, restore=False):
        result = self.run_cli(*arguments, restore=restore)
        self.assertEqual(
            result.returncode, 0, f"{arguments[0]} failed\n{result.stderr}"
        )
        return json.loads(result.stdout)

    def rejected_cli(self, *arguments, restore=False):
        result = self.run_cli(*arguments, restore=restore)
        self.assertGreater(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def process(self, manifest=MANIFEST):
        return self.cli("process-local", self.project_id, manifest)

    def manifest_fixture(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        directory = self.directory / "manifest"
        directory.mkdir()
        path = directory / MANIFEST.name
        shutil.copyfile(
            MANIFEST.parent / manifest["source"], directory / manifest["source"]
        )
        return path, manifest

    def test_pipeline_verifies_financial_claims_and_preserves_exact_evidence(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        source_bytes = (MANIFEST.parent / manifest["source"]).read_bytes()
        text = source_bytes.decode("utf-8")
        inputs = {candidate["id"]: candidate for candidate in manifest["candidates"]}
        outcome = self.process()
        candidates = outcome["candidates"]
        self.assertEqual(
            {key: value["status"] for key, value in candidates.items()}, EXPECTED
        )
        case_by_revision = {
            value["claim_revision_id"]: key for key, value in candidates.items()
        }
        self.assertEqual(len(case_by_revision), len(candidates))

        findings = {
            case_by_revision[row["claim_revision_id"]]: row
            for row in self.cli("findings", self.project_id)
        }
        self.assertEqual(set(findings), set(SUPPORTED))
        for case_id, expected in SUPPORTED.items():
            with self.subTest(case=case_id):
                predicate, state, kind, original, amount, event_on, statement = expected
                row = findings[case_id]
                self.assertEqual(row["predicate"], predicate)
                self.assertEqual(row["event_state"], state)
                self.assertEqual(row["amount_kind"], kind)
                self.assertEqual(row["money_original"], original)
                self.assertIsInstance(row["amount"], str)
                self.assertEqual(Decimal(row["amount"]), Decimal(amount))
                self.assertEqual(row["currency"], "INR")
                self.assertEqual(row["unit"], "crore")
                self.assertEqual(row["event_on"], event_on)
                self.assertEqual(row["attribution"], "studio_announcement")
                self.assertEqual(row["statement"], statement)
                evidence = self.cli(
                    "evidence", self.project_id, row["claim_revision_id"]
                )
                self.assertEqual(evidence["snapshot_id"], outcome["snapshot_id"])
                self.assertEqual(evidence["quotation"], inputs[case_id]["quotation"])
                self.assertEqual(
                    evidence["quotation"],
                    text[evidence["start_offset"] : evidence["end_offset"]],
                )
                self.assertEqual(
                    evidence["source_published_on"], manifest["published_on"]
                )
                self.assertEqual(
                    evidence["sha256"], hashlib.sha256(source_bytes).hexdigest()
                )
                self.assertEqual(
                    (self.artifacts / evidence["sha256"]).read_bytes(), source_bytes
                )
                self.assertEqual(evidence["review_basis"], "local_text_v1")

        review = {
            case_by_revision[row["claim_revision_id"]]: row
            for row in self.cli("review", self.project_id)
        }
        self.assertEqual(
            {case_id: row["status"] for case_id, row in review.items()}, EXPECTED
        )
        for case_id, row in review.items():
            with self.subTest(case=case_id):
                self.assertTrue(row["reason"])
                if case_id == "forged-quote":
                    self.assertEqual(row["basis"], "evidence_check_v1")
                    self.assertNotIn("quotation", row)
                else:
                    self.assertEqual(row["basis"], "local_text_v1")
                if row["status"] != "accepted":
                    self.rejected_cli(
                        "evidence", self.project_id, row["claim_revision_id"]
                    )

    def test_offline_pipeline_rejects_untrusted_inputs_without_persisting_results(self):
        path, original = self.manifest_fixture()
        outside = self.directory / "outside.txt"
        outside.write_text("Private data outside fixture directory.", encoding="utf-8")
        (path.parent / "outside-link.txt").symlink_to(outside)
        for source in (
            "https://example.invalid/source.txt",
            "../outside.txt",
            str(outside),
            "outside-link.txt",
        ):
            with self.subTest(source=source):
                invalid = {**original, "source": source}
                path.write_text(json.dumps(invalid), encoding="utf-8")
                self.rejected_cli("process-local", self.project_id, path)

        for field, value in (
            ("accepted", True),
            ("money_original", "up to $127.50 crore"),
        ):
            with self.subTest(field=field):
                rows = original["candidates"].copy()
                rows[0] = {**rows[0], field: value}
                path.write_text(
                    json.dumps({**original, "candidates": rows}), encoding="utf-8"
                )
                self.rejected_cli("process-local", self.project_id, path)

        self.assertEqual(self.cli("findings", self.project_id), [])
        self.assertEqual(self.cli("review", self.project_id), [])
        with psycopg.connect(self.dsn) as conn:
            counts = conn.execute(
                """
                SELECT (SELECT count(*) FROM asterism.run WHERE project_id = %(project)s),
                       (SELECT count(*) FROM asterism.source_snapshot WHERE project_id = %(project)s)
                """,
                {"project": self.project_id},
            ).fetchone()
        self.assertEqual(counts, (0, 0))

    def test_reprocessing_is_idempotent_and_private_restore_preserves_decisions(self):
        outcome = self.process()
        original = self.directory / "original.json"
        restored = self.directory / "restored.json"
        replayed = self.directory / "replayed.json"
        self.cli("export", self.project_id, original)
        self.assertEqual(self.process(), outcome)
        self.cli("export", self.project_id, replayed)
        self.assertEqual(replayed.read_bytes(), original.read_bytes())

        bundle = json.loads(original.read_bytes())
        candidates = outcome["candidates"]
        accepted_ids = {candidates[case]["claim_revision_id"] for case in SUPPORTED}
        self.assertEqual(set(bundle["published_claim_revision_ids"]), accepted_ids)
        self.assertEqual(
            len(bundle["private_records"]["review_decision"]), len(EXPECTED)
        )
        self.assertEqual(
            self.cli("import", original, restore=True)["project_id"], self.project_id
        )
        self.assertEqual(
            self.cli("findings", self.project_id, restore=True),
            self.cli("findings", self.project_id),
        )
        self.assertEqual(
            self.cli("review", self.project_id, restore=True),
            self.cli("review", self.project_id),
        )
        for revision in accepted_ids:
            self.assertEqual(
                self.cli("evidence", self.project_id, revision, restore=True),
                self.cli("evidence", self.project_id, revision),
            )
        self.cli("export", self.project_id, restored, restore=True)
        self.assertEqual(restored.read_bytes(), original.read_bytes())

    def test_revised_source_creates_a_snapshot_without_changing_prior_evidence(self):
        path, manifest = self.manifest_fixture()
        path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        first = self.process(path)
        original_id = first["candidates"]["target"]["claim_revision_id"]
        original_evidence = self.cli("evidence", self.project_id, original_id)

        source = path.parent / manifest["source"]
        header, records = source.read_bytes().split(b"\n", 1)
        inserted = (
            "On 2026-02-19, Distant Studio confirmed it received ₹1 crore for Distant Film."
        ).encode("utf-8")
        changed = b"\n".join((header, inserted, records))
        source.write_bytes(changed)
        second = self.process(path)
        updated_id = second["candidates"]["target"]["claim_revision_id"]
        updated_evidence = self.cli("evidence", self.project_id, updated_id)

        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertEqual(updated_evidence["snapshot_id"], second["snapshot_id"])
        self.assertEqual(
            updated_evidence["sha256"], hashlib.sha256(changed).hexdigest()
        )
        self.assertGreater(
            updated_evidence["start_offset"], original_evidence["start_offset"]
        )
        self.assertEqual(updated_evidence["quotation"], original_evidence["quotation"])
        self.assertEqual(
            self.cli("evidence", self.project_id, original_id), original_evidence
        )

    def test_review_holds_when_the_source_cannot_establish_the_full_context(self):
        path, manifest = self.manifest_fixture()
        source = path.parent / manifest["source"]
        original_text = source.read_text(encoding="utf-8")
        target = manifest["candidates"][0]
        cases = (
            (
                {**target, "quotation": None},
                original_text,
                manifest["published_on"],
                "no evidence quotation",
            ),
            (
                target,
                original_text + target["quotation"] + "\n",
                manifest["published_on"],
                "multiple source locations",
            ),
            (
                target,
                original_text + "The announcement was subsequently disputed.\n",
                manifest["published_on"],
                "unrecognized or ambiguous",
            ),
            (target, original_text, "2026-02-19", "publication date"),
        )
        for candidate, text, published_on, reason in cases:
            with self.subTest(reason=reason):
                source.write_text(text, encoding="utf-8")
                path.write_text(
                    json.dumps(
                        {
                            **manifest,
                            "published_on": published_on,
                            "candidates": [candidate],
                        }
                    ),
                    encoding="utf-8",
                )
                result = self.process(path)["candidates"]["target"]
                self.assertEqual(result["status"], "held")
                review = self.cli("review", self.project_id)
                row = next(
                    item
                    for item in review
                    if item["claim_revision_id"] == result["claim_revision_id"]
                )
                self.assertIn(reason, row["reason"])
                self.assertEqual(self.cli("findings", self.project_id), [])

    def test_stored_approval_cannot_override_local_evidence_verification(self):
        outcome = self.process()
        candidates = outcome["candidates"]
        contradicted = candidates["wrong-amount"]["claim_revision_id"]
        accepted_ids = {candidates[case]["claim_revision_id"] for case in SUPPORTED}
        revision_id = uuid4()
        decision_id = uuid4()
        with psycopg.connect(self.dsn) as conn:
            # Keep the rejected claim and its real anchor while simulating an accepted clone.
            existing = conn.execute(
                """
                INSERT INTO asterism.claim_revision
                    (project_id, id, claim_id, revision, run_id, scope_id, subject_id, work_id,
                     predicate, event_state, attribution, money_original, amount, currency,
                     unit, amount_kind, event_on)
                SELECT project_id, %(revision)s, %(revision)s, revision, run_id, scope_id,
                       subject_id, work_id, predicate, event_state, attribution, money_original,
                       amount, currency, unit, amount_kind, event_on
                FROM asterism.claim_revision WHERE project_id = %(project)s AND id = %(seed)s
                """,
                {
                    "project": self.project_id,
                    "seed": contradicted,
                    "revision": revision_id,
                },
            )
            self.assertEqual(existing.rowcount, 1)
            linked = conn.execute(
                """
                INSERT INTO asterism.evidence_link
                SELECT project_id, %s, evidence_id FROM asterism.evidence_link
                WHERE project_id = %s AND claim_revision_id = %s
                """,
                (revision_id, self.project_id, contradicted),
            )
            self.assertEqual(linked.rowcount, 1)
            approval = conn.execute(
                """
                INSERT INTO asterism.review_decision
                    (project_id, id, claim_revision_id, status, basis, reason)
                SELECT project_id, %s, %s, status, basis, reason
                FROM asterism.review_decision WHERE project_id = %s AND claim_revision_id = %s
                """,
                (
                    decision_id,
                    revision_id,
                    self.project_id,
                    candidates["target"]["claim_revision_id"],
                ),
            )
            self.assertEqual(approval.rowcount, 1)
            conn.execute(
                """
                INSERT INTO asterism.publication (project_id, claim_revision_id, decision_id)
                VALUES (%s, %s, %s)
                """,
                (self.project_id, revision_id, decision_id),
            )

        self.assertEqual(
            {row["claim_revision_id"] for row in self.cli("findings", self.project_id)},
            accepted_ids,
        )
        self.rejected_cli("evidence", self.project_id, revision_id)
        export = self.directory / "invalid.json"
        self.rejected_cli("export", self.project_id, export)
        self.assertFalse(export.exists())
