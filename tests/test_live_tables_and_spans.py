"""Release 1 acceptance tests: HTML tables, long-source windows, multi-span evidence, and v8 bundles."""

from copy import deepcopy
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import UUID, uuid4

import psycopg

import asterism.bundle as bundle_module
from asterism.bundle import export_bundle, import_bundle
from asterism.live import queue, restored_runs
from asterism.live.contracts import (
    CapturedPage,
    Claim,
    Extraction,
    Scope,
    Verdict,
)
from asterism.live.documents import parse_html, select_windows
from asterism.live.financial import normalize_financial
from asterism.live.provider_http import strict_schema
from asterism.live.publication import (
    merge_entities,
    published,
    resolve_claim_spans,
    undo_merge,
)
from asterism.live.runner import work
from asterism.live.web import app_for
from asterism.store import ArtifactStore, DomainError, connect, migrate, revoke_source
from tests.archive_fixtures import historical_archive
from tests.workspace_client import workspace_client


REPORT_URL = "https://treasury.example.org/reports/annual-aid-2025"


def build_long_financial_html() -> str:
    """Build a >40,000-char HTML report with identical amounts in two fiscal years past char 32,000."""
    filler_paragraph = (
        "<p>Regional infrastructure overview covering routine administrative compliance, "
        "municipal scheduling, archival cataloguing, and non-financial procedural updates "
        "published for general reference across district offices.</p>"
    )
    filler = "".join(
        f"<section><h2>Section {i}: Administrative Procedures</h2>{filler_paragraph * 4}</section>"
        for i in range(1, 46)
    )
    table = """
    <section>
      <h2>Section 46: Bilateral Assistance Schedule</h2>
      <p>Summary of bilateral support programs reported by Northland Treasury for Eastland.</p>
      <table>
        <caption>Bilateral Aid Programs (Amounts in USD millions)</caption>
        <thead>
          <tr>
            <th>Program</th>
            <th>Fiscal Year</th>
            <th>Amount</th>
            <th>Stage</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>Grid Resilience Fund</td>
            <td>FY 2024</td>
            <td>125.0<sup>1</sup></td>
            <td>Pledged</td>
          </tr>
          <tr>
            <td>Grid Resilience Fund</td>
            <td>FY 2025</td>
            <td>125.0<sup>1</sup></td>
            <td>Pledged</td>
          </tr>
        </tbody>
        <tfoot>
          <tr>
            <td colspan="4">[1] Pledged commitment only; subject to parliamentary appropriation and no funds have been disbursed.</td>
          </tr>
        </tfoot>
      </table>
    </section>
    """
    return (
        "<!doctype html><html><head>"
        "<title>Northland Treasury Annual Aid Report 2025</title>"
        '<meta property="article:published_time" content="2025-10-15T00:00:00Z">'
        f"</head><body><main><h1>Annual Aid Report 2025</h1>{filler}{table}</main></body></html>"
    )


