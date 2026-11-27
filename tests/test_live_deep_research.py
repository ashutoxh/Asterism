"""Release 2 & Release 3 acceptance tests: public disclosures, institutional funding, sandboxed PDFs, registries, follow-ups, and 1-vs-3 worker parity."""

import base64
from copy import deepcopy
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4
import zlib

import psycopg

import asterism.bundle as bundle_module
from asterism.bundle import export_bundle, import_bundle
from asterism.live import capture as capture_module
from asterism.live import connectors, documents, identity, playbooks, queue
from asterism.live.contracts import (
    CapturedPage,
    Extraction,
    ReassessmentPlan,
    Scope,
    Verdict,
)
from asterism.live import pdf_worker
from asterism.live.pdf_worker import DecoderUnavailable, extract_pdf_sandboxed
from asterism.live.operations import Operations, _rank_leads
from asterism.live.runner import work
from asterism.live.web import app_for
from asterism.store import ArtifactStore, DomainError, connect, migrate
from tests.archive_fixtures import historical_archive
from tests.workspace_client import workspace_client


def _pdf_stream(data: bytes) -> bytes:
    compressed = zlib.compress(data)
    return (f"<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode()
            + compressed + b"\nendstream")


def _pdf_document(objects: list[bytes]) -> bytes:
    document = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(document))
        document.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(document)
    document.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        document.extend(f"{offset:010} 00000 n \n".encode())
    document.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(document)


def make_test_pdf(pages: list[str]) -> bytes:
    kids = " ".join(f"{4 + 2*i} 0 R" for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for page in pages:
        objects.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                        f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)+2} 0 R >>").encode())
        lines = [b"BT /F1 10 Tf 14 TL 20 750 Td"]
        for text in page.splitlines():
            # Hex strings keep literal content independent of PDF delimiters.
            lines.append(f"<{text.encode('cp1252').hex()}> Tj T*".encode())
        objects.append(_pdf_stream(b"\n".join([*lines, b"ET"])))
    return _pdf_document(objects)


def dns_record(address="93.184.216.34", port=443):
    return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))


