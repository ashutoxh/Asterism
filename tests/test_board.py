import json
import os
import selectors
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import psycopg

import test_foundation as foundation

from asterism.evidence.capture import DEMO_MANIFEST


OWNER = "board-test-owner"
TARGET_QUOTE = (
    "On 2026-02-20, Orbit Studio announced it plans to seek up to ₹127.50 crore "
    "for Lantern Film."
)


class BoardTest(unittest.TestCase):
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
        temporary = tempfile.TemporaryDirectory(prefix="asterism-board-test-")
        self.addCleanup(temporary.cleanup)
        self.artifacts = Path(temporary.name) / "artifacts"
        self.project_id = self.cli("create-project", "Offline research board")[
            "project_id"
        ]
        self.http = build_opener(ProxyHandler({}))

    def cli(self, *arguments, owner=OWNER):
        result = foundation.FoundationTest.run_cli(
            self.dsn, self.artifacts, owner, *arguments
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def server_command(self, owner):
        return [
            sys.executable,
            "-m",
            "devtools.fixture_cli",
            "--dsn",
            self.dsn,
            "--artifacts",
            str(self.artifacts),
            "--owner",
            owner,
            "serve",
            self.project_id,
            "--port",
            "0",
        ]

    @contextmanager
    def board(self, *options):
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                [*self.server_command(OWNER), *options],
                cwd=foundation.ROOT,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
                encoding="utf-8",
            )
            try:
                with selectors.DefaultSelector() as ready:
                    ready.register(process.stdout, selectors.EVENT_READ)
                    self.assertTrue(ready.select(timeout=10), "Board startup timed out")
                line = process.stdout.readline().strip()
                errors.seek(0)
                self.assertRegex(
                    line, r"^Asterism board: http://127\.0\.0\.1:\d+/$", errors.read()
                )
                yield line.removeprefix("Asterism board: ").rstrip("/")
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                process.stdout.close()

    def request(self, base_url, path, *, send=None, headers=None, expected=200):
        if send is not None:
            headers = {"Content-Type": "application/json", **(headers or {})}
        request = Request(base_url + path, data=send, headers=headers or {})
        try:
            response = self.http.open(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            content = response.read().decode("utf-8")
            self.assertEqual(response.status, expected, content)
            if response.headers.get_content_type() == "application/json":
                return json.loads(content)
            return content

    def workspace(self, base_url):
        return self.request(base_url, "/api/workspace")

    def test_dense_fixture_uses_the_normal_review_and_evidence_routes(self):
        with self.board("--fixture", "dense") as base_url:
            self.request(base_url, "/api/run", send=b"{}", expected=409)
            self.request(base_url, "/api/approve", send=b"{}")
            complete = self.request(base_url, "/api/run", send=b"{}")
            self.assertEqual(
                complete["overview"],
                {"published_count": 92, "rejected_count": 3, "held_count": 3},
            )
            pairs = {
                (row["subject"]["id"], row["work"]["id"])
                for row in complete["findings"]
            }
            self.assertEqual(len(pairs), 46)
            self.assertEqual(len({entity for pair in pairs for entity in pair}), 40)

            report = self.request(base_url, "/api/report")
            self.assertEqual(len(report["findings"]), 92)
            first = report["findings"][0]["citation"]
            source = (self.artifacts / first["sha256"]).read_text(encoding="utf-8")
            for row in report["findings"]:
                citation = row["citation"]
                self.assertEqual(citation["sha256"], first["sha256"])
                self.assertEqual(
                    source[citation["start_offset"] : citation["end_offset"]],
                    citation["quotation"],
                )

            last = report["findings"][-1]
            evidence = self.request(base_url, last["evidence_url"])
            self.assertEqual(evidence["quotation"], last["citation"]["quotation"])
            self.assertEqual(self.request(base_url, "/api/run", send=b"{}"), complete)

        with self.board() as base_url:
            self.assertEqual(self.workspace(base_url), complete)
            self.assertEqual(self.request(base_url, last["evidence_url"]), evidence)

    def test_approval_gates_one_persisted_run_and_public_board(self):
        with self.board() as base_url:
            self.assertIn("/app.js", self.request(base_url, "/"))
            self.assertIn('from "/graph.js"', self.request(base_url, "/app.js"))
            self.assertIn(
                "export function renderGraph", self.request(base_url, "/graph.js")
            )
            self.assertTrue(self.request(base_url, "/styles.css"))
            draft = self.workspace(base_url)
            self.assertEqual(draft["project"]["id"], self.project_id)
            self.assertFalse(draft["question"]["approved"])
            self.assertIsNone(draft["question"]["scope_id"])
            self.assertIsNone(draft["run"])
            self.assertEqual(draft["findings"], [])
            self.request(base_url, "/api/run", send=b"{}", expected=409)
            self.assertEqual(self.workspace(base_url), draft)

            self.request(
                base_url,
                "/api/approve",
                send=b"{}",
                headers={"Origin": "https://unrelated.example"},
                expected=403,
            )
            self.assertEqual(self.workspace(base_url), draft)

            self.request(
                base_url,
                "/api/approve",
                send=b' {"question":"Replace the approved scope"} ',
                expected=400,
            )
            self.assertEqual(self.workspace(base_url), draft)

            approved = self.request(
                base_url,
                "/api/approve",
                send=b"{}",
                headers={"Origin": base_url},
            )
            self.assertTrue(approved["question"]["approved"])
            self.assertIsNotNone(approved["question"]["scope_id"])
            self.assertEqual(approved["question"]["text"], draft["question"]["text"])
            self.assertIsNone(approved["run"])
            self.assertEqual(
                self.request(base_url, "/api/approve", send=b"{}"), approved
            )

            complete = self.request(base_url, "/api/run", send=b"{}")
            self.assertEqual(complete["question"], approved["question"])
            self.assertEqual(complete["run"]["status"], "completed")
            self.assertEqual(complete["run"]["worker_count"], 1)
            self.assertEqual(self.request(base_url, "/api/run", send=b"{}"), complete)
            self.assertEqual(
                complete["overview"],
                {"published_count": 2, "rejected_count": 6, "held_count": 3},
            )
            findings = {row["predicate"]: row for row in complete["findings"]}
            self.assertEqual(len(complete["findings"]), 2)
            self.assertEqual(set(findings), {"financing_target", "financing_receipt"})
            target = findings["financing_target"]
            receipt = findings["financing_receipt"]
            self.assertEqual(target["subject"]["name"], "Orbit Studio")
            self.assertEqual(target["work"]["name"], "Lantern Film")
            self.assertNotIn("image", target["subject"])
            image = target["work"]["image"]
            self.assertEqual(
                image["label"], "Synthetic fixture artwork for Lantern Film"
            )
            self.assertEqual(image["url"], "/fixtures/lantern-film.webp")
            with self.http.open(base_url + image["url"], timeout=10) as response:
                self.assertEqual(response.headers.get_content_type(), "image/webp")
                header = response.read(12)
                self.assertEqual((header[:4], header[8:]), (b"RIFF", b"WEBP"))
            self.assertNotIn("evidence", target)
            self.assertEqual(target["subject"]["id"], receipt["subject"]["id"])
            self.assertEqual(target["work"]["id"], receipt["work"]["id"])
            self.assertEqual(target["event_state"], "proposed")
            self.assertEqual(target["money_original"], "up to ₹127.50 crore")
            self.assertEqual(receipt["event_state"], "completed")
            self.assertEqual(receipt["money_original"], "₹40.25 crore")

            evidence_path = f"/api/evidence/{target['claim_revision_id']}"
            evidence = self.request(base_url, evidence_path)
            self.assertEqual(evidence["quotation"], TARGET_QUOTE)
            self.assertEqual(evidence["claim_revision_id"], target["claim_revision_id"])
            source_file = (self.artifacts / evidence["sha256"]).read_text(
                encoding="utf-8"
            )
            self.assertEqual(
                source_file[evidence["start_offset"] : evidence["end_offset"]],
                TARGET_QUOTE,
            )
            unpublished = [
                row
                for row in self.cli("review", self.project_id)
                if row["status"] != "accepted"
            ]
            self.assertEqual(len(unpublished), 9)
            for record in unpublished:
                self.request(
                    base_url,
                    f"/api/evidence/{record['claim_revision_id']}",
                    expected=404,
                )

        with psycopg.connect(self.dsn) as connection:
            scopes_and_runs = connection.execute(
                """select (select count(*) from asterism.scope where project_id = %s),
                          (select count(*) from asterism.run where project_id = %s)""",
                (self.project_id, self.project_id),
            ).fetchone()
            self.assertEqual(scopes_and_runs, (1, 1))

        with self.board() as base_url:
            self.assertEqual(self.workspace(base_url), complete)
            self.assertEqual(self.request(base_url, evidence_path), evidence)

    def test_workspace_and_evidence_apply_current_access(self):
        other_project = self.cli("create-project", "Separate owner", owner="other")
        self.cli("approve-scope", other_project["project_id"], owner="other")
        other_candidates = self.cli(
            "process-local", other_project["project_id"], DEMO_MANIFEST, owner="other"
        )["candidates"]
        self.assertNotEqual(other_project["project_id"], self.project_id)
        denied = subprocess.run(
            self.server_command("other"),
            cwd=foundation.ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(denied.returncode, 0)
        self.assertNotIn("Asterism board:", denied.stdout)

        with self.board() as base_url:
            self.request(base_url, "/api/approve", send=b"{}")
            complete = self.request(base_url, "/api/run", send=b"{}")
            target = next(
                row
                for row in complete["findings"]
                if row["predicate"] == "financing_target"
            )
            foreign_id = other_candidates["target"]["claim_revision_id"]
            denied = self.request(base_url, f"/api/evidence/{foreign_id}", expected=404)
            self.assertNotIn(TARGET_QUOTE, json.dumps(denied, ensure_ascii=False))

            evidence_path = f"/api/evidence/{target['claim_revision_id']}"
            evidence = self.request(base_url, evidence_path)
            self.cli("revoke-source", self.project_id, evidence["snapshot_id"])
            denied = self.request(base_url, evidence_path, expected=404)
            self.assertNotIn(TARGET_QUOTE, json.dumps(denied, ensure_ascii=False))
            updated = self.workspace(base_url)
            self.assertEqual(updated["findings"], [])
            self.assertEqual(updated["overview"]["published_count"], 0)
            self.assertEqual(updated["run"], complete["run"])

    def test_board_approval_and_findings_are_isolated_from_cli_runs(self):
        self.cli("approve-scope", self.project_id)
        self.cli("process-local", self.project_id, DEMO_MANIFEST)
        with self.board() as base_url:
            self.assertFalse(self.workspace(base_url)["question"]["approved"])
            approved = self.request(base_url, "/api/approve", send=b"{}")
            cli_run = self.cli("process-local", self.project_id, DEMO_MANIFEST)
            self.assertEqual(self.workspace(base_url), approved)
            complete = self.request(base_url, "/api/run", send=b"{}")
            self.assertNotEqual(complete["run"]["id"], cli_run["run_id"])
            self.assertEqual(len(complete["findings"]), 2)
            cli_claim = cli_run["candidates"]["target"]["claim_revision_id"]
            self.request(base_url, f"/api/evidence/{cli_claim}", expected=404)

            self.cli("approve-scope", self.project_id)
            self.assertFalse(self.workspace(base_url)["question"]["approved"])
            self.request(base_url, "/api/run", send=b"{}", expected=409)
            board_claim = complete["findings"][0]["claim_revision_id"]
            self.request(base_url, f"/api/evidence/{board_claim}", expected=404)

    def test_corrected_source_leaves_the_board_but_remains_in_history(self):
        with self.board() as base_url:
            self.request(base_url, "/api/approve", send=b"{}")
            complete = self.request(base_url, "/api/run", send=b"{}")
            claim_id = complete["findings"][0]["claim_revision_id"]
            path = f"/api/evidence/{claim_id}"
            evidence = self.request(base_url, path)
            correction = self.cli(
                "correct-source",
                self.project_id,
                evidence["snapshot_id"],
                "--reason",
                "Withdraw the synthetic announcement",
            )
            self.assertEqual(self.workspace(base_url)["findings"], [])
            self.request(base_url, path, expected=404)
            prior = self.cli(
                "evidence",
                self.project_id,
                claim_id,
                "--known-at",
                complete["findings"][0]["published_at"],
            )
            self.assertLess(
                complete["findings"][0]["published_at"], correction["recorded_at"]
            )
            self.assertEqual(prior, evidence)

    def test_failed_artifact_write_leaves_approved_question_retryable(self):
        self.artifacts.write_text("This path is a file", encoding="utf-8")
        with self.board() as base_url:
            approved = self.request(base_url, "/api/approve", send=b"{}")
            failure = self.request(base_url, "/api/run", send=b"{}", expected=500)
            self.assertNotIn(str(self.artifacts), json.dumps(failure))
            self.assertEqual(self.workspace(base_url), approved)

            with psycopg.connect(self.dsn) as connection:
                persisted = connection.execute(
                    """select (select count(*) from asterism.run where project_id = %s),
                              (select count(*) from asterism.source_snapshot where project_id = %s),
                              (select count(*) from asterism.claim_revision where project_id = %s)""",
                    (self.project_id, self.project_id, self.project_id),
                ).fetchone()
                self.assertEqual(persisted, (0, 0, 0))

            self.artifacts.unlink()
            complete = self.request(base_url, "/api/run", send=b"{}")
            self.assertEqual(complete["question"], approved["question"])
            self.assertEqual(complete["run"]["status"], "completed")
            self.assertEqual(len(complete["findings"]), 2)