class TableWindowAndFinancialUnitTests(unittest.TestCase):
    def test_financial_table_carries_merged_cells_only_within_their_row_group(self):
        document = parse_html("""
            <table><thead><tr><th>Year</th><th>Program</th><th>USD</th></tr></thead>
            <tbody><tr><td rowspan="0">2025</td><td>Schools</td><td>24</td></tr>
                   <tr><td>Clinics</td><td>32</td></tr></tbody>
            <tbody><tr><td>2026</td><td>Clinics</td><td>40</td></tr></tbody></table>
        """)
        self.assertIn("| 2025 | Clinics | 32 |", document.text)
        self.assertIn("| 2026 | Clinics | 40 |", document.text)

    def test_long_unbroken_paragraphs_respect_the_window_budget(self):
        scope = Scope(goal="Find Project Indigo", questions=["Which grant funded Indigo?"],
                      queries=["Project Indigo"])
        for text in ("boilerplate " * 4500 + "Project Indigo", "x" * 40000 + " Indigo grant"):
            for budget in (1000, 28000):
                selection = select_windows(text, scope, budget=budget)
                self.assertTrue(selection.truncated)
                self.assertLessEqual(selection.examined_characters, budget)
                self.assertIn("Indigo", selection.source_text)
                for window in selection.windows:
                    self.assertEqual(window.text, text[window.start_offset:window.end_offset])
                payload = selection.provider_payload()
                self.assertLessEqual(len(payload["source_text"]), budget)
                for segment in payload["source_segments"]:
                    self.assertEqual(
                        payload["source_text"][segment["source_text_start"]:segment["source_text_end"]],
                        text[segment["snapshot_start"]:segment["snapshot_end"]],
                    )
                self.assertEqual(payload["source_text"].count("Indigo"), 1)
                self.assertTrue(all("text" not in window for window in payload["windows"]))

    def test_span_limit_includes_the_implicit_primary_excerpt(self):
        entity = {"name": "Treasury", "kind": "organization", "context": "Publisher"}
        notes = [f"Footnote {n}" for n in range(6)]
        text = "\n".join(["Annual report", *notes])
        for count in (5, 6):
            claim = Claim(
                subject=entity,
                object=entity,
                statement="Annual report",
                relationship="issued",
                attribution="Treasury",
                qualifiers=[],
                excerpt="Annual report",
                spans=[
                    {"role": "qualification", "quotation": note}
                    for note in notes[:count]
                ],
            )
            resolved = resolve_claim_spans(text, claim)
            if count == 6:
                self.assertIsNone(resolved)
            else:
                self.assertEqual(len(resolved), 6)
                self.assertEqual(resolved[0]["role"], "primary")

    def test_html_table_preserves_caption_headers_units_and_footnote_markers(self):
        parsed = parse_html(build_long_financial_html())
        self.assertGreater(len(parsed.text), 35_000)
        self.assertEqual(parsed.title, "Northland Treasury Annual Aid Report 2025")
        self.assertEqual(parsed.dates, frozenset({date(2025, 10, 15)}))
        self.assertIn("Table: Bilateral Aid Programs (Amounts in USD millions)", parsed.text)
        self.assertIn("| Program | Fiscal Year | Amount | Stage |", parsed.text)
        self.assertIn("| Grid Resilience Fund | FY 2024 | 125.0 [1] | Pledged |", parsed.text)
        self.assertIn("| Grid Resilience Fund | FY 2025 | 125.0 [1] | Pledged |", parsed.text)
        self.assertNotIn("125.01", parsed.text)
        self.assertIn(
            "[1] Pledged commitment only; subject to parliamentary appropriation and no funds have been disbursed.",
            parsed.text,
        )

    def test_window_ranking_reaches_table_beyond_32000_chars(self):
        parsed = parse_html(build_long_financial_html())
        table_offset = parsed.text.index("Table: Bilateral Aid Programs")
        self.assertGreater(table_offset, 32_000)
        scope = Scope(
            goal="Check bilateral aid amounts, years, units and disbursement status for Eastland",
            questions=[
                "What bilateral aid did Northland Treasury pledge to Eastland in FY 2024 and FY 2025?"
            ],
            queries=["Northland Treasury bilateral aid Eastland"],
        )
        selection = select_windows(parsed.text, scope)
        self.assertTrue(selection.truncated)
        self.assertTrue(selection.unexamined_ranges)
        self.assertIn("Grid Resilience Fund", selection.source_text)
        self.assertIn("FY 2025", selection.source_text)
        self.assertIn("no funds have been disbursed", selection.source_text)
        self.assertTrue(
            any(
                window.start_offset <= table_offset < window.end_offset
                for window in selection.windows
            )
        )

    def test_decimal_financial_normalization_preserves_exact_units_and_unknowns(self):
        self.assertEqual(
            normalize_financial(
                {
                    "amount_original": "125.0",
                    "currency": "USD",
                    "scale": "million",
                    "amount_kind": "exact",
                    "event_state": "pledged",
                    "unit_label": "Amounts in USD millions",
                }
            ),
            {
                "currency": "USD",
                "scale": "million",
                "normalized_min": "125000000.000000",
                "normalized_max": "125000000.000000",
            },
        )
        self.assertEqual(
            normalize_financial(
                {
                    "amount_original": "$100,001 - $250,000",
                    "currency": "USD",
                    "scale": "unit",
                    "amount_kind": "range",
                    "event_state": "disclosed",
                    "unit_label": "USD",
                }
            ),
            {
                "currency": "USD",
                "scale": "unit",
                "normalized_min": "100001.000000",
                "normalized_max": "250000.000000",
            },
        )
        self.assertEqual(
            normalize_financial(
                {
                    "amount_original": None,
                    "currency": None,
                    "scale": None,
                    "amount_kind": "undisclosed",
                    "event_state": "undisclosed",
                }
            ),
            {
                "currency": None,
                "scale": None,
                "normalized_min": None,
                "normalized_max": None,
            },
        )

    def test_strict_schema_covers_multi_span_extraction(self):
        schema = strict_schema(Extraction)
        self.assertFalse(schema["additionalProperties"])
        defs = schema["$defs"]
        for name in ("Claim", "EvidenceSpan", "FinancialDetail", "Entity", "Qualifier"):
            self.assertIn(name, defs)
            self.assertFalse(defs[name]["additionalProperties"])
            self.assertEqual(
                set(defs[name]["required"]), set(defs[name]["properties"])
            )