class Release2UnitTests(unittest.TestCase):
    def test_pdf_decodes_each_fonts_own_character_map(self):
        def unicode_map(destination):
            mapping = ("begincmap /CMapName /TestMap def /CMapType 2 def\n"
                       "1 begincodespacerange <00> <FF> endcodespacerange\n"
                       f"1 beginbfchar <31> <{destination}> endbfchar endcmap")
            return _pdf_stream(mapping.encode())

        font = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode {} 0 R >>"
        document = _pdf_document([
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 8 0 R >>",
            font.format(6).encode(), font.format(7).encode(),
            unicode_map("0031"), unicode_map("0039"),
            _pdf_stream(b"BT /F1 12 Tf 40 750 Td <31> Tj 0 -36 Td /F2 12 Tf <31> Tj ET"),
        ])
        self.assertEqual(extract_pdf_sandboxed(document).text.splitlines(), ["[Page 1]", "1", "9"])

    def test_missing_os_isolation_fails_before_starting_a_decoder(self):
        with (
            patch.object(pdf_worker.sys, "platform", "unqualified"),
            patch.object(pdf_worker.subprocess, "Popen") as start,
            self.assertRaises(DecoderUnavailable),
        ):
            extract_pdf_sandboxed(make_test_pdf(["Public disclosure"]))
        start.assert_not_called()

    def test_pdf_allows_literal_encrypt_text_and_benign_warnings_only(self):
        self.assertTrue(
            pdf_worker._benign_poppler_warnings(
                b"Syntax Warning: May not be a PDF file\nFontconfig warning: ignoring C\n"
            )
        )
        self.assertFalse(
            pdf_worker._benign_poppler_warnings(
                b"Syntax Warning: minor\nSyntax Error: Damaged stream\n"
            )
        )
        # Uncompressed text mentioning "/Encrypt" should not falsely trigger encryption check.
        stream = b"BT /F1 10 Tf 20 750 Td (The /Encrypt note) Tj ET"
        doc_with_literal = _pdf_document(
            [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                f"<< /Length {len(stream)} >>\nstream\n".encode()
                + stream
                + b"\nendstream",
            ]
        )
        self.assertIn("The /Encrypt note", extract_pdf_sandboxed(doc_with_literal).text)
        encrypted = doc_with_literal.replace(
            b"/Root 1 0 R >>", b"/Root 1 0 R /Encrypt 9 0 R >>"
        )
        with self.assertRaisesRegex(ValueError, "Encrypted PDF"):
            extract_pdf_sandboxed(encrypted)

    def test_html_overlapping_table_spans_and_deep_pdf_links_are_preserved(self):
        nav_links = "".join(
            f'<a href="/nav/item-{i}">Item {i}</a>' for i in range(250)
        )
        html = (
            f"<html><body><header>{nav_links}</header>"
            "<table><tbody>"
            '<tr><td rowspan="2">FY 2025</td><td>Aid</td><td>10</td></tr>'
            '<tr><td colspan="2">Disbursed</td></tr>'
            "</tbody></table>"
            '<a href="/filings/annual-disclosure-2025.pdf">Filing PDF</a>'
            "</body></html>"
        )
        parsed = documents.parse_html(html, base_url="https://treasury.example.org/")
        self.assertIn("FY 2025", parsed.text)
        self.assertIn("Disbursed", parsed.text)
        self.assertIn(
            "https://treasury.example.org/filings/annual-disclosure-2025.pdf",
            parsed.links,
        )

    def test_identifier_merge_suggestions_normalize_sec_cik_leading_zeros(self):
        findings = [
            {
                "subject": {
                    "id": uuid4(),
                    "name": "Acme Corp",
                    "kind": "organization",
                    "context": "issuer",
                    "identifiers": [{"namespace": "SEC_CIK", "value": "320193"}],
                },
                "object": {
                    "id": uuid4(),
                    "name": "Filing",
                    "kind": "work",
                    "context": "10-K",
                    "identifiers": [],
                },
            },
            {
                "subject": {
                    "id": uuid4(),
                    "name": "Acme Corporation",
                    "kind": "organization",
                    "context": "issuer",
                    "identifiers": [{"namespace": "SEC_CIK", "value": "0000320193"}],
                },
                "object": {
                    "id": uuid4(),
                    "name": "Filing 2",
                    "kind": "work",
                    "context": "10-K",
                    "identifiers": [],
                },
            },
        ]
        suggestions = identity.suggest_merges(findings)
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["namespace"], "SEC_CIK")
        self.assertEqual(suggestions[0]["identifier"], "0000320193")

    def test_registry_replay_preserves_paths_decimals_and_complete_records(self):
        url = "https://api.gleif.org/api/v1/lei-records"
        raw = b'{"data":{"field.with.dot":9007199254740991.12345678}}'
        data = connectors.parse_registry_json(raw)
        _, text, count = connectors.format_registry_json("gleif_lei", url, data)
        self.assertIn('$.data["field.with.dot"] = 9007199254740991.12345678', text)
        self.assertEqual(count, 1)
        records = {"data": [{"id": i} for i in range(810)]}
        _, text, count = connectors.format_registry_json("gleif_lei", url, records)
        self.assertIn("$.data[809].id = 809", text)
        self.assertEqual(count, 810)
        _, legacy, _ = connectors.format_registry_json(
            "gleif_lei", url, records, version="asterism-registry-json-v1"
        )
        self.assertNotIn("$.data[25].id", legacy)
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            connectors.parse_registry_json(b'{"data":{"id":1,"id":2}}')
        with self.assertRaises(capture_module.CaptureGap) as err:
            connectors.format_registry_json(
                "gleif_lei",
                url,
                {"data": {"id": "x" * (capture_module.MAX_TEXT_BYTES + 1000)}},
            )
        self.assertEqual(err.exception.code, "source_too_large")

    def test_undated_pdf_and_registry_follow_strict_dates_policy(self):
        stream = b"BT /F1 10 Tf 20 750 Td (Public Clinical Safety Label 2025) Tj ET"
        dated_pdf = _pdf_document(
            [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                f"<< /Length {len(stream)} >>\nstream\n".encode()
                + stream
                + b"\nendstream",
                b"<< /CreationDate (D:20250115093000Z) >>",
            ]
        )
        scope = Scope(
            goal="Review public regulatory label",
            questions=["What safety observations were documented?"],
            queries=["regulatory safety label"],
            date_from=date(2025, 1, 1),
        )
        reply = capture_module._Reply(
            200, (("Content-Type", "application/pdf"),), dated_pdf
        )
        with (
            patch.object(capture_module, "_dns_records", return_value=[dns_record()]),
            patch.object(capture_module, "_request", return_value=reply),
        ):
            url = "https://accessdata.fda.gov/docs/label/2025/study-label.pdf"
            # Default strict_dates=False keeps undated PDFs without fabricating a publication date.
            page = capture_module.capture(url, scope)
            self.assertIsNone(page.published_on)
            self.assertIn("Public Clinical Safety Label 2025", page.text)
            # Explicit strict_dates=True rejects PDFs whose creation timestamp is not a publication date.
            with self.assertRaises(capture_module.CaptureGap) as gap:
                capture_module.capture(url, scope.model_copy(update={"strict_dates": True}))
            self.assertEqual(gap.exception.code, "date_unknown")

        # Strict date mode rejects undated registry endpoints before making an HTTP request.
        reg_scope = Scope(
            goal="Verify registry identity",
            questions=["What is the LEI?"],
            queries=["LEI"],
            domains=["api.gleif.org"],
            date_from=date(2025, 1, 1),
            strict_dates=True,
        )
        with (
            patch.object(capture_module, "_request") as request,
            self.assertRaises(capture_module.CaptureGap) as err,
        ):
            capture_module.capture("https://api.gleif.org/api/v1/lei-records", reg_scope)
        self.assertEqual(err.exception.code, "date_unknown")
        request.assert_not_called()

    def test_primary_lead_ranking(self):
        raw_leads = [
            "https://www.reddit.com/r/science/comments/study",
            "https://www.healthline.com/health/study-summary",
            "https://pmc.ncbi.nlm.nih.gov/articles/PMC123456/",
            "https://clinicaltrials.gov/study/NCT00000001",
            "https://accessdata.fda.gov/docs/label/2025/study-label.pdf",
        ]
        ranked = _rank_leads(
            raw_leads,
            Scope(
                goal="Clinical study safety findings",
                questions=["What adverse events were reported?"],
                queries=["clinical trial safety outcomes"],
            ),
        )
        self.assertEqual(
            ranked[:3],
            [
                "https://accessdata.fda.gov/docs/label/2025/study-label.pdf",
                "https://pmc.ncbi.nlm.nih.gov/articles/PMC123456/",
                "https://clinicaltrials.gov/study/NCT00000001",
            ],
        )
        self.assertEqual(
            ranked[3:],
            [
                "https://www.reddit.com/r/science/comments/study",
                "https://www.healthline.com/health/study-summary",
            ],
        )

    def test_each_redirect_requires_remaining_http_budget_before_it_runs(self):
        for url in ("https://api.gleif.org/api/v1/lei-records", "https://news.example.org/report"):
            with self.subTest(url=url):
                scope = Scope(goal="Read a source", questions=["Which issuer?"], queries=["issuer"])
                reservation = Mock(side_effect=[None, capture_module.CaptureGap("budget", "Budget reached")])
                redirect = capture_module._Reply(302, (("Location", "/new-location"),), b"")
                with (
                    patch.object(capture_module, "_dns_records", return_value=[dns_record()]),
                    patch.object(capture_module, "_request", return_value=redirect) as request,
                    self.assertRaises(capture_module.CaptureGap) as err,
                ):
                    capture_module.capture(url, scope, before_request=reservation)
                self.assertEqual(err.exception.code, "budget")
                self.assertEqual(reservation.call_count, 2)
                request.assert_called_once()

    def test_source_strategy_selects_public_records_by_question(self):
        disclosures = playbooks.select_source_strategy(
            "What holdings did Director Jane Doe report in her annual financial disclosure, and what is her reported income?",
            ["disclosure", "register of interests"],
        )
        self.assertIn("public_disclosures", disclosures["strategies"])
        self.assertTrue(
            any("disclosure" in item.lower() for item in disclosures["recommended_source_types"])
        )

        funding = playbooks.select_source_strategy(
            "Which donor agency funded the infrastructure grant and what disbursements reached the recipient?",
            ["bilateral", "procurement contract"],
        )
        self.assertIn("public_funding", funding["strategies"])
        self.assertTrue(
            any("disbursement" in item.lower() for item in funding["evidence_rules"])
        )

        corporate = playbooks.select_source_strategy(
            "Who is the ultimate parent company of Acme Holdings Inc according to SEC filings and GLEIF?"
        )
        self.assertIn("corporate_ownership", corporate["strategies"])
        self.assertEqual(corporate["qualified_connectors"], ["sec_edgar", "gleif_lei"])

        general = playbooks.select_source_strategy("When did the public library open?")
        self.assertEqual(general["strategies"], ["general_web"])

    def test_sandboxed_pdf_capture_preserves_page_anchors_and_original_digest(self):
        pdf_bytes = make_test_pdf(
            [
                "Annual Financial Disclosure 2025\nHolding: Horizon Grid Bonds $100,001 - $250,000",
                "Page Two Footnote\nCampaign receipts belong to Friends of Jane Doe PAC.",
            ]
        )
        extracted = extract_pdf_sandboxed(pdf_bytes)
        self.assertEqual(extracted.pages_reviewed, 2)
        self.assertEqual(extracted.captured_pages, (1, 2))
        self.assertIn("[Page 1]", extracted.text)
        self.assertIn("Horizon Grid Bonds $100,001 - $250,000", extracted.text)
        self.assertIn("[Page 2]", extracted.text)
        self.assertIn("Friends of Jane Doe PAC", extracted.text)

        scope = Scope(
            goal="Inspect official financial disclosure PDF",
            questions=["What holdings did Jane Doe disclose?"],
            queries=["Jane Doe financial disclosure PDF"],
            domains=["ethics.example.org"],
        )
        reply = capture_module._Reply(
            200, (("Content-Type", "application/pdf"),), pdf_bytes
        )
        with (
            patch.object(capture_module, "_dns_records", return_value=[dns_record()]),
            patch.object(capture_module, "_request", return_value=reply),
        ):
            page = capture_module.capture(
                "https://ethics.example.org/filings/doe-2025.pdf", scope
            )
        self.assertEqual(page.content_type, "text/plain")
        self.assertEqual(page.raw_bytes, pdf_bytes)
        self.assertEqual(
            page.pdf_evidence["original_sha256"], sha256(pdf_bytes).hexdigest()
        )
        self.assertEqual(page.pdf_evidence["captured_pages"], [1, 2])
        self.assertIn("[Page 1]", page.text)

    def test_structured_registry_connectors_enforce_hosts_and_preserve_field_paths(self):
        gleif_payload = json.dumps(
            {
                "data": [
                    {
                        "id": "5493001KJTIIGC8Y1R12",
                        "attributes": {
                            "entity": {
                                "legalName": {"name": "Northland Holdings Ltd"},
                                "jurisdiction": "GB",
                            }
                        },
                    }
                ]
            }
        ).encode("utf-8")
        scope = Scope(
            goal="Verify corporate legal entity identity in GLEIF",
            questions=["What is Northland Holdings Ltd's LEI?"],
            queries=["Northland Holdings Ltd LEI"],
            domains=["api.gleif.org"],
        )
        reply = capture_module._Reply(
            200, (("Content-Type", "application/vnd.api+json"),), gleif_payload
        )
        with (
            patch.object(capture_module, "_dns_records", return_value=[dns_record()]),
            patch.object(capture_module, "_request", return_value=reply),
        ):
            page = capture_module.capture(
                "https://api.gleif.org/api/v1/lei-records?filter%5Bentity.legalName%5D=Northland",
                scope,
            )
        self.assertEqual(page.content_type, "text/plain")
        self.assertIn(
            '$.data[0].attributes.entity.legalName.name = "Northland Holdings Ltd"',
            page.text,
        )
        self.assertEqual(page.registry_evidence["connector"], "gleif_lei")
        self.assertEqual(
            page.registry_evidence["original_sha256"],
            sha256(gleif_payload).hexdigest(),
        )

        # Redirect to non-registry host must fail closed.
        redirect = capture_module._Reply(
            302, (("Location", "https://evil.example.org/payload.json"),), b""
        )
        with (
            patch.object(capture_module, "_dns_records", return_value=[dns_record()]),
            patch.object(capture_module, "_request", return_value=redirect),
        ):
            with self.assertRaises(capture_module.CaptureGap) as err:
                connectors.fetch_registry(
                    "https://api.gleif.org/api/v1/lei-records",
                    Scope(
                        goal="Verify LEI",
                        questions=["LEI?"],
                        queries=["LEI"],
                    ),
                )
            self.assertEqual(err.exception.code, "out_of_scope")


