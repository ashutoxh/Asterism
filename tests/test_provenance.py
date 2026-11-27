import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import psycopg

import test_foundation as foundation


OWNER = "provenance-test-owner"
FIXTURES = foundation.ROOT / "tests/fixtures/provenance"


class ProvenanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("ASTERISM_TEST_DSN")
        cls.restore_dsn = os.environ.get("ASTERISM_TEST_RESTORE_DSN")
        if not cls.dsn and not cls.restore_dsn:
            raise unittest.SkipTest(
                "Set ASTERISM_TEST_DSN and ASTERISM_TEST_RESTORE_DSN"
            )
        if not cls.dsn or not cls.restore_dsn:
            raise RuntimeError("Supply two PostgreSQL 16 test databases")
        with (
            psycopg.connect(cls.dsn) as primary,
            psycopg.connect(cls.restore_dsn) as restore,
        ):
            primary_target = (primary.info.host, primary.info.port, primary.info.dbname)
            restore_target = (restore.info.host, restore.info.port, restore.info.dbname)
            if primary_target == restore_target or any(
                connection.info.server_version // 10_000 != 16
                for connection in (primary, restore)
            ):
                raise RuntimeError("Supply distinct PostgreSQL 16 test databases")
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
        temporary = tempfile.TemporaryDirectory(prefix="asterism-provenance-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = self.directory / "artifacts"
        self.restore_artifacts = self.directory / "restore-artifacts"
        self.project_id = self.cli("create-project", "Offline provenance test")[
            "project_id"
        ]
        self.cli("approve-scope", self.project_id)

    def run_cli(self, *arguments, restore=False, owner=OWNER):
        dsn = self.restore_dsn if restore else self.dsn
        artifacts = self.restore_artifacts if restore else self.artifacts
        return foundation.FoundationTest.run_cli(dsn, artifacts, owner, *arguments)

    def cli(self, *arguments, restore=False, owner=OWNER):
        result = self.run_cli(*arguments, restore=restore, owner=owner)
        self.assertEqual(
            result.returncode, 0, f"{arguments[0]} failed\n{result.stderr}"
        )
        return json.loads(result.stdout)

    def rejected_cli(self, *arguments, owner=OWNER):
        result = self.run_cli(*arguments, owner=owner)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def capture(self, source_name, candidates):
        source = FIXTURES / f"{source_name}.txt"
        source_lines = source.read_text(encoding="utf-8").splitlines()[1:]
        input_rows = []
        for quotation, candidate in zip(source_lines, candidates, strict=True):
            case_id, subject, work, predicate, event_on, money_original = candidate
            input_rows.append(
                dict(
                    id=case_id,
                    subject=subject,
                    work=work,
                    predicate=f"financing_{predicate}",
                    event_on=event_on,
                    money_original=money_original,
                    quotation=quotation,
                )
            )
        shutil.copyfile(source, self.directory / source.name)
        manifest = self.directory / f"{source_name}.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "source": source.name,
                    "published_on": "2026-02-22",
                    "candidates": input_rows,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        result = self.cli("process-local", self.project_id, manifest)
        self.assertEqual(
            {row["status"] for row in result["candidates"].values()}, {"accepted"}
        )
        return result["snapshot_id"], {
            name: record["claim_revision_id"]
            for name, record in result["candidates"].items()
        }

    def capture_studio(self):
        return self.capture(
            "studio-bulletin",
            [
                (
                    "target",
                    "Orbit Studio",
                    "Lantern Film",
                    "target",
                    "2026-02-20",
                    "up to ₹127.50 crore",
                ),
                (
                    "receipt",
                    "Orbit Studio",
                    "Lantern Film",
                    "receipt",
                    "2026-02-20",
                    "₹40.25 crore",
                ),
                (
                    "later",
                    "Orbit Studio",
                    "Lantern Film",
                    "target",
                    "2026-02-21",
                    "up to ₹160 crore",
                ),
                (
                    "sequel",
                    "Orbit Studio",
                    "Lantern Sequel",
                    "target",
                    "2026-02-20",
                    "up to ₹200 crore",
                ),
            ],
        )

    def capture_target(self, source_name, money):
        snapshot, claims = self.capture(
            source_name,
            [
                (
                    "target",
                    "Orbit Studio",
                    "Lantern Film",
                    "target",
                    "2026-02-20",
                    money,
                ),
            ],
        )
        return snapshot, claims["target"]

    def findings(self, *options, restore=False):
        return {
            row["claim_revision_id"]: row
            for row in self.cli("findings", self.project_id, *options, restore=restore)
        }

    def evidence(self, revision, *options, restore=False):
        return self.cli(
            "evidence", self.project_id, revision, *options, restore=restore
        )

    def entities(self, *options, restore=False):
        return {
            row["name"]: row
            for row in self.cli("entities", self.project_id, *options, restore=restore)
        }

    def now(self):
        with psycopg.connect(self.dsn) as connection:
            return (
                connection.execute("SELECT clock_timestamp()").fetchone()[0].isoformat()
            )

    def set_origin(self, revision, origin=None):
        options = ("--origin", origin) if origin else ()
        evidence_id = self.evidence(revision)["evidence_id"]
        return self.cli(
            "set-origin",
            self.project_id,
            evidence_id,
            *options,
            "--reason",
            "Synthetic source attribution recorded by the operator",
        )

    def history(self, *, restore=False):
        return self.cli("provenance-history", self.project_id, restore=restore)

    def test_identity_merge_rejects_incompatible_and_cyclic_decisions_and_can_be_undone(
        self,
    ):
        _, initial = self.capture_studio()
        _, alias_claims = self.capture(
            "alias-bulletin",
            [
                (
                    "pictures",
                    "Orbit Pictures",
                    "Lantern Film",
                    "target",
                    "2026-02-20",
                    "up to ₹128 crore",
                ),
                (
                    "productions",
                    "Orbit Productions",
                    "Lantern Film",
                    "target",
                    "2026-02-20",
                    "up to ₹129 crore",
                ),
            ],
        )
        entities = self.entities()
        studio = entities["Orbit Studio"]["id"]
        pictures = entities["Orbit Pictures"]["id"]
        productions = entities["Orbit Productions"]["id"]
        film = entities["Lantern Film"]["id"]
        self.assertEqual(entities["Orbit Pictures"]["canonical_id"], pictures)
        original_evidence = self.evidence(alias_claims["pictures"])
        before_merge = self.now()
        foreign_project = self.cli("create-project", "Other provenance project")[
            "project_id"
        ]
        self.cli("approve-scope", foreign_project)
        self.cli("load-fixture", foreign_project)
        foreign_organization = next(
            row["id"]
            for row in self.cli("entities", foreign_project)
            if row["kind"] == "organization"
        )
        self.rejected_cli(
            "merge-entities",
            self.project_id,
            pictures,
            foreign_organization,
            "--reason",
            "Foreign entity is outside this project",
        )
        self.rejected_cli(
            "merge-entities",
            self.project_id,
            pictures,
            film,
            "--reason",
            "Different types",
        )
        first = self.cli(
            "merge-entities",
            self.project_id,
            pictures,
            studio,
            "--reason",
            "Synthetic alias on the studio register",
        )
        chained = self.cli(
            "merge-entities",
            self.project_id,
            productions,
            pictures,
            "--reason",
            "Second synthetic alias",
        )
        self.rejected_cli(
            "merge-entities",
            self.project_id,
            studio,
            productions,
            "--reason",
            "Would create a cycle",
        )
        during_merge = self.now()

        merged = self.entities()
        self.assertEqual(merged["Orbit Pictures"]["canonical_id"], studio)
        self.assertEqual(merged["Orbit Productions"]["canonical_id"], studio)
        historical = self.entities("--known-at", before_merge)
        self.assertEqual(historical["Orbit Pictures"]["canonical_id"], pictures)
        self.assertEqual(historical["Orbit Productions"]["canonical_id"], productions)
        merged_claims = self.findings()
        self.assertEqual(
            merged_claims[alias_claims["pictures"]]["canonical_subject_id"], studio
        )
        self.assertEqual(
            merged_claims[alias_claims["pictures"]]["canonical_work_id"], film
        )
        self.assertIn(
            "Orbit Pictures", merged_claims[alias_claims["pictures"]]["statement"]
        )
        self.assertIn(
            alias_claims["pictures"],
            merged_claims[initial["target"]]["conflict_claim_revision_ids"],
        )
        self.assertEqual(
            self.evidence(alias_claims["pictures"])["quotation"],
            original_evidence["quotation"],
        )

        undo = self.cli(
            "undo-merge",
            self.project_id,
            first["id"],
            "--reason",
            "Withdraw the first alias decision",
        )
        self.rejected_cli(
            "undo-merge", self.project_id, first["id"], "--reason", "Already undone"
        )
        self.assertEqual(undo["reverses_id"], first["id"])
        current = self.entities()
        self.assertEqual(current["Orbit Pictures"]["canonical_id"], pictures)
        self.assertEqual(current["Orbit Productions"]["canonical_id"], pictures)
        self.assertEqual(self.entities("--known-at", during_merge), merged)
        self.assertEqual(
            self.findings()[initial["target"]]["conflict_claim_revision_ids"], []
        )
        self.assertEqual(
            {row["id"] for row in self.history()["identity_decisions"]},
            {first["id"], chained["id"], undo["id"]},
        )
        self.rejected_cli(
            "provenance-history", self.project_id, owner="different-owner"
        )

        bundle = self.directory / "identity.json"
        self.cli("export", self.project_id, bundle)
        self.cli("import", bundle, restore=True)
        self.assertEqual(self.entities(restore=True), current)
        self.assertEqual(
            self.entities("--known-at", during_merge, restore=True), merged
        )
        self.assertEqual(self.history(restore=True), self.history())

    def test_origin_counts_are_distinct_known_origins_for_equal_comparable_values(self):
        _, studio = self.capture_studio()
        _, syndicated = self.capture_target("syndicated-bulletin", "up to ₹127.5 crore")
        _, unattributed = self.capture_target(
            "unattributed-bulletin", "up to ₹127.500 crore"
        )
        _, confirmed = self.capture_target(
            "confirmed-bulletin", "up to ₹127.5000 crore"
        )
        target = studio["target"]
        before_origins = self.now()
        original = self.set_origin(target, "orbit-press-bulletin")
        copy = self.set_origin(syndicated, "orbit-press-bulletin")
        unknown = self.set_origin(unattributed)
        supported = [target, syndicated, unattributed, confirmed]
        findings = self.findings()
        self.assertEqual(
            [findings[revision]["independent_origin_count"] for revision in supported],
            [1] * 4,
        )
        self.assertEqual(findings[target]["origin_key"], "orbit-press-bulletin")
        self.assertEqual(findings[syndicated]["origin_key"], "orbit-press-bulletin")
        self.assertIsNone(findings[unattributed]["origin_key"])
        self.assertIsNone(self.evidence(unattributed)["origin_key"])
        self.assertEqual(findings[studio["receipt"]]["independent_origin_count"], 0)
        self.assertEqual(findings[studio["later"]]["independent_origin_count"], 0)
        self.assertEqual(findings[studio["sequel"]]["independent_origin_count"], 0)

        second = self.set_origin(confirmed, "second-announcement-record")
        current = self.findings()
        self.assertEqual(
            [current[revision]["independent_origin_count"] for revision in supported],
            [2] * 4,
        )
        self.assertTrue(
            all(
                current[revision]["conflict_claim_revision_ids"] == []
                for revision in supported
            )
        )
        self.assertEqual(
            {current[revision]["money_original"] for revision in supported},
            {
                "up to ₹127.50 crore",
                "up to ₹127.5 crore",
                "up to ₹127.500 crore",
                "up to ₹127.5000 crore",
            },
        )
        historical = self.findings("--known-at", before_origins)
        self.assertTrue(
            all(
                historical[revision]["independent_origin_count"] == 0
                for revision in supported
            )
        )
        self.assertIsNone(
            self.evidence(target, "--known-at", before_origins)["origin_key"]
        )
        self.assertEqual(self.evidence(target)["origin_key"], "orbit-press-bulletin")
        before_reclassification = self.now()
        changed_origin = self.set_origin(confirmed)
        self.assertEqual(self.findings()[confirmed]["independent_origin_count"], 1)
        self.assertIsNone(self.evidence(confirmed)["origin_key"])
        self.assertEqual(
            self.evidence(confirmed, "--known-at", before_reclassification)[
                "origin_key"
            ],
            "second-announcement-record",
        )
        self.assertEqual(
            {row["id"] for row in self.history()["evidence_origins"]},
            {
                original["id"],
                copy["id"],
                unknown["id"],
                second["id"],
                changed_origin["id"],
            },
        )

    def test_correction_revises_comparable_conflicts_without_rewriting_history(self):
        studio_snapshot, studio = self.capture_studio()
        syndicated_snapshot, syndicated = self.capture_target(
            "syndicated-bulletin", "up to ₹127.5 crore"
        )
        _, confirmed = self.capture_target(
            "confirmed-bulletin", "up to ₹127.5000 crore"
        )
        contrary_snapshot, contrary = self.capture_target(
            "independent-bulletin", "up to ₹127 crore"
        )
        target = studio["target"]
        self.set_origin(target, "studio-bulletin")
        self.set_origin(syndicated, "studio-bulletin")
        self.set_origin(confirmed, "independent-supporting-bulletin")
        self.set_origin(contrary, "contrary-bulletin")
        prior = self.findings()
        self.assertEqual(prior[target]["conflict_claim_revision_ids"], [contrary])
        self.assertEqual(prior[syndicated]["conflict_claim_revision_ids"], [contrary])
        self.assertEqual(
            prior[contrary]["conflict_claim_revision_ids"],
            sorted([target, syndicated, confirmed]),
        )
        self.assertEqual(prior[target]["independent_origin_count"], 2)
        for case in ("receipt", "later", "sequel"):
            self.assertEqual(
                prior[studio[case]]["conflict_claim_revision_ids"], [], case
            )
        exact_evidence = self.evidence(contrary)
        cutoff = self.now()

        self.rejected_cli(
            "correct-source",
            self.project_id,
            contrary_snapshot,
            "--replacement",
            contrary_snapshot,
            "--reason",
            "No change",
        )
        correction = self.cli(
            "correct-source",
            self.project_id,
            contrary_snapshot,
            "--replacement",
            studio_snapshot,
            "--reason",
            "The publisher withdrew the conflicting bulletin",
        )
        self.assertEqual(correction["snapshot_id"], contrary_snapshot)
        self.assertEqual(correction["replacement_id"], studio_snapshot)
        self.rejected_cli(
            "correct-source",
            self.project_id,
            contrary_snapshot,
            "--reason",
            "Already corrected",
        )

        current = self.findings()
        self.assertEqual(set(current), set(prior) - {contrary})
        self.assertEqual(current[target]["conflict_claim_revision_ids"], [])
        self.assertEqual(current[syndicated]["conflict_claim_revision_ids"], [])
        self.assertEqual(current[target]["independent_origin_count"], 2)
        self.assertEqual(current[syndicated]["independent_origin_count"], 2)

        origin_correction = self.cli(
            "correct-source",
            self.project_id,
            studio_snapshot,
            "--replacement",
            syndicated_snapshot,
            "--reason",
            "The original operator permit was withdrawn",
        )
        self.assertEqual(origin_correction["snapshot_id"], studio_snapshot)
        current = self.findings()
        self.assertEqual(set(current), {syndicated, confirmed})
        self.assertEqual(current[syndicated]["independent_origin_count"], 2)
        repeated_origin_correction = self.cli(
            "correct-source",
            self.project_id,
            syndicated_snapshot,
            "--reason",
            "The copy of the withdrawn bulletin was subsequently removed",
        )
        current = self.findings()
        self.assertEqual(set(current), {confirmed})
        self.assertEqual(current[confirmed]["independent_origin_count"], 1)
        self.assertEqual(current[confirmed]["conflict_claim_revision_ids"], [])
        self.assertEqual(self.findings("--known-at", cutoff), prior)
        self.assertEqual(self.evidence(contrary, "--known-at", cutoff), exact_evidence)
        self.rejected_cli("evidence", self.project_id, contrary)
        self.assertEqual(
            self.history()["source_corrections"],
            [correction, origin_correction, repeated_origin_correction],
        )

        original = self.directory / "project.json"
        restored = self.directory / "restored.json"
        self.cli("export", self.project_id, original)
        bundle = json.loads(original.read_bytes())
        self.assertEqual(bundle["manifest"]["version"], 5)
        self.assertEqual(set(bundle["published_claim_revision_ids"]), set(current))
        self.assertIn(
            contrary,
            {
                row["claim_revision_id"]
                for row in bundle["private_records"]["publication"]
            },
        )
        self.assertEqual(
            self.cli("import", original, restore=True)["project_id"], self.project_id
        )
        self.assertEqual(self.findings(restore=True), current)
        self.assertEqual(self.findings("--known-at", cutoff, restore=True), prior)
        self.assertEqual(
            self.evidence(contrary, "--known-at", cutoff, restore=True), exact_evidence
        )
        self.assertEqual(self.history(restore=True), self.history())
        self.cli("export", self.project_id, restored, restore=True)
        self.assertEqual(restored.read_bytes(), original.read_bytes())
        self.cli("revoke-source", self.project_id, contrary_snapshot)
        self.rejected_cli("evidence", self.project_id, contrary, "--known-at", cutoff)
        exposed_history = json.dumps(self.history())
        self.assertNotIn("contrary-bulletin", exposed_history)
        self.assertNotIn(correction["reason"], exposed_history)
