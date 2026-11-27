import json
import os
import tempfile
import unittest
from pathlib import Path

import psycopg

import test_foundation as foundation

from asterism.bundle import import_bundle
from asterism.evidence.capture import DEMO_MANIFEST
from asterism.store import ArtifactStore, approve_scope, connect, create_project


OWNER = "legacy-bundle-test-owner"
LATER_TABLES = {
    2: ("identity_decision", "evidence_origin", "source_correction"),
    3: ("worker_batch", "worker_task", "worker_attempt"),
    4: ("expansion_plan", "expansion_follow_up", "expansion_stop"),
    5: ("worker_cancellation", "project_event"),
}


class LegacyBundleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("ASTERISM_TEST_DSN")
        cls.restore_dsn = os.environ.get("ASTERISM_TEST_RESTORE_DSN")
        if not cls.dsn or not cls.restore_dsn:
            raise unittest.SkipTest("Set both PostgreSQL integration test DSNs")
        with (
            psycopg.connect(cls.dsn) as source,
            psycopg.connect(cls.restore_dsn) as restore,
        ):
            targets = {
                (conn.info.host, conn.info.port, conn.info.dbname)
                for conn in (source, restore)
            }
            if len(targets) != 2 or any(
                conn.info.server_version // 10_000 != 16 for conn in (source, restore)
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
        temporary = tempfile.TemporaryDirectory(prefix="asterism-legacy-bundle-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.artifacts = self.directory / "artifacts"
        self.restore_artifacts = self.directory / "restore-artifacts"

    def cli(self, *arguments, restore=False):
        dsn = self.restore_dsn if restore else self.dsn
        artifacts = self.restore_artifacts if restore else self.artifacts
        result = foundation.FoundationTest.run_cli(dsn, artifacts, OWNER, *arguments)
        self.assertEqual(
            result.returncode, 0, f"{arguments[0]} failed\n{result.stderr}"
        )
        return json.loads(result.stdout)

    def test_previous_bundle_versions_round_trip_without_generated_events(self):
        for version in range(1, 5):
            with self.subTest(version=version):
                project = self.cli("create-project", f"Legacy format {version}")[
                    "project_id"
                ]
                self.cli("approve-scope", project)
                initial = self.cli("process-local", project, DEMO_MANIFEST)
                anchor = initial["candidates"]["target"]["claim_revision_id"]
                if version == 2:
                    evidence = self.cli("evidence", project, anchor)
                    self.cli(
                        "set-origin",
                        project,
                        evidence["evidence_id"],
                        "--origin",
                        "synthetic-announcement",
                        "--reason",
                        "Legacy provenance record",
                    )
                elif version == 3:
                    self.cli("queue-local", project, DEMO_MANIFEST, "--budget", 11)
                elif version == 4:
                    self.cli(
                        "start-expansion", project, anchor, "--depth", 2, "--budget", 2
                    )

                original = self.directory / f"current-for-{version}.json"
                self.cli("export", project, original)
                legacy = json.loads(original.read_bytes())
                self.assertEqual(legacy["manifest"]["version"], 5)
                records = legacy["private_records"]
                self.assertTrue(records["project_event"])
                for since_version, tables in LATER_TABLES.items():
                    if since_version > version:
                        for table in tables:
                            removed = records.pop(table)
                            if table != "project_event":
                                self.assertFalse(removed, table)
                legacy["manifest"]["version"] = version
                legacy["manifest"]["records_sha256"] = foundation.canonical_digest(
                    records
                )
                source = self.directory / f"legacy-{version}.json"
                source.write_text(
                    json.dumps(
                        legacy,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n",
                    encoding="utf-8",
                )

                if version == 1:
                    with connect(self.restore_dsn) as conn, conn.transaction():
                        restore = import_bundle(
                            conn, ArtifactStore(self.restore_artifacts), OWNER, source
                        )
                        later_project = create_project(
                            conn, OWNER, "Write after nested restore"
                        )
                        approve_scope(conn, OWNER, later_project["project_id"])
                        self.assertEqual(
                            conn.execute(
                                "select count(*) as count from project_event where project_id = %s",
                                (later_project["project_id"],),
                            ).fetchone()["count"],
                            1,
                        )
                else:
                    restore = self.cli("import", source, restore=True)
                self.assertEqual(restore["project_id"], project)
                self.assertEqual(
                    self.cli("evidence", project, anchor, restore=True),
                    self.cli("evidence", project, anchor),
                )
                restored = self.directory / f"restored-{version}.json"
                self.cli("export", project, restored, restore=True)
                self.assertEqual(restored.read_bytes(), source.read_bytes())