class Release2And3IntegrationTests(unittest.TestCase):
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

    def test_release_2_public_disclosures_pdf_shared_origins_and_identifier_merges(self):
        """Audit public financial disclosures with PDF capture, shared origins, committee separation, and ID merges."""
        pdf_bytes = make_test_pdf(
            [
                "Public Financial Disclosure Form 2025 for Director Jane Doe (ID OFF-8841)\n"
                "Disclosed Holding: Horizon Grid Bonds value range $100,001 - $250,000 for 2025.",
                "Committee Filing Summary 2025\n"
                "Friends of Jane Doe PAC received $500,000 in 2025 committee contributions.",
            ]
        )
        pdf_url = "https://ethics.example.org/filings/jane-doe-2025.pdf"
        article_1 = "https://press-a.example.org/jane-doe-bonds"
        article_2 = "https://press-b.example.org/jane-doe-bonds"
        article_3 = "https://press-c.example.org/jane-doe-bonds"

        extracted_pdf = extract_pdf_sandboxed(pdf_bytes)
        art_text_1 = (
            "Press A reports citing Public Financial Disclosure Form 2025: Dir. Jane Doe (OFF-8841) disclosed Horizon Grid Bonds "
            "valued at $100,001 - $250,000 in 2025."
        )
        art_text_2 = (
            "Press B reports citing Public Financial Disclosure Form 2025: Jane Doe held Horizon Grid Bonds "
            "in the $100,001 - $250,000 range for 2025."
        )
        art_text_3 = (
            "Press C reports citing Public Financial Disclosure Form 2025: Jane Doe disclosed Horizon Grid Bonds "
            "valued at $100,001 - $250,000 in 2025."
        )

        class DisclosureProviders:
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
                return [pdf_url, article_1, article_2, article_3], {"search_calls": 1}

            def complete(self, provider, instruction, data, schema):
                if schema is Extraction:
                    url = data["source_url"]
                    text = data["source_text"]
                    if url == pdf_url:
                        holding_line = "Disclosed Holding: Horizon Grid Bonds value range $100,001 - $250,000 for 2025."
                        pac_line = "Friends of Jane Doe PAC received $500,000 in 2025 committee contributions."
                        return Extraction.model_validate(
                            {
                                "claims": [
                                    # Valid disclosed holding (range)
                                    {
                                        "subject": {
                                            "name": "Director Jane Doe",
                                            "kind": "person",
                                            "context": "public official",
                                            "identifiers": [
                                                {"namespace": "OFFICIAL_ID", "value": "OFF-8841"}
                                            ],
                                        },
                                        "relationship": "disclosed holding in",
                                        "object": {
                                            "name": "Horizon Grid Bonds",
                                            "kind": "other",
                                            "context": "bond holding",
                                        },
                                        "statement": "Director Jane Doe disclosed a holding in Horizon Grid Bonds valued at $100,001 - $250,000 for 2025.",
                                        "attribution": "Public Financial Disclosure Form 2025",
                                        "qualifiers": [{"name": "period", "value": "2025"}],
                                        "excerpt": holding_line,
                                        "spans": [
                                            {"role": "primary", "quotation": holding_line},
                                            {"role": "entity", "quotation": "Public Financial Disclosure Form 2025 for Director Jane Doe (ID OFF-8841)"},
                                        ],
                                        "financial": {
                                            "amount_original": "$100,001 - $250,000",
                                            "currency": "USD",
                                            "scale": "unit",
                                            "amount_kind": "range",
                                            "event_state": "disclosed",
                                            "period": "2025",
                                            "unit_label": "USD",
                                            "record_type": "disclosed_holding",
                                            "owner_or_recipient": "Director Jane Doe",
                                        },
                                        "underlying_origin": "Public Financial Disclosure Form 2025",
                                    },
                                    # Valid committee receipt (attributed to PAC, not personal income)
                                    {
                                        "subject": {
                                            "name": "Friends of Jane Doe PAC",
                                            "kind": "organization",
                                            "context": "committee",
                                        },
                                        "relationship": "received committee contributions for",
                                        "object": {
                                            "name": "2025 Filing Cycle",
                                            "kind": "event",
                                            "context": "reporting cycle",
                                        },
                                        "statement": "Friends of Jane Doe PAC received $500,000 in 2025 committee contributions.",
                                        "attribution": "Committee Filing Summary 2025",
                                        "qualifiers": [{"name": "period", "value": "2025"}],
                                        "excerpt": pac_line,
                                        "spans": [
                                            {"role": "primary", "quotation": pac_line},
                                            {"role": "entity", "quotation": "Committee Filing Summary 2025"},
                                        ],
                                        "financial": {
                                            "amount_original": "$500,000",
                                            "currency": "USD",
                                            "scale": "unit",
                                            "amount_kind": "exact",
                                            "event_state": "completed",
                                            "period": "2025",
                                            "unit_label": "USD",
                                            "record_type": "committee_receipt",
                                            "owner_or_recipient": "Friends of Jane Doe PAC",
                                        },
                                        "underlying_origin": "Committee Filing Summary 2025",
                                    },
                                    # Negative 1: Exact net worth claimed from disclosure range -> must fail
                                    {
                                        "subject": {
                                            "name": "Director Jane Doe",
                                            "kind": "person",
                                            "context": "public official",
                                        },
                                        "relationship": "has net worth of",
                                        "object": {
                                            "name": "Personal Net Worth",
                                            "kind": "concept",
                                            "context": "wealth",
                                        },
                                        "statement": "Director Jane Doe has an exact personal net worth of $250,000 in 2025.",
                                        "attribution": "Public Financial Disclosure Form 2025",
                                        "qualifiers": [],
                                        "excerpt": holding_line,
                                        "spans": [{"role": "primary", "quotation": holding_line}],
                                        "financial": {
                                            "amount_original": "$250,000",
                                            "currency": "USD",
                                            "scale": "unit",
                                            "amount_kind": "exact",
                                            "event_state": "disclosed",
                                            "period": "2025",
                                            "unit_label": "USD",
                                            "record_type": "net_worth_estimate",
                                        },
                                    },
                                    # Negative 2: Committee receipts misclassified as personal reported income -> must fail
                                    {
                                        "subject": {
                                            "name": "Director Jane Doe",
                                            "kind": "person",
                                            "context": "public official",
                                        },
                                        "relationship": "earned personal income",
                                        "object": {
                                            "name": "2025 Income",
                                            "kind": "concept",
                                            "context": "income",
                                        },
                                        "statement": "Director Jane Doe earned $500,000 personal income from Friends of Jane Doe PAC in 2025.",
                                        "attribution": "Committee Filing Summary 2025",
                                        "qualifiers": [],
                                        "excerpt": pac_line,
                                        "spans": [{"role": "primary", "quotation": pac_line}],
                                        "financial": {
                                            "amount_original": "$500,000",
                                            "currency": "USD",
                                            "scale": "unit",
                                            "amount_kind": "exact",
                                            "event_state": "completed",
                                            "period": "2025",
                                            "unit_label": "USD",
                                            "record_type": "reported_income",
                                        },
                                    },
                                ]
                            }
                        ), {"output_tokens": 90}

                    # Articles 1-3 all cite the exact same Public Financial Disclosure Form 2025 filing;
                    # article 1 uses alias "Dir. Jane Doe" with same OFFICIAL_ID -> triggers merge suggestion.
                    subj_name = "Dir. Jane Doe" if url == article_1 else "Director Jane Doe"
                    return Extraction.model_validate(
                        {
                            "claims": [
                                {
                                    "subject": {
                                        "name": subj_name,
                                        "kind": "person",
                                        "context": "public official",
                                        "identifiers": [
                                            {"namespace": "OFFICIAL_ID", "value": "OFF-8841"}
                                        ],
                                    },
                                    "relationship": "disclosed holding in",
                                    "object": {
                                        "name": "Horizon Grid Bonds",
                                        "kind": "other",
                                        "context": "bond holding",
                                    },
                                    "statement": f"{subj_name} disclosed Horizon Grid Bonds ($100,001 - $250,000) in 2025.",
                                    "attribution": url,
                                    "qualifiers": [{"name": "period", "value": "2025"}],
                                    "excerpt": text,
                                    "spans": [{"role": "primary", "quotation": text}],
                                    "financial": {
                                        "amount_original": "$100,001 - $250,000",
                                        "currency": "USD",
                                        "scale": "unit",
                                        "amount_kind": "range",
                                        "event_state": "disclosed",
                                        "period": "2025",
                                        "unit_label": "USD",
                                        "record_type": "disclosed_holding",
                                    },
                                    "underlying_origin": "Public Financial Disclosure Form 2025",
                                }
                            ]
                        }
                    ), {"output_tokens": 40}

                if schema is Verdict:
                    return Verdict(
                        status="supported", reason="Model verified before deterministic check"
                    ), {"output_tokens": 10}
                raise AssertionError(f"Unexpected schema {schema}")

        def capture_sources(url, scope):
            if url == pdf_url:
                return CapturedPage(
                    url=url,
                    title="jane-doe-2025.pdf",
                    text=extracted_pdf.text,
                    published_on=None,
                    content_type="text/plain",
                    retrieved_at=datetime.now(UTC),
                    digest=sha256(extracted_pdf.text.encode()).hexdigest(),
                    raw_bytes=pdf_bytes,
                    pdf_evidence={
                        "original_sha256": sha256(pdf_bytes).hexdigest(),
                        "original_bytes": len(pdf_bytes),
                        "original_content_type": "application/pdf",
                        "pages_reviewed": extracted_pdf.pages_reviewed,
                        "captured_pages": list(extracted_pdf.captured_pages),
                        "pages_with_operator_name": [],
                        "extractor": extracted_pdf.extractor,
                        "text_scope": extracted_pdf.text_scope,
                    },
                )
            text = {article_1: art_text_1, article_2: art_text_2, article_3: art_text_3}[url]
            return CapturedPage(
                url=url,
                title=url,
                text=text,
                published_on=date(2025, 6, 1),
                content_type="text/html",
                retrieved_at=datetime.now(UTC),
                digest=sha256(text.encode()).hexdigest(),
            )

        with tempfile.TemporaryDirectory(prefix="asterism-r2-disclosure-") as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "artifacts")
            restored_artifacts = ArtifactStore(root / "restored")
            owner = f"r2-disclosure-{uuid4()}"
            providers = DisclosureProviders()
            client = workspace_client(
                app_for(self.dsn, artifacts, owner, providers),
                base_url="http://127.0.0.1:8765",
            )
            project_id = UUID(
                client.post(
                    "/api/live/investigations",
                    json={
                        "title": "Jane Doe Disclosures",
                        "question": "What holdings and committee receipts were disclosed for Jane Doe in 2025?",
                    },
                ).json()["id"]
            )
            base = f"/api/live/{project_id}"
            client.post(
                f"{base}/runs",
                json={
                    "scope": {
                        "goal": "Audit 2025 holdings and committee receipts for Jane Doe",
                        "questions": [
                            "What holdings did Jane Doe disclose for 2025?",
                            "What committee receipts were reported?",
                        ],
                        "queries": ["Jane Doe 2025 financial disclosure"],
                    },
                    "roles": {
                        "planning": "openai",
                        "discovery": "openai",
                        "extraction": "openai",
                        "verification": "openai",
                    },
                    "request_id": str(uuid4()),
                    "workers": 2,
                    "question": "What holdings and committee receipts were disclosed for Jane Doe in 2025?",
                },
            )
            work(
                self.dsn,
                artifacts,
                owner,
                providers,
                once=True,
                capture_page=capture_sources,
            )

            ws = client.get(f"{base}/workspace").json()
            by_stmt = {row["statement"]: row for row in ws["review"]}
            # Both negative cases (exact net worth from range, committee receipts as personal income) failed verification!
            self.assertEqual(
                by_stmt[
                    "Director Jane Doe has an exact personal net worth of $250,000 in 2025."
                ]["status"],
                "unsupported",
            )
            self.assertEqual(
                by_stmt[
                    "Director Jane Doe earned $500,000 personal income from Friends of Jane Doe PAC in 2025."
                ]["status"],
                "unsupported",
            )
            # Approve all pending supported findings (PDF holding, committee receipt, and 3 press reports).
            for row in ws["review"]:
                if row["status"] == "pending":
                    res = client.post(
                        f"{base}/review/{row['id']}",
                        json={"decision": "approve", "reason": "Verified primary and press citations"},
                    )
                    self.assertEqual(res.status_code, 200, res.text)

            ws = client.get(f"{base}/workspace").json()
            # Identifier-backed merge suggestion surfaced for "Dir. Jane Doe" <-> "Director Jane Doe"
            article_b = next(f for f in ws["board"]["findings"] if f["source_url"] == article_2)
            self.assertFalse(article_b["subject"]["identifiers"])
            self.assertEqual(len(ws["suggested_merges"]), 1)
            suggestion = ws["suggested_merges"][0]
            self.assertEqual(suggestion["namespace"], "OFFICIAL_ID")
            self.assertEqual(suggestion["identifier"], "OFF-8841")
            merge_resp = client.post(
                f"{base}/merges",
                json={
                    "source_id": suggestion["source"]["id"],
                    "target_id": suggestion["target"]["id"],
                    "reason": suggestion["reason"],
                },
            )
            self.assertEqual(merge_resp.status_code, 201, merge_resp.text)

            ws_merged = client.get(f"{base}/workspace").json()
            self.assertEqual(ws_merged["suggested_merges"], [])
            holdings = [
                f
                for f in ws_merged["board"]["findings"]
                if f.get("record_type") == "disclosed_holding"
            ]
            # 1 PDF filing + 3 articles quoting the exact same disclosure -> 1 independent origin, 4 reports!
            self.assertEqual(len(holdings), 4)
            for item in holdings:
                self.assertEqual(item["underlying_origin"], "Public Financial Disclosure Form 2025")
                self.assertEqual(item["independent_origin_count"], 1)
                self.assertEqual(item["origin_report_count"], 4)
                evidence = client.get(item["evidence_path"]).json()
                self.assertEqual(evidence["origin_report_count"], item["origin_report_count"])
                self.assertEqual(evidence["independent_origin_count"], item["independent_origin_count"])

            # Backup & restore preserves original PDF bytes + multi-span + merge!
            bundle_path = root / "disclosure-pdf.json"
            with connect(self.dsn) as conn:
                export_bundle(conn, artifacts, owner, project_id, bundle_path)
            with connect(self.restore_dsn) as conn:
                import_bundle(conn, restored_artifacts, owner, bundle_path)
                self.assertEqual(
                    restored_artifacts.read(sha256(pdf_bytes).hexdigest()), pdf_bytes
                )

    def test_release_2_and_3_public_funding_conflicts_registry_approved_follow_up_and_v9_bundle(self):
        """Test institutional funding, contract approval vs delivery, registry capture, approval-gated follow-up, and v9/v10 bundles."""
        page_url = "https://aid.example.org/2025-brief"
        registry_url = "https://api.gleif.org/api/v1/lei-records?filter%5Bentity.legalName%5D=Westland"
        followup_query = "Westland Treasury actual 2025 grant disbursement"
        followup_url = "https://treasury.example.org/disbursements-2025"

        brief_text = (
            "Westland Infrastructure Agency approved a proposed equipment contract worth $400 million for Southland Grid in 2025; "
            "approval does not mean a contract has been concluded or delivered.\n"
            "Source A reports Westland disbursed $80 million in development aid to Southland Grid in 2025.\n"
            "Source B reports Westland disbursed $95 million in development aid to Southland Grid in 2025."
        )
        registry_json = json.dumps(
            {
                "data": [
                    {
                        "id": "549300WESTLAND000012",
                        "attributes": {
                            "entity": {"legalName": {"name": "Westland Export Credit Agency"}}
                        },
                    }
                ]
            }
        ).encode("utf-8")
        _, registry_text, _ = connectors.format_registry_json(
            "gleif_lei", registry_url, json.loads(registry_json)
        )
        followup_text = "Westland Treasury confirmed $80 million was actually disbursed to Southland Grid in 2025."

        search_log = []

        class FundingProviders:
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
                search_log.append(query)
                if query == followup_query:
                    return [followup_url], {"search_calls": 1}
                return [page_url, registry_url], {"search_calls": 1}

            def complete(self, provider, instruction, data, schema):
                if schema is Scope:
                    assert "public_funding" in data["source_strategy"]["strategies"]
                    return Scope(
                        goal="Determine Westland infrastructure grants and equipment contracts for Southland Grid in 2025",
                        questions=[
                            "What development aid did Westland disburse to Southland Grid in 2025?",
                            "Were approved equipment contracts delivered to Southland Grid in 2025?",
                        ],
                        queries=["Westland development aid and contracts for Southland Grid 2025"],
                    ), {"input_tokens": 42}
                if schema is Extraction:
                    url = data["source_url"]
                    if url == page_url:
                        contract_line = (
                            "Westland Infrastructure Agency approved a proposed equipment contract worth $400 million for Southland Grid in 2025; "
                            "approval does not mean a contract has been concluded or delivered."
                        )
                        disb_a = "Source A reports Westland disbursed $80 million in development aid to Southland Grid in 2025."
                        disb_b = "Source B reports Westland disbursed $95 million in development aid to Southland Grid in 2025."
                        return Extraction.model_validate(
                            {
                                "claims": [
                                    # Valid contract approval
                                    {
                                        "subject": {"name": "Westland Infrastructure Agency", "kind": "organization", "context": "funding agency"},
                                        "relationship": "approved equipment contract for",
                                        "object": {"name": "Southland Grid", "kind": "organization", "context": "recipient utility"},
                                        "statement": "Westland Infrastructure Agency approved a proposed $400 million equipment contract for Southland Grid in 2025.",
                                        "attribution": "Aid Brief 2025",
                                        "qualifiers": [],
                                        "excerpt": contract_line,
                                        "spans": [{"role": "primary", "quotation": contract_line}],
                                        "financial": {
                                            "amount_original": "$400 million",
                                            "currency": "USD",
                                            "scale": "million",
                                            "amount_kind": "upper_bound",
                                            "event_state": "authorized",
                                            "period": "2025",
                                            "unit_label": "USD million",
                                            "record_type": "contract_approval",
                                            "valuation_basis": "authorized ceiling",
                                            "period_basis": "annual",
                                        },
                                        "underlying_origin": "Procurement Notice 25-01",
                                    },
                                    # Negative: claims delivery when source only records approved contract!
                                    {
                                        "subject": {"name": "Westland Infrastructure Agency", "kind": "organization", "context": "funding agency"},
                                        "relationship": "delivered equipment to",
                                        "object": {"name": "Southland Grid", "kind": "organization", "context": "recipient utility"},
                                        "statement": "Westland Infrastructure Agency delivered $400 million in grid equipment to Southland Grid in 2025.",
                                        "attribution": "Aid Brief 2025",
                                        "qualifiers": [],
                                        "excerpt": contract_line,
                                        "spans": [{"role": "primary", "quotation": contract_line}],
                                        "financial": {
                                            "amount_original": "$400 million",
                                            "currency": "USD",
                                            "scale": "million",
                                            "amount_kind": "exact",
                                            "event_state": "delivered",
                                            "period": "2025",
                                            "unit_label": "USD million",
                                            "record_type": "contract_delivery",
                                        },
                                    },
                                    # Conflicting disbursement A ($80M) vs B ($95M)
                                    {
                                        "subject": {"name": "Westland", "kind": "place", "context": "donor"},
                                        "relationship": "disbursed development aid to",
                                        "object": {"name": "Southland Grid", "kind": "organization", "context": "recipient utility"},
                                        "statement": "Westland disbursed $80 million in development aid to Southland Grid in 2025 (Source A).",
                                        "attribution": "Source A",
                                        "qualifiers": [],
                                        "excerpt": disb_a,
                                        "spans": [{"role": "primary", "quotation": disb_a}],
                                        "financial": {
                                            "amount_original": "$80 million",
                                            "currency": "USD",
                                            "scale": "million",
                                            "amount_kind": "exact",
                                            "event_state": "disbursed",
                                            "period": "2025",
                                            "unit_label": "USD million",
                                            "record_type": "aid_disbursement",
                                        },
                                        "underlying_origin": "Ministry Report A",
                                    },
                                    {
                                        "subject": {"name": "Westland", "kind": "place", "context": "donor"},
                                        "relationship": "disbursed development aid to",
                                        "object": {"name": "Southland Grid", "kind": "organization", "context": "recipient utility"},
                                        "statement": "Westland disbursed $95 million in development aid to Southland Grid in 2025 (Source B).",
                                        "attribution": "Source B",
                                        "qualifiers": [],
                                        "excerpt": disb_b,
                                        "spans": [{"role": "primary", "quotation": disb_b}],
                                        "financial": {
                                            "amount_original": "$95 million",
                                            "currency": "USD",
                                            "scale": "million",
                                            "amount_kind": "exact",
                                            "event_state": "disbursed",
                                            "period": "2025",
                                            "unit_label": "USD million",
                                            "record_type": "aid_disbursement",
                                        },
                                        "underlying_origin": "Multilateral Tracker B",
                                    },
                                ]
                            }
                        ), {"output_tokens": 110}
                    if url == registry_url:
                        line = '$.data[0].attributes.entity.legalName.name = "Westland Export Credit Agency"'
                        return Extraction.model_validate(
                            {
                                "claims": [
                                    {
                                        "subject": {
                                            "name": "Westland Export Credit Agency",
                                            "kind": "organization",
                                            "context": "export credit agency",
                                            "identifiers": [
                                                {"namespace": "LEI", "value": "549300WESTLAND000012"}
                                            ],
                                        },
                                        "relationship": "registered in",
                                        "object": {
                                            "name": "GLEIF Global LEI Index",
                                            "kind": "organization",
                                            "context": "public registry",
                                        },
                                        "statement": "Westland Export Credit Agency is registered in the GLEIF Global LEI Index.",
                                        "attribution": "GLEIF API",
                                        "qualifiers": [],
                                        "excerpt": line,
                                        "spans": [{"role": "primary", "quotation": line}],
                                    }
                                ]
                            }
                        ), {"output_tokens": 30}
                    return Extraction.model_validate(
                        {
                            "claims": [
                                {
                                    "subject": {"name": "Westland", "kind": "place", "context": "donor"},
                                    "relationship": "disbursed development aid to",
                                    "object": {"name": "Southland Grid", "kind": "organization", "context": "recipient utility"},
                                    "statement": "Westland Treasury confirmed $80 million was actually disbursed to Southland Grid in 2025.",
                                    "attribution": "Westland Treasury",
                                    "qualifiers": [],
                                    "excerpt": followup_text,
                                    "spans": [{"role": "primary", "quotation": followup_text}],
                                    "financial": {
                                        "amount_original": "$80 million",
                                        "currency": "USD",
                                        "scale": "million",
                                        "amount_kind": "exact",
                                        "event_state": "disbursed",
                                        "period": "2025",
                                        "unit_label": "USD million",
                                        "record_type": "aid_disbursement",
                                    },
                                    "underlying_origin": "Westland Treasury Ledger 2025",
                                }
                            ]
                        }
                    ), {"output_tokens": 35}

                if schema is Verdict:
                    return Verdict(
                        status="supported", reason="Model verified before deterministic check",
                        answered_question_ids=(
                            [data["questions"][0]["id"]]
                            if "disbursed" in data["candidate"]["statement"] else []
                        ),
                    ), {"output_tokens": 12}

                if schema is ReassessmentPlan:
                    qid = data["questions"][0]["id"]
                    snap_id = data["captured_sources"][0]["snapshot_id"]
                    return ReassessmentPlan.model_validate(
                        {
                            "stop_reason": "Need official treasury ledger to reconcile conflicting disbursement amounts.",
                            "proposals": [
                                {
                                    "question_id": qid,
                                    "source_snapshot_id": snap_id,
                                    "kind": "query",
                                    "target": followup_query,
                                    "rationale": "Reconcile $80M vs $95M development disbursements using official treasury records.",
                                    "domains": ["treasury.example.org"],
                                    "max_calls": 4,
                                }
                            ],
                        }
                    ), {"output_tokens": 45}
                raise AssertionError(f"Unexpected schema {schema}")

        def capture_sources(url, scope):
            if url == page_url:
                return CapturedPage(
                    url=url,
                    title="Development Aid Brief 2025",
                    text=brief_text,
                    published_on=date(2025, 9, 1),
                    content_type="text/html",
                    retrieved_at=datetime.now(UTC),
                    digest=sha256(brief_text.encode()).hexdigest(),
                )
            if url == registry_url:
                return CapturedPage(
                    url=url,
                    title="GLEIF LEI Registry Record",
                    text=registry_text,
                    published_on=None,
                    content_type="text/plain",
                    retrieved_at=datetime.now(UTC),
                    digest=sha256(registry_text.encode()).hexdigest(),
                    raw_bytes=registry_json,
                    registry_evidence={
                        "connector": "gleif_lei",
                        "original_sha256": sha256(registry_json).hexdigest(),
                        "original_bytes": len(registry_json),
                        "original_content_type": "application/vnd.api+json",
                        "extractor": connectors.REGISTRY_EXTRACTOR_VERSION,
                        "record_count": 1,
                    },
                )
            return CapturedPage(
                url=url,
                title="Westland Treasury Disbursements 2025",
                text=followup_text,
                published_on=date(2025, 10, 1),
                content_type="text/html",
                retrieved_at=datetime.now(UTC),
                digest=sha256(followup_text.encode()).hexdigest(),
            )

        with tempfile.TemporaryDirectory(prefix="asterism-r3-funding-") as directory:
            root = Path(directory)
            artifacts = ArtifactStore(root / "artifacts")
            restored_artifacts = ArtifactStore(root / "restored")
            owner = f"r3-funding-{uuid4()}"
            providers = FundingProviders()
            client = workspace_client(
                app_for(self.dsn, artifacts, owner, providers),
                base_url="http://127.0.0.1:8765",
            )
            project_id = UUID(
                client.post(
                    "/api/live/investigations",
                    json={
                        "title": "Westland Infrastructure Funding",
                        "question": "What development aid and equipment contracts reached Southland Grid in 2025?",
                    },
                ).json()["id"]
            )
            base = f"/api/live/{project_id}"

            # Preview records separate planning usage + returns source_strategy.
            preview = client.post(
                f"{base}/preview",
                json={
                    "question": "What development aid and equipment contracts reached Southland Grid in 2025?",
                    "keywords": ["Westland", "Southland Grid", "procurement contract"],
                    "provider": "openai",
                },
            )
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertIn("public_funding", preview.json()["source_strategy"]["strategies"])

            # Approve Run 1 with propose_follow_ups=True.
            run1_resp = client.post(
                f"{base}/runs",
                json={
                    "scope": preview.json()["scope"],
                    "roles": {
                        "planning": "openai",
                        "discovery": "openai",
                        "extraction": "openai",
                        "verification": "openai",
                    },
                    "request_id": str(uuid4()),
                    "workers": 3,
                    "max_calls": 12,
                    "max_network_requests": 10,
                    "propose_follow_ups": True,
                    "question": "What development aid and equipment contracts reached Southland Grid in 2025?",
                },
            )
            self.assertEqual(run1_resp.status_code, 202, run1_resp.text)
            work(
                self.dsn,
                artifacts,
                owner,
                providers,
                once=True,
                capture_page=capture_sources,
            )

            # Proposed follow-up MUST wait for approval — never auto-searched!
            self.assertEqual(search_log, ["Westland development aid and contracts for Southland Grid 2025"])
            ws = client.get(f"{base}/workspace").json()
            self.assertEqual(len(ws["preview_usage"]), 1)
            self.assertEqual(ws["runs"][0]["stop_code"], "follow_up_proposed")
            self.assertEqual(len(ws["follow_ups"]), 1)
            proposal = ws["follow_ups"][0]
            self.assertIsNone(proposal["decision"])
            self.assertEqual(proposal["target"], followup_query)

            # Delivery claim failed verification; approve all supported findings and verify conflict detection!
            by_stmt = {r["statement"]: r for r in ws["review"]}
            self.assertEqual(
                by_stmt[
                    "Westland Infrastructure Agency delivered $400 million in grid equipment to Southland Grid in 2025."
                ]["status"],
                "unsupported",
            )
            for row in ws["review"]:
                if row["status"] == "pending":
                    self.assertEqual(
                        client.post(
                            f"{base}/review/{row['id']}",
                            json={"decision": "approve", "reason": "Verified source"},
                        ).status_code,
                        200,
                    )

            ws_after = client.get(f"{base}/workspace").json()
            disbursements = [
                f
                for f in ws_after["board"]["findings"]
                if f.get("record_type") == "aid_disbursement"
            ]
            self.assertEqual(len(disbursements), 2)
            # Both conflicting amounts ($80M vs $95M) cross-reference each other & mark question disputed!
            self.assertEqual(len(disbursements[0]["conflict_claim_revision_ids"]), 1)
            self.assertEqual(len(disbursements[1]["conflict_claim_revision_ids"]), 1)
            self.assertEqual(ws_after["questions"][0]["status"], "disputed")
            self.assertEqual(ws_after["questions"][1]["status"], "unresolved")
            self.assertFalse(ws_after["questions"][1]["finding_ids"])

            # Now explicitly approve the proposed follow-up!
            approved_fu = client.post(
                f"{base}/follow-ups/{proposal['id']}/approve",
                json={
                    "request_id": str(uuid4()),
                    "reason": "Check official treasury disbursement ledger",
                    "workers": 1,
                    "max_calls": 5,
                },
            )
            self.assertEqual(approved_fu.status_code, 202, approved_fu.text)
            child_run_id = approved_fu.json()["run"]["id"]
            work(
                self.dsn,
                artifacts,
                owner,
                providers,
                once=True,
                capture_page=capture_sources,
            )
            self.assertEqual(
                search_log,
                ["Westland development aid and contracts for Southland Grid 2025", followup_query],
            )
            ws_final = client.get(f"{base}/workspace").json()
            self.assertEqual(ws_final["runs"][0]["id"], child_run_id)
            self.assertEqual(ws_final["runs"][0]["parent_run_id"], run1_resp.json()["id"])

            bundle_path = root / "deep.json"
            restored_bundle = root / "restored.json"
            with connect(self.dsn) as conn:
                export_bundle(conn, artifacts, owner, project_id, bundle_path)
            raw_bundle = json.loads(bundle_path.read_bytes())
            self.assertEqual(raw_bundle["manifest"]["version"], 10)
            self.assertEqual(
                len(raw_bundle["private_records"]["live_follow_up_proposal"]), 1
            )
            self.assertEqual(
                len(raw_bundle["private_records"]["live_follow_up_decision"]), 1
            )
            # The manifest authenticates bytes. Replay must also tie those bytes to the cited text.
            mismatched = deepcopy(raw_bundle)
            changed_record = registry_json.replace(b"Westland", b"Eastland")
            old_digest = sha256(registry_json).hexdigest()
            new_digest = sha256(changed_record).hexdigest()
            attachments = mismatched["artifacts"]
            del attachments[old_digest]
            attachments[new_digest] = base64.b64encode(changed_record).decode("ascii")
            mismatched["manifest"]["artifact_sha256"] = sorted(attachments)
            for task in mismatched["private_records"]["live_task"]:
                if original := (task.get("result") or {}).get("registry_evidence"):
                    original.update(
                        original_sha256=new_digest, original_bytes=len(changed_record)
                    )
            mismatched["manifest"]["records_sha256"] = bundle_module._digest(
                mismatched["private_records"]
            )
            mismatch_path = root / "wrong-record.json"
            mismatch_path.write_text(json.dumps(mismatched), encoding="utf-8")
            legacy = root / "v9.json"
            legacy.write_bytes(bundle_path.read_bytes())
            historical_archive(legacy, 9)
            missing_inputs = deepcopy(raw_bundle)
            reassessment = next(
                task
                for task in missing_inputs["private_records"]["live_task"]
                if task["kind"] == "reassessment"
                and task["result"]["source_snapshot_ids"]
            )
            reassessment["result"]["source_snapshot_ids"].pop()
            missing_inputs["manifest"]["records_sha256"] = bundle_module._digest(
                missing_inputs["private_records"]
            )
            missing_input_path = root / "incomplete-reassessment.json"
            missing_input_path.write_text(json.dumps(missing_inputs), encoding="utf-8")
            with (
                connect(self.restore_dsn) as conn,
                conn.transaction(force_rollback=True),
            ):
                with self.assertRaisesRegex(DomainError, "does not match its original"):
                    import_bundle(conn, restored_artifacts, owner, mismatch_path)
                with self.assertRaisesRegex(DomainError, "omits an available source"):
                    import_bundle(conn, restored_artifacts, owner, missing_input_path)
                import_bundle(conn, restored_artifacts, owner, legacy)
                copy = root / "v9-copy.json"
                export_bundle(conn, restored_artifacts, owner, project_id, copy)
                self.assertEqual(legacy.read_bytes(), copy.read_bytes())
            with connect(self.restore_dsn) as conn:
                import_bundle(conn, restored_artifacts, owner, bundle_path)
                self.assertEqual(
                    restored_artifacts.read(sha256(registry_json).hexdigest()),
                    registry_json,
                )
                export_bundle(
                    conn, restored_artifacts, owner, project_id, restored_bundle
                )
            self.assertEqual(restored_bundle.read_bytes(), bundle_path.read_bytes())

    def test_one_vs_three_workers_publish_the_same_evidence_after_capture_recovery(
        self,
    ):
        urls = [f"https://reports.example.org/item-{i}" for i in range(1, 4)]
        question = "Which projects did Donor Agency fund?"
        unanswered = "What were the award amounts?"

        class ParityProviders:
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
                pass

            def search(self, provider, query, scope):
                return urls * 2, {"search_calls": 1}

            def complete(self, provider, instruction, data, schema):
                if schema is Extraction:
                    url, text = data["source_url"], data["source_text"]
                    claim = {
                        "subject": {
                            "name": "Donor Agency",
                            "kind": "organization",
                            "context": "donor",
                        },
                        "relationship": "funded",
                        "object": {
                            "name": f"Project {url[-1]}",
                            "kind": "work",
                            "context": "project",
                        },
                        "statement": text,
                        "attribution": url,
                        "qualifiers": [],
                        "excerpt": text,
                        "spans": [{"role": "primary", "quotation": text}],
                    }
                    return Extraction(claims=[claim, claim]), {"output_tokens": 20}
                assert schema is Verdict
                return Verdict(
                    status="supported",
                    reason="Exact match",
                    answered_question_ids=[
                        q["id"] for q in data["questions"] if q["prompt"] == question
                    ],
                ), {"output_tokens": 10}

        def capture_item(url, scope):
            text = f"Donor Agency funded Project {url[-1]} in 2025."
            return CapturedPage(
                url=url,
                title=f"Item {url[-1]}",
                text=text,
                published_on=date(2025, 5, 1),
                content_type="text/plain",
                retrieved_at=datetime.now(UTC),
                digest=sha256(text.encode()).hexdigest(),
            )

        passages = {}
        with tempfile.TemporaryDirectory(prefix="asterism-r3-parity-") as directory:
            for scenario, workers in (("one", 1), ("three", 3), ("recovered", 3)):
                artifacts = ArtifactStore(Path(directory) / scenario)
                owner = f"parity-{scenario}-{uuid4()}"
                providers = ParityProviders()
                client = workspace_client(
                    app_for(self.dsn, artifacts, owner, providers),
                    base_url="http://127.0.0.1:8765",
                )
                project = client.post(
                    "/api/live/investigations",
                    json={"title": "Funding parity", "question": question},
                ).json()
                base = f"/api/live/{project['id']}"
                query = "Donor Agency funded projects"
                response = client.post(
                    f"{base}/runs",
                    json={
                        "scope": {
                            "goal": question,
                            "questions": [question, unanswered],
                            "queries": [query],
                            "query_questions": [
                                {"query": query, "questions": [question]}
                            ],
                        },
                        "roles": dict.fromkeys(
                            ("planning", "discovery", "extraction", "verification"),
                            "openai",
                        ),
                        "request_id": str(uuid4()),
                        "workers": workers,
                        "max_calls": 10,
                        "max_network_requests": 10,
                        "question": question,
                    },
                )
                self.assertEqual(response.status_code, 202, response.text)
                run_id = response.json()["id"]
                if scenario == "recovered":
                    # Interrupt capture after sending one request, before any response is committed.
                    ops = Operations(
                        self.dsn, artifacts, owner, providers, capture_page=capture_item
                    )
                    with connect(self.dsn) as conn:
                        run = queue.open_run(conn, owner, run_id)
                        (discovery,) = queue.claim(conn, owner, run, "discovery")
                    ops.execute(run, discovery)
                    with connect(self.dsn) as conn:
                        queue.advance(conn, owner, run, "discovery")
                        run = queue.open_run(conn, owner, run_id)
                        leases = queue.claim(conn, owner, run, "capture")
                        self.assertEqual(len(leases), 3)
                        queue.reserve_request(conn, owner, run, leases[0])
                        conn.execute(
                            """update live_task set lease_until = clock_timestamp() - interval '1 second'
                               where run_id = %s and status = 'running'""",
                            (run_id,),
                        )

                work(
                    self.dsn,
                    artifacts,
                    owner,
                    providers,
                    once=True,
                    capture_page=capture_item,
                )
                ws = client.get(f"{base}/workspace").json()
                self.assertEqual(ws["board"]["findings"], [])
                self.assertEqual(len(ws["review"]), len(urls))
                for row in ws["review"]:
                    self.assertEqual(row["status"], "pending")
                    review = client.post(
                        f"{base}/review/{row['id']}",
                        json={
                            "decision": "approve",
                            "reason": "Verified the exact funding passage",
                        },
                    )
                    self.assertEqual(review.status_code, 200, review.text)

                ws = client.get(f"{base}/workspace").json()
                findings = ws["board"]["findings"]
                self.assertEqual(len(findings), len(urls))
                coverage = {q["prompt"]: q for q in ws["questions"]}
                self.assertEqual(coverage[question]["status"], "answered")
                self.assertEqual(
                    set(coverage[question]["finding_ids"]),
                    {f["claim_revision_id"] for f in findings},
                )
                self.assertEqual(coverage[unanswered]["finding_ids"], [])
                excerpts = []
                for finding in findings:
                    evidence = client.get(finding["evidence_path"]).json()
                    self.assertEqual(evidence["quotation"], finding["statement"])
                    excerpts.append(
                        (
                            evidence["locator"],
                            evidence["start_offset"],
                            evidence["end_offset"],
                            evidence["quotation"],
                        )
                    )
                self.assertEqual({item[0] for item in excerpts}, set(urls))
                passages[scenario] = sorted(excerpts)

                run = ws["runs"][0]
                elapsed = datetime.fromisoformat(
                    run["finished_at"]
                ) - datetime.fromisoformat(run["created_at"])
                self.assertGreater(elapsed.total_seconds(), 0)
                self.assertEqual(run["stop_code"], "completed")
                assignments = [a for task in run["tasks"] for a in task["assignments"]]
                self.assertEqual(sum(a["provider"] is not None for a in assignments), 7)
                self.assertEqual(
                    sum(
                        (a["usage"] or {}).get("output_tokens", 0) for a in assignments
                    ),
                    90,
                )
                self.assertEqual(
                    sum((a["usage"] or {}).get("search_calls", 0) for a in assignments),
                    1,
                )
                self.assertEqual(
                    sum(a["status"] == "expired" for a in assignments),
                    3 if scenario == "recovered" else 0,
                )
                with connect(self.dsn) as conn:
                    requests = conn.execute(
                        """select sum(a.network_requests) as total from live_attempt a
                           join live_task t on t.id = a.task_id where t.run_id = %s""",
                        (run_id,),
                    ).fetchone()["total"]
                self.assertEqual(requests, 4 if scenario == "recovered" else 3)
        self.assertEqual(passages["one"], passages["three"])
        self.assertEqual(passages["one"], passages["recovered"])


if __name__ == "__main__":
    unittest.main()
