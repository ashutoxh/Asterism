"""Local fixtures for untrusted source normalization and archive replay."""

import subprocess
import sys
import unittest
from datetime import date
from hashlib import sha256
from time import monotonic
from unittest.mock import Mock, patch

from asterism.live import backup, connectors, documents, parser_worker, process_limits
from asterism.live.capture import CaptureGap
from asterism.store import DomainError

URL = "https://example.org/report"


class ParserLimitsTest(unittest.TestCase):
    def test_hidden_markup_and_json_depth_have_structural_limits(self):
        depth = connectors.MAX_JSON_DEPTH

        def nested(n):
            return b"[" * n + b'"[quoted : , { key]"' + b"]" * n

        self.assertIn(
            "[quoted : , { key]",
            parser_worker.parse_source(nested(depth), "json", URL).text,
        )
        with self.assertRaises(CaptureGap) as gap:
            parser_worker.parse_source(nested(depth + 1), "json", URL)
        self.assertEqual(gap.exception.code, "source_too_large")

        hidden = b"<div hidden>" * (documents.MAX_HIDDEN_DEPTH + 1)
        with self.assertRaises(CaptureGap) as gap:
            parser_worker.parse_source(hidden, "html", URL)
        self.assertEqual(gap.exception.code, "source_too_large")
        self.assertEqual(
            parser_worker.parse_source(
                b"<div hidden>note</div>Public", "html", URL
            ).text,
            "Public",
        )

    def test_cpu_and_address_space_limits_set_hard_and_soft_ceilings(self):
        import resource

        with (
            patch.object(resource, "setrlimit") as limits,
            patch.object(sys, "platform", "linux"),
        ):
            parser_worker._apply_limits()
        limits.assert_any_call(resource.RLIMIT_CPU, (parser_worker.CPU_SECONDS,) * 2)
        limits.assert_any_call(resource.RLIMIT_AS, (parser_worker.MEMORY_BYTES,) * 2)
        limits.assert_any_call(resource.RLIMIT_FSIZE, (parser_worker.OUTPUT_BYTES,) * 2)

    def test_exhausted_wall_budget_stops_child_and_accepts_no_result(self):
        with self.assertRaises(CaptureGap) as gap:
            parser_worker.parse_source(b"Public", "text", URL, deadline=monotonic() - 1)
        self.assertEqual(gap.exception.code, "parser_limit")
        self.assertEqual(
            parser_worker.parse_source(b"Next source", "text", URL).text, "Next source"
        )

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS RSS accounting")
    def test_native_memory_monitor_enforces_budget_on_a_normal_document(self):
        with (
            patch.object(parser_worker, "MEMORY_BYTES", 1),
            self.assertRaises(CaptureGap) as gap,
        ):
            parser_worker.parse_source(b"Public document", "text", URL)
        self.assertEqual(gap.exception.code, "parser_limit")

    def test_darwin_memory_supervision_terminates_and_reaps_child(self):
        waiting = subprocess.TimeoutExpired("parser", 0.025)
        for sample, waits, expected in (
            (193 << 20, [waiting, 0], process_limits.ParserLimit),
            (
                process_limits.MonitorUnavailable(),
                [waiting, waiting, 0],
                process_limits.MonitorUnavailable,
            ),
        ):
            with self.subTest(expected=expected):
                proc = Mock()
                proc.poll.return_value = None
                proc.wait.side_effect = waits
                with (
                    patch.object(sys, "platform", "darwin"),
                    patch.object(
                        process_limits, "_resident_bytes", side_effect=[sample]
                    ),
                    self.assertRaises(expected),
                ):
                    process_limits.wait_for_parser(
                        proc, deadline=monotonic() + 1, memory_bytes=192 << 20
                    )
                proc.kill.assert_called_once()
                proc.wait.assert_called_with()

    def test_ambiguous_json_keys_and_unrelated_dates_are_not_evidence(self):
        with self.assertRaises(CaptureGap) as gap:
            parser_worker.parse_source(b'{"data":{"id":"one","id":"two"}}', "json", URL)
        self.assertEqual(gap.exception.code, "invalid_response")
        parsed = parser_worker.parse_source(
            b'{"lastUpdatePostDate":"2024-01-01","reference":{"datePublished":"2024-04-04"}}',
            "json",
            URL,
        )
        self.assertIsNone(parsed.published_on)
        fixture = b'{"datePublished":"2024-04-04","value":9007199254740991.123}'
        parsed = parser_worker.parse_source(fixture, "json", URL)
        self.assertEqual(parsed.published_on, date(2024, 4, 4))
        self.assertIn("9007199254740991.123", parsed.text)

    def test_registry_archive_replay_uses_the_same_limits_for_both_versions(self):
        raw = b'{"name":"Sample issuer"}'
        url = "https://data.sec.gov/example"
        for version in connectors.REGISTRY_EXTRACTOR_VERSIONS:
            with self.subTest(version=version):
                parsed = parser_worker.parse_source(
                    raw, "registry", url, connector="sec_edgar", version=version
                )
                snapshot = parsed.text.encode()
                attachment = backup.RegistryAttachment(
                    sha256(raw).hexdigest(),
                    len(raw),
                    url,
                    sha256(snapshot).hexdigest(),
                    parsed.title,
                    "sec_edgar",
                    version,
                    parsed.record_count,
                )
                artifacts = Mock()
                artifacts.read.side_effect = {
                    attachment.digest: raw,
                    attachment.snapshot_digest: snapshot,
                }.__getitem__
                backup.validate_registry_originals(artifacts, [attachment])
                with (
                    patch.object(parser_worker, "WALL_SECONDS", 0),
                    self.assertRaisesRegex(DomainError, "could not be replayed"),
                ):
                    backup.validate_registry_originals(artifacts, [attachment])