class Release1FinancialTableIntegrationTests(unittest.TestCase):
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
        for dsn in (cls.dsn, cls.restore_dsn):
            with connect(dsn) as conn:
                migrate(conn)

    def test_release_1_financial_table_end_to_end_and_v8_bundle_round_trip(self):
        parsed = parse_html(build_long_financial_html())
        full_text = parsed.text
        row_2024 = "| Grid Resilience Fund | FY 2024 | 125.0 [1] | Pledged |"
        row_2025 = "| Grid Resilience Fund | FY 2025 | 125.0 [1] | Pledged |"
        unit_span = "Table: Bilateral Aid Programs (Amounts in USD millions)"
        footnote_span = "[1] Pledged commitment only; subject to parliamentary appropriation and no funds have been disbursed."
        entity_span = "Summary of bilateral support programs reported by Northland Treasury for Eastland."

        pos_2024 = full_text.index(row_2024)
        pos_2025 = full_text.index(row_2025)
        pos_unit = full_text.index(unit_span)
        pos_foot = full_text.index(footnote_span)
        pos_entity = full_text.index(entity_span)
        # Same amount "125.0 [1]" appears in both fiscal years beyond char 32,000.
        self.assertGreater(pos_2024, 32_000)
        self.assertGreater(pos_2025, 32_000)
        selection = select_windows(
            full_text,
            Scope(
                goal="Check bilateral aid amounts, years, units and disbursement status for Eastland",
                questions=[
                    "What bilateral aid did Northland Treasury pledge to Eastland in FY 2024 and FY 2025?"
                ],
                queries=["Northland Treasury bilateral aid Eastland"],
                domains=["treasury.example.org"],
            ),
        )
        self.assertTrue(selection.unexamined_ranges)
        unexamined_gap = max(
            selection.unexamined_ranges, key=lambda item: item[1] - item[0]
        )

        verifier_payloads = []

        class TableProviders:
            def capabilities(self):
                return {
                    "openai": {
                        "label": "OpenAI API",
                        "ready": True,
                        "discovery": True,
                        "requirement": "",
                    }
                }

            def validate(self, roles, scope):
                return None

            def search(self, provider, query, scope):
                return [REPORT_URL], {"search_calls": 1}

            def complete(self, provider, instruction, data, schema):
                if schema is Extraction:
                    self.assert_windows(data)
                    fy24_span_start = pos_2024 + row_2024.index("FY 2024")
                    fy25_span_start = pos_2025 + row_2025.index("FY 2025")
                    valid_2024 = {
                        "subject": {
                            "name": "Northland Treasury",
                            "kind": "organization",
                            "context": "donor ministry",
                        },
                        "relationship": "pledged bilateral aid to",
                        "object": {
                            "name": "Eastland",
                            "kind": "place",
                            "context": "recipient country",
                        },
                        "statement": "Northland Treasury pledged USD 125.0 million to Eastland for Grid Resilience Fund in FY 2024.",
                        "attribution": "Northland Treasury Annual Aid Report 2025",
                        "qualifiers": [
                            {"name": "program", "value": "Grid Resilience Fund"},
                            {"name": "fiscal_year", "value": "FY 2024"},
                        ],
                        "excerpt": row_2024,
                        "spans": [
                            {
                                "role": "primary",
                                "quotation": row_2024,
                                "start_offset": pos_2024,
                                "end_offset": pos_2024 + len(row_2024),
                            },
                            {
                                "role": "entity",
                                "quotation": entity_span,
                                "start_offset": pos_entity,
                                "end_offset": pos_entity + len(entity_span),
                            },
                            {
                                "role": "period",
                                "quotation": "FY 2024",
                                "start_offset": fy24_span_start,
                                "end_offset": fy24_span_start + len("FY 2024"),
                            },
                            {
                                "role": "units",
                                "quotation": unit_span,
                                "start_offset": pos_unit,
                                "end_offset": pos_unit + len(unit_span),
                            },
                            {
                                "role": "qualification",
                                "quotation": footnote_span,
                                "start_offset": pos_foot,
                                "end_offset": pos_foot + len(footnote_span),
                            },
                        ],
                        "financial": {
                            "amount_original": "125.0",
                            "currency": "USD",
                            "scale": "million",
                            "amount_kind": "exact",
                            "event_state": "pledged",
                            "period": "FY 2024",
                            "unit_label": "Amounts in USD millions",
                            "qualification": footnote_span,
                        },
                    }
                    valid_2025 = deepcopy(valid_2024)
                    valid_2025["subject"]["name"] = "Northland Ministry of Treasury"
                    valid_2025["statement"] = (
                        "Northland Ministry of Treasury pledged USD 125.0 million to Eastland for Grid Resilience Fund in FY 2025."
                    )
                    valid_2025["qualifiers"][1]["value"] = "FY 2025"
                    valid_2025["excerpt"] = row_2025
                    valid_2025["spans"][0] = {
                        "role": "primary",
                        "quotation": row_2025,
                        "start_offset": pos_2025,
                        "end_offset": pos_2025 + len(row_2025),
                    }
                    valid_2025["spans"][2] = {
                        "role": "period",
                        "quotation": "FY 2025",
                        "start_offset": fy25_span_start,
                        "end_offset": fy25_span_start + len("FY 2025"),
                    }
                    valid_2025["financial"]["period"] = "FY 2025"

                    # Negative case 1: wrong year (claims FY 2026 while citing FY 2025 row)
                    wrong_year = deepcopy(valid_2025)
                    wrong_year["statement"] = (
                        "Northland Treasury pledged USD 125.0 million to Eastland in FY 2026."
                    )
                    wrong_year["financial"]["period"] = "FY 2026"

                    # Negative case 2: claims completed disbursement while footnote says pledged / no funds disbursed
                    fake_payment = deepcopy(valid_2025)
                    fake_payment["statement"] = (
                        "Northland Treasury disbursed USD 125.0 million to Eastland in FY 2025."
                    )
                    fake_payment["financial"]["event_state"] = "disbursed"

                    # Negative case 3: missing currency and unit
                    missing_unit = deepcopy(valid_2025)
                    missing_unit["statement"] = (
                        "Northland Treasury pledged 125.0 to Eastland in FY 2025."
                    )
                    missing_unit["financial"]["currency"] = None
                    missing_unit["financial"]["unit_label"] = None

                    # Negative case 4: unanchored offset inside an unexamined range
                    unexamined_start, unexamined_end = unexamined_gap
                    raw_slice = full_text[
                        unexamined_start : min(unexamined_start + 80, unexamined_end)
                    ]
                    unexamined_quote = raw_slice.strip()
                    quote_start = unexamined_start + raw_slice.index(unexamined_quote)
                    outside_window = deepcopy(valid_2025)
                    outside_window["excerpt"] = unexamined_quote
                    outside_window["spans"] = [
                        {
                            "role": "primary",
                            "quotation": unexamined_quote,
                            "start_offset": quote_start,
                            "end_offset": quote_start + len(unexamined_quote),
                        }
                    ]

                    return Extraction.model_validate(
                        {
                            "claims": [
                                valid_2024,
                                valid_2025,
                                wrong_year,
                                fake_payment,
                                missing_unit,
                                outside_window,
                            ]
                        }
                    ), {"output_tokens": 120}

                if schema is Verdict:
                    verifier_payloads.append(data)
                    # Even an overly permissive verifier model must be fenced by deterministic checks
                    # for wrong year, missing unit, and pledge-vs-disbursed contradiction.
                    return Verdict(
                        status="supported",
                        reason="Model marked supported before deterministic financial gate",
                    ), {"output_tokens": 20}
                raise AssertionError(f"Unexpected schema {schema}")

            def assert_windows(self, data):
                assert data["representation_version"] == "html_table_v1"
                assert data["snapshot_digest"] == sha256(full_text.encode()).hexdigest()
                assert any(
                    w["start_offset"] <= pos_2025 < w["end_offset"]
                    for w in data["windows"]
                )

        def capture_report(url, scope):
            self.assertEqual(url, REPORT_URL)
            return CapturedPage(
                url=url,
                title=parsed.title,
                text=full_text,
                published_on=date(2025, 10, 15),
                content_type="text/html",
                retrieved_at=datetime.now(UTC),
                digest=sha256(full_text.encode()).hexdigest(),
            )

        with tempfile.TemporaryDirectory(prefix="asterism-r1-test-") as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "artifacts")
            restored_artifacts = ArtifactStore(root / "restored-artifacts")
            owner = f"r1-owner-{uuid4()}"
            providers = TableProviders()
            client = workspace_client(
                app_for(self.dsn, artifacts, owner, providers),
                base_url="http://127.0.0.1:8765",
            )
            created = client.post(
                "/api/live/investigations",
                json={
                    "title": "Bilateral Aid 2025",
                    "question": "What bilateral aid did Northland Treasury pledge to Eastland in FY 2024 and FY 2025?",
                    "keywords": ["Northland Treasury", "Eastland", "FY 2025"],
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            project_id = UUID(created.json()["id"])
            base = f"/api/live/{project_id}"

            started = client.post(
                f"{base}/runs",
                json={
                    "scope": {
                        "goal": "Check bilateral aid amounts, years, units and disbursement status for Eastland",
                        "questions": [
                            "What bilateral aid did Northland Treasury pledge to Eastland in FY 2024 and FY 2025?"
                        ],
                        "queries": ["Northland Treasury bilateral aid Eastland"],
                        "domains": ["treasury.example.org"],
                    },
                    "roles": {
                        "planning": "openai",
                        "discovery": "openai",
                        "extraction": "openai",
                        "verification": "openai",
                    },
                    "request_id": str(uuid4()),
                    "workers": 2,
                    "question": "What bilateral aid did Northland Treasury pledge to Eastland in FY 2024 and FY 2025?",
                    "keywords": ["Northland Treasury", "Eastland"],
                },
            )
            self.assertEqual(started.status_code, 202, started.text)
            work(
                self.dsn,
                artifacts,
                owner,
                providers,
                once=True,
                capture_page=capture_report,
            )

            # Verifier received all 5 spans + surrounding context for every anchored candidate.
            self.assertEqual(len(verifier_payloads), 5)
            for payload in verifier_payloads:
                self.assertEqual(len(payload["evidence_spans"]), 5)
                self.assertTrue(
                    all(
                        "context_before" in sp and "context_after" in sp
                        for sp in payload["evidence_spans"]
                    )
                )

            workspace = client.get(f"{base}/workspace").json()
            review_by_statement = {row["statement"]: row for row in workspace["review"]}
            # Unanchored candidate outside examined window was dropped.
            self.assertEqual(len(review_by_statement), 5)
            self.assertEqual(
                review_by_statement[
                    "Northland Treasury pledged USD 125.0 million to Eastland for Grid Resilience Fund in FY 2024."
                ]["status"],
                "pending",
            )
            self.assertEqual(
                review_by_statement[
                    "Northland Ministry of Treasury pledged USD 125.0 million to Eastland for Grid Resilience Fund in FY 2025."
                ]["status"],
                "pending",
            )
            # Negative cases all failed verification and cannot be published.
            for rejected_stmt in (
                "Northland Treasury pledged USD 125.0 million to Eastland in FY 2026.",
                "Northland Treasury disbursed USD 125.0 million to Eastland in FY 2025.",
                "Northland Treasury pledged 125.0 to Eastland in FY 2025.",
            ):
                bad = review_by_statement[rejected_stmt]
                self.assertEqual(bad["status"], "unsupported")
                attempt = client.post(
                    f"{base}/review/{bad['id']}",
                    json={"decision": "approve", "reason": "Should fail"},
                )
                self.assertEqual(attempt.status_code, 409)

            # Approve both valid fiscal years.
            for stmt in (
                "Northland Treasury pledged USD 125.0 million to Eastland for Grid Resilience Fund in FY 2024.",
                "Northland Ministry of Treasury pledged USD 125.0 million to Eastland for Grid Resilience Fund in FY 2025.",
            ):
                approved = client.post(
                    f"{base}/review/{review_by_statement[stmt]['id']}",
                    json={
                        "decision": "approve",
                        "reason": "Verified table row, year, unit and footnote",
                    },
                )
                self.assertEqual(approved.status_code, 200, approved.text)

            workspace = client.get(f"{base}/workspace").json()
            findings = workspace["board"]["findings"]
            self.assertEqual(len(findings), 2)
            fy25 = next(item for item in findings if item["period"] == "FY 2025")
            ev = client.get(fy25["evidence_path"]).json()
            self.assertEqual(ev["quotation"], row_2025)
            self.assertEqual(ev["period"], "FY 2025")
            self.assertEqual(ev["unit_label"], "Amounts in USD millions")
            self.assertEqual(ev["event_state"], "pledged")
            self.assertEqual(ev["normalized_min"], "125000000.000000")
            self.assertEqual(ev["qualification"], footnote_span)
            self.assertEqual(
                [sp["role"] for sp in ev["spans"]],
                ["primary", "entity", "period", "units", "qualification"],
            )
            self.assertEqual(ev["spans"][2]["quotation"], "FY 2025")
            self.assertEqual(ev["spans"][3]["quotation"], unit_span)
            self.assertEqual(ev["spans"][4]["quotation"], footnote_span)

            # Cited exports carry row, year, unit and footnote.
            md = client.get(f"{base}/report?format=markdown").text
            csv_text = client.get(f"{base}/report?format=csv").text
            report_json = client.get(f"{base}/report?format=json").json()
            for rendered in (md, csv_text):
                self.assertIn("FY 2025", rendered)
                self.assertIn("Amounts in USD millions", rendered)
                self.assertIn(footnote_span, rendered)
            self.assertEqual(len(report_json["findings"][0]["citation"]["spans"]), 5)

            # Exercise reversible live merge + bundle v8 round-trip + tamper check + undo after restore.
            with connect(self.dsn) as conn:
                current = published(conn, artifacts, project_id)
                by_name = {item["subject"]["name"]: item["subject"]["id"] for item in current}
                merge = merge_entities(
                    conn,
                    artifacts,
                    owner,
                    project_id,
                    by_name["Northland Ministry of Treasury"],
                    by_name["Northland Treasury"],
                    "Same treasury department",
                )
                bundle_path = root / "v8.json"
                export_bundle(conn, artifacts, owner, project_id, bundle_path)

            bundle = historical_archive(bundle_path, 8)
            self.assertEqual(bundle["manifest"]["version"], 8)
            self.assertEqual(len(bundle["private_records"]["live_candidate_span"]), 25)
            self.assertEqual(len(bundle["private_records"]["live_identity_decision"]), 1)

            # Tampering with a span offset in the bundle must be rejected on import.
            tampered = deepcopy(bundle)
            tampered["private_records"]["evidence_item"][0]["start_offset"] += 1
            tampered["manifest"]["records_sha256"] = bundle_module._digest(
                tampered["private_records"]
            )
            tampered_path = root / "v8-tampered.json"
            tampered_path.write_text(json.dumps(tampered), encoding="utf-8")

            # Verify a v8 project with an interrupted follow-up run restores cleanly under its approval.
            followup_started = client.post(
                f"{base}/runs",
                json={
                    "scope": {
                        "goal": "Check follow-up bilateral disbursement notices",
                        "questions": ["Were any funds later disbursed for Eastland?"],
                        "queries": ["Eastland Grid Resilience Fund disbursement"],
                        "domains": ["treasury.example.org"],
                    },
                    "roles": {
                        "planning": "openai",
                        "discovery": "openai",
                        "extraction": "openai",
                        "verification": "openai",
                    },
                    "request_id": str(uuid4()),
                    "workers": 1,
                    "question": "Were any funds later disbursed for Eastland?",
                    "keywords": ["Eastland"],
                },
            )
            self.assertEqual(followup_started.status_code, 202, followup_started.text)
            followup_run_id = UUID(followup_started.json()["id"])
            self.addCleanup(client.post, f"{base}/runs/{followup_run_id}/cancel", json={})
            interrupted_bundle = root / "v8-interrupted.json"
            with connect(self.dsn) as conn:
                run_row = queue.open_run(conn, owner, followup_run_id)
                (leased_task,) = queue.claim(conn, owner, run_row, "discovery")
                conn.execute(
                    """update live_task set lease_until = clock_timestamp() - interval '1 second'
                       where id = %s""",
                    (leased_task["id"],),
                )
                export_bundle(conn, artifacts, owner, project_id, interrupted_bundle)

            historical_archive(interrupted_bundle, 8)
            with (
                connect(self.restore_dsn) as conn,
                conn.transaction(force_rollback=True),
            ):
                import_bundle(conn, restored_artifacts, owner, interrupted_bundle)
                self.assertIsNone(queue.open_run(conn, owner, followup_run_id))
                (plan,) = restored_runs.pending(conn, owner, project_id)["runs"]
                restored_runs.approve(conn, owner, project_id, followup_run_id, plan["review_token"], providers)
                recovered = queue.open_run(conn, owner, followup_run_id)
                self.assertEqual(queue.claim(conn, owner, recovered, "discovery"), [])
                attempts = conn.execute(
                    "select status, lease from live_attempt where task_id = %s",
                    (leased_task["id"],),
                ).fetchall()
                self.assertEqual(
                    attempts, [{"status": "uncertain", "lease": leased_task["lease"]}]
                )
                self.assertEqual(
                    sorted(
                        str(f["claim_revision_id"])
                        for f in published(conn, restored_artifacts, project_id)
                    ),
                    bundle["published_claim_revision_ids"],
                )

            with connect(self.restore_dsn) as conn:
                with self.assertRaises(DomainError):
                    import_bundle(conn, restored_artifacts, owner, tampered_path)
                import_bundle(conn, restored_artifacts, owner, bundle_path)
                restored_bundle = root / "v8-restored.json"
                export_bundle(conn, restored_artifacts, owner, project_id, restored_bundle)
                self.assertEqual(restored_bundle.read_bytes(), bundle_path.read_bytes())

                # Replay and undo existing merge after restore.
                restored_merged = published(conn, restored_artifacts, project_id)
                self.assertEqual(
                    len({item["subject"]["id"] for item in restored_merged}), 1
                )
                undo_merge(conn, owner, project_id, merge["id"], "Reopen after restore")
                restored_unmerged = published(conn, restored_artifacts, project_id)
                self.assertEqual(
                    len({item["subject"]["id"] for item in restored_unmerged}), 2
                )

            # Recheck revocation across map, evidence, history and exports on restored DB.
            restored_client = workspace_client(
                app_for(self.restore_dsn, restored_artifacts, owner, providers),
                base_url="http://127.0.0.1:8765",
            )
            before_revoke = restored_client.get(f"{base}/workspace").json()["cursor"]
            self.assertEqual(
                restored_client.get(
                    f"{fy25['evidence_path']}?revision={before_revoke}"
                ).status_code,
                200,
            )
            with connect(self.restore_dsn) as conn:
                revoke_source(conn, owner, project_id, UUID(ev["snapshot_id"]))
            self.assertEqual(
                restored_client.get(f"{base}/workspace").json()["board"]["findings"], []
            )
            self.assertEqual(
                restored_client.get(fy25["evidence_path"]).status_code, 404
            )
            self.assertEqual(
                restored_client.get(
                    f"{fy25['evidence_path']}?revision={before_revoke}"
                ).status_code,
                404,
            )
            self.assertEqual(
                restored_client.get(f"{base}/report?revision={before_revoke}").json()[
                    "findings"
                ],
                [],
            )
            self.assertNotIn(
                footnote_span,
                restored_client.get(f"{base}/report?format=markdown").text,
            )



if __name__ == "__main__":
    unittest.main()
