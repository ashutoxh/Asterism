import json
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from asterism.live import repository
from asterism.live.contracts import Investigation
from asterism.store import connect

import test_board as board_tests


class InvestigationsTest(unittest.TestCase):
    setUpClass = classmethod(board_tests.BoardTest.setUpClass.__func__)
    setUp = board_tests.BoardTest.setUp
    cli = board_tests.BoardTest.cli
    server_command = board_tests.BoardTest.server_command
    board = board_tests.BoardTest.board
    request = board_tests.BoardTest.request

    def create(self, base_url, *, title, fixture="announcement", query=""):
        return self.request(
            base_url,
            "/api/investigations",
            send=json.dumps(
                {"title": title, "fixture": fixture, "query": query}
            ).encode(),
            expected=201,
        )

    def delete(self, base_url, project_id, *, expected=200, origin=None):
        headers = {"Origin": origin} if origin else {}
        request = Request(
            f"{base_url}/api/investigations/{project_id}",
            headers=headers,
            method="DELETE",
        )
        try:
            response = self.http.open(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.status, expected)
            return json.load(response)

    def test_saved_fixture_run_opens_after_restart_and_delete_revokes_reads(self):
        with self.board() as base_url:
            catalog = self.request(base_url, "/api/investigations")
            self.assertEqual(catalog["default_id"], self.project_id)
            self.assertIn(
                self.project_id, {row["id"] for row in catalog["investigations"]}
            )
            saved = self.create(
                base_url,
                title=" Field notes ",
                fixture="dense",
                query=" Zephyr Observatory ",
            )
            self.assertEqual(
                (saved["title"], saved["query"], saved["fixture"]),
                ("Field notes", "Zephyr Observatory", "dense"),
            )
            project = f"project={saved['id']}"
            self.assertIn("/app.js", self.request(base_url, f"/?{project}"))
            workspace = self.request(base_url, f"/api/workspace?{project}")
            self.assertEqual(workspace["project"]["id"], saved["id"])
            self.assertFalse(workspace["question"]["approved"])
            self.request(base_url, f"/api/run?{project}", send=b"{}", expected=409)
            self.request(base_url, f"/api/approve?{project}", send=b"{}")
            completed = self.request(base_url, f"/api/run?{project}", send=b"{}")
            self.assertEqual(len(completed["findings"]), 92)
            self.assertIsNone(self.request(base_url, "/api/workspace")["run"])

            report = self.request(base_url, f"/api/report?{project}")
            result = report["findings"][-1]
            evidence_url = result["evidence_url"]
            self.assertEqual(
                parse_qs(urlsplit(evidence_url).query)["project"], [saved["id"]]
            )
            self.assertEqual(
                self.request(base_url, evidence_url)["quotation"],
                result["citation"]["quotation"],
            )
            self.request(base_url, urlsplit(evidence_url).path, expected=404)

        with self.board() as base_url:
            rows = self.request(base_url, "/api/investigations")["investigations"]
            reopened = next(row for row in rows if row["id"] == saved["id"])
            self.assertEqual(reopened["query"], "Zephyr Observatory")
            self.assertEqual(
                self.request(base_url, f"/api/workspace?{project}"), completed
            )
            self.assertEqual(self.delete(base_url, saved["id"]), {"id": saved["id"]})
            self.assertNotIn(
                saved["id"],
                {
                    row["id"]
                    for row in self.request(base_url, "/api/investigations")[
                        "investigations"
                    ]
                },
            )
            for path in (
                f"/api/workspace?{project}",
                f"/api/engineering?{project}",
                f"/api/events?{project}",
                evidence_url,
            ):
                self.request(base_url, path, expected=404)

        with self.board() as base_url:
            self.request(base_url, f"/api/workspace?{project}", expected=404)

    def test_owner_boundaries_validation_and_deleting_original_project(self):
        foreign = self.cli("create-project", "Foreign fixture", owner="other-owner")[
            "project_id"
        ]
        with connect(self.dsn) as conn:
            live = repository.create(
                conn,
                board_tests.OWNER,
                Investigation(title="Public record", question="Who signed it?"),
            )["id"]
        with self.board() as base_url:
            rows = self.request(base_url, "/api/investigations")["investigations"]
            self.assertNotIn(str(live), {row["id"] for row in rows})
            self.delete(base_url, live, expected=404)
            self.request(base_url, f"/api/events?project={live}", expected=404)
            self.assertNotIn(foreign, {row["id"] for row in rows})
            self.request(base_url, f"/api/workspace?project={foreign}", expected=404)
            self.delete(base_url, foreign, expected=404)
            self.delete(
                base_url,
                self.project_id,
                expected=403,
                origin="https://unrelated.example",
            )
            self.request(base_url, "/api/workspace?project=bad", expected=400)
            self.request(
                base_url,
                "/api/investigations",
                send=b'{"title":"Bad","fixture":"/tmp/fixture.json"}',
                expected=400,
            )
            replacement = self.create(base_url, title="Replacement fixture")
            self.assertEqual(
                self.delete(base_url, self.project_id), {"id": self.project_id}
            )
            self.assertEqual(
                self.request(base_url, "/api/workspace")["project"]["id"],
                replacement["id"],
            )

        with self.board() as base_url:
            self.assertEqual(
                self.request(base_url, "/api/investigations")["default_id"],
                replacement["id"],
            )
            self.request(
                base_url, f"/api/workspace?project={self.project_id}", expected=404
            )
