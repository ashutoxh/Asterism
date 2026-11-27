import csv
import io
import json
import unittest
from uuid import uuid4

import test_board as board_tests

from asterism.evidence.capture import DEMO_MANIFEST


class ReportingTest(unittest.TestCase):
    setUpClass = classmethod(board_tests.BoardTest.setUpClass.__func__)
    setUp = board_tests.BoardTest.setUp
    cli = board_tests.BoardTest.cli
    server_command = board_tests.BoardTest.server_command
    board = board_tests.BoardTest.board
    request = board_tests.BoardTest.request

    def run_board(self, base_url):
        self.request(base_url, "/api/approve", send=b"{}")
        return self.request(base_url, "/api/run", send=b"{}")

    def test_reports_and_downloads_include_exact_eligible_evidence(self):
        project_title = '=HYPERLINK("example") <script>'
        self.project_id = self.cli("create-project", project_title)["project_id"]
        with self.board() as base_url:
            self.assertEqual(self.request(base_url, "/api/history"), {"revisions": []})
            self.assertEqual(self.request(base_url, "/api/report")["findings"], [])
            self.request(base_url, "/api/approve", send=b"{}")
            cli_run = self.cli("process-local", self.project_id, DEMO_MANIFEST)
            workspace = self.request(base_url, "/api/run", send=b"{}")
            report = self.request(base_url, "/api/report")
            self.assertIsNone(report["revision"])
            self.assertEqual(report["overview"], workspace["overview"])
            self.assertEqual(
                {row["claim_revision_id"] for row in report["findings"]},
                {row["claim_revision_id"] for row in workspace["findings"]},
            )
            target = next(
                row
                for row in report["findings"]
                if row["predicate"] == "financing_target"
            )
            self.assertNotIn("image", target["work"])
            evidence = self.request(base_url, target["evidence_url"])
            citation = target["citation"]
            self.assertEqual(citation, {key: evidence[key] for key in citation})
            self.assertEqual(citation["quotation"], board_tests.TARGET_QUOTE)
            excerpt = (self.artifacts / citation["sha256"]).read_text(encoding="utf-8")
            self.assertEqual(
                excerpt[citation["start_offset"] : citation["end_offset"]],
                board_tests.TARGET_QUOTE,
            )

            downloads = {}
            for format, mime in (
                ("json", "application/json"),
                ("csv", "text/csv"),
                ("md", "text/markdown"),
            ):
                with self.http.open(
                    f"{base_url}/api/export?format={format}"
                ) as response:
                    self.assertEqual(response.headers.get_content_type(), mime)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(
                        response.headers["Content-Disposition"],
                        f'attachment; filename="asterism-report.{format}"',
                    )
                    downloads[format] = response.read().decode("utf-8")
            self.assertEqual(json.loads(downloads["json"]), report)
            rows = list(csv.DictReader(io.StringIO(downloads["csv"])))
            self.assertEqual(len(rows), 2)
            csv_target = next(
                row for row in rows if row["predicate"] == "financing_target"
            )
            self.assertEqual(csv_target["project_title"], "'" + project_title)
            self.assertEqual(csv_target["evidence_url"], target["evidence_url"])
            self.assertEqual(csv_target["quotation"], citation["quotation"])
            self.assertEqual(csv_target["sha256"], citation["sha256"])
            self.assertIn("&lt;script&gt;", downloads["md"])
            self.assertNotIn("<script>", downloads["md"])
            self.assertIn(board_tests.TARGET_QUOTE, downloads["md"])
            self.assertIn(f"]({target['evidence_url']})", downloads["md"])

            excluded = [
                row["claim_revision_id"]
                for row in self.cli("review", self.project_id)
                if row["status"] != "accepted"
            ]
            excluded.append(cli_run["candidates"]["target"]["claim_revision_id"])
            revisions = self.request(base_url, "/api/history")["revisions"]
            self.assertEqual(
                [row["run_id"] for row in revisions], [workspace["run"]["id"]]
            )
            for claim_id in excluded:
                for content in downloads.values():
                    self.assertNotIn(claim_id, content)
                self.request(base_url, f"/api/evidence/{claim_id}", expected=404)

            (self.artifacts / citation["sha256"]).write_text("Changed fixture")
            self.request(base_url, target["evidence_url"], expected=404)
            self.assertEqual(self.request(base_url, "/api/report")["findings"], [])
            self.assertEqual(
                self.request(base_url, "/api/export?format=json")["findings"], []
            )

    def test_revision_history_preserves_corrections_and_rechecks_access(self):
        with self.board() as base_url:
            workspace = self.run_board(base_url)
            run_id = workspace["run"]["id"]
            initial = self.request(base_url, "/api/history")["revisions"]
            self.assertEqual(
                [(row["kind"], row["id"]) for row in initial], [("run", run_id)]
            )
            revision_query = f"revision={run_id}"
            saved = self.request(base_url, f"/api/report?{revision_query}")
            self.assertEqual(saved["revision"], initial[0])
            self.assertEqual(len(saved["findings"]), 2)
            target = next(
                row
                for row in saved["findings"]
                if row["predicate"] == "financing_target"
            )
            evidence_url = target["evidence_url"]
            self.assertTrue(evidence_url.endswith(f"?{revision_query}"))
            self.assertEqual(
                self.request(base_url, evidence_url)["quotation"],
                board_tests.TARGET_QUOTE,
            )
            self.assertEqual(
                self.request(base_url, f"/api/export?format=json&{revision_query}"),
                saved,
            )

            snapshot_id = target["citation"]["snapshot_id"]
            self.cli(
                "correct-source",
                self.project_id,
                snapshot_id,
                "--reason",
                "Withdraw fixture",
            )
            revisions = self.request(base_url, "/api/history")["revisions"]
            self.assertEqual([row["kind"] for row in revisions], ["correction", "run"])
            self.assertEqual(revisions[1:], initial)
            corrected = self.request(
                base_url, f"/api/report?revision={revisions[0]['id']}"
            )
            self.assertEqual(corrected["revision"], revisions[0])
            self.assertEqual(corrected["findings"], [])
            self.assertEqual(self.request(base_url, "/api/report")["findings"], [])
            self.assertEqual(
                self.request(base_url, f"/api/report?{revision_query}"), saved
            )

            self.cli("approve-scope", self.project_id)
            newer = self.run_board(base_url)
            self.assertNotEqual(newer["run"]["id"], run_id)
            self.assertEqual(
                self.request(base_url, f"/api/report?{revision_query}"), saved
            )
            self.assertEqual(
                self.request(base_url, evidence_url)["quotation"],
                board_tests.TARGET_QUOTE,
            )

            self.cli("revoke-source", self.project_id, snapshot_id)
            self.request(base_url, evidence_url, expected=404)
            for path in ("/api/workspace?", "/api/report?", "/api/export?format=json&"):
                result = self.request(base_url, path + revision_query)
                self.assertEqual(result["findings"], [])
                self.assertNotIn(board_tests.TARGET_QUOTE, json.dumps(result))
            self.assertIn(
                initial[0], self.request(base_url, "/api/history")["revisions"]
            )

        with self.board() as base_url:
            self.assertIn(
                initial[0], self.request(base_url, "/api/history")["revisions"]
            )
            self.request(base_url, evidence_url, expected=404)

    def test_report_routes_reject_other_projects_and_invalid_access(self):
        with self.board() as base_url:
            report = self.run_board(base_url)
            claim_id = report["findings"][0]["claim_revision_id"]
            run_id = report["run"]["id"]
            for path in (
                "/api/history",
                f"/api/report?revision={run_id}",
                f"/api/export?format=md&revision={run_id}",
                f"/api/evidence/{claim_id}?revision={run_id}",
            ):
                self.request(
                    base_url,
                    path,
                    headers={"Origin": "https://unrelated.example"},
                    expected=403,
                )
            for path in (
                "/api/history?revision=1",
                "/api/report?revision=invalid",
                f"/api/workspace?revision={run_id}&revision={run_id}",
                "/api/export?format=html",
                "/api/export?format=",
                "/api/export",
            ):
                self.request(base_url, path, expected=400)
            self.request(base_url, f"/api/report?revision={uuid4()}", expected=404)

        self.project_id = self.cli("create-project", "Another board")["project_id"]
        with self.board() as base_url:
            other = self.run_board(base_url)
            for path in (
                f"/api/workspace?revision={run_id}",
                f"/api/report?revision={run_id}",
                f"/api/export?format=json&revision={run_id}",
                f"/api/evidence/{claim_id}?revision={other['run']['id']}",
            ):
                result = self.request(base_url, path, expected=404)
                self.assertNotIn(board_tests.TARGET_QUOTE, json.dumps(result))
