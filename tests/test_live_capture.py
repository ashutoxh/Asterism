import socket
import ssl
import sys
import unittest
from datetime import date, timezone
from hashlib import sha256
from importlib import import_module
from time import monotonic
from unittest.mock import MagicMock, patch

from asterism.live.contracts import Scope


capture_module = import_module("asterism.live.capture")
CaptureGap = capture_module.CaptureGap
capture = capture_module.capture

SOURCE = "https://press.example.org/article"
FINAL = "https://news.example.org/financing"
PUBLIC = "93.184.216.34"
HEADERS = (("Content-Type", "text/html; charset=UTF-8"),)


def scope(**options):
    return Scope(
        goal="Investigate financing announcements",
        questions=["What did the company announce?"],
        queries=["Lantern Film financing"],
        **options,
    )


def record(address, port=443):
    return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))


class LiveCaptureTest(unittest.TestCase):
    def test_redirects_are_resolved_individually_and_snapshot_text_is_exact(self):
        body = """<!doctype html>
        <html><head><title>  Press &amp; News </title>
        <meta property="article:published_time" content="2025-03-04T07:00:00Z">
        <style>.invisible { display: none }</style></head>
        <body><nav>menu</nav><article>
        <h1>Lantern Film</h1><script>ignore("invented financing");</script>
        <p>Orbit Studio plans to seek <b>₹120 crore</b>.</p>
        <div hidden>not evidence</div><template>draft text</template>
        <aside aria-hidden="true">decoration</aside>
        </article><footer>Contact</footer></body></html>"""
        redirect = capture_module._Reply(302, (("Location", FINAL + "#intro"),), b"")
        reply = capture_module._Reply(200, HEADERS, body.encode())
        with (
            patch.object(
                capture_module,
                "_dns_records",
                side_effect=[[record(PUBLIC)], [record("1.1.1.1")]],
            ) as dns,
            patch.object(
                capture_module, "_request", side_effect=[redirect, reply]
            ) as request,
        ):
            page = capture(
                SOURCE,
                scope(
                    domains=["example.org"],
                    date_from=date(2025, 3, 1),
                    date_to=date(2025, 3, 4),
                ),
            )
        self.assertEqual(
            [call.args[0] for call in dns.call_args_list],
            [
                "press.example.org",
                "news.example.org",
            ],
        )
        self.assertEqual(
            [call.args[1][1][0] for call in request.call_args_list],
            [
                PUBLIC,
                "1.1.1.1",
            ],
        )
        expected = "Lantern Film\nOrbit Studio plans to seek ₹120 crore."
        self.assertEqual(page.url, FINAL)
        self.assertEqual(page.title, "Press & News")
        self.assertEqual(page.text, expected)
        self.assertEqual(page.digest, sha256(expected.encode()).hexdigest())
        self.assertEqual(page.published_on, date(2025, 3, 4))
        self.assertEqual(page.retrieved_at.tzinfo, timezone.utc)

    def test_redirect_does_not_connect_if_any_resolved_address_is_private(self):
        redirect = capture_module._Reply(301, (("location", FINAL),), b"")
        for address in ("127.0.0.1", "10.0.0.213", "169.254.169.254", "224.0.0.77"):
            with (
                self.subTest(address=address),
                patch.object(
                    capture_module,
                    "_dns_records",
                    side_effect=[[record(PUBLIC)], [record(PUBLIC), record(address)]],
                ),
                patch.object(
                    capture_module, "_request", return_value=redirect
                ) as request,
            ):
                with self.assertRaises(CaptureGap) as result:
                    capture(SOURCE, scope(domains=["example.org"]))
                self.assertEqual(result.exception.code, "blocked_address")
                request.assert_called_once()

    def test_ipv6_local_and_translation_ranges_are_blocked(self):
        for address in (
            "fec0::77",
            "::ffff:127.0.0.1",
            "64:ff9b::a00:1",
            "2002:a00:1::2",
        ):
            dns_record = (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (address, 443, 0, 0),
            )
            with (
                self.subTest(address=address),
                patch.object(capture_module, "_dns_records", return_value=[dns_record]),
                patch.object(capture_module, "_request") as request,
            ):
                with self.assertRaises(CaptureGap) as result:
                    capture(SOURCE, scope())
                self.assertEqual(result.exception.code, "blocked_address")
                request.assert_not_called()

    def test_invalid_destinations_are_blocked_before_resolution(self):
        for url, code in [
            ("file:///etc/hosts", "blocked_url"),
            ("https://user@press.example.org/article", "blocked_url"),
            ("https://press.example.org:8080/article", "blocked_url"),
            ("http://192.0.2.123/article", "blocked_host"),
            ("http://host.local/article", "blocked_host"),
            ("https://press.example.org.other.com/article", "out_of_scope"),
            ("https://mail.example.org/article", "out_of_scope"),
        ]:
            with (
                self.subTest(url=url),
                patch.object(capture_module, "_dns_records") as dns,
            ):
                with self.assertRaises(CaptureGap) as result:
                    capture(
                        url,
                        scope(
                            domains=["example.org"],
                            excluded_domains=["mail.example.org"],
                        ),
                    )
                self.assertEqual(result.exception.code, code)
                dns.assert_not_called()

    def test_https_downgrade_is_never_resolved(self):
        with (
            patch.object(
                capture_module, "_dns_records", return_value=[record(PUBLIC)]
            ) as dns,
            patch.object(
                capture_module,
                "_request",
                return_value=capture_module._Reply(
                    301, (("Location", "http://press.example.org/new"),), b""
                ),
            ),
        ):
            with self.assertRaises(CaptureGap) as result:
                capture(SOURCE, scope())
            self.assertEqual(result.exception.code, "blocked_url")
            dns.assert_called_once()

    def test_explicit_gaps_on_dates_or_unsupported_content(self):
        dated = b'<meta name="publication-date" content="2025-03-04"><article>Report</article>'
        for data, headers, options, code in [
            (dated, HEADERS, {"date_to": date(2025, 3, 3)}, "out_of_scope"),
            (
                b"<article>No date</article>",
                HEADERS,
                {"date_from": date(2025, 3, 1), "strict_dates": True},
                "date_unknown",
            ),
            (
                b"binary payload",
                (("Content-Type", "application/octet-stream"),),
                {},
                "unsupported_content",
            ),
            (
                b"%PDF-1.0",
                (("Content-Type", "application/pdf"),),
                {},
                "invalid_pdf",
            ),
            (b"\xff", HEADERS, {}, "unsupported_encoding"),
            (b"<script>only executable content</script>", HEADERS, {}, "empty_source"),
            (
                b"x" * (capture_module.MAX_TEXT_BYTES + 1),
                HEADERS,
                {},
                "source_too_large",
            ),
        ]:
            with (
                self.subTest(code=code),
                patch.object(
                    capture_module, "_dns_records", return_value=[record(PUBLIC)]
                ),
                patch.object(
                    capture_module,
                    "_request",
                    return_value=capture_module._Reply(200, headers, data),
                ),
            ):
                with self.assertRaises(CaptureGap) as result:
                    capture(SOURCE, scope(**options))
                self.assertEqual(result.exception.code, code)

    def test_https_connects_to_pinned_address_using_authorized_tls_hostname(self):
        raw = MagicMock()
        raw.getpeername.return_value = (PUBLIC, 443)
        context = MagicMock()
        secure = context.wrap_socket.return_value
        response = MagicMock()
        response.status = 200
        response.getheaders.return_value = [
            ("Content-Type", "text/plain"),
            ("Content-Length", "5"),
        ]
        response.read1.side_effect = [b"hello", b""]
        with (
            patch.object(capture_module.socket, "socket", return_value=raw),
            patch.object(capture_module, "_tls_context", return_value=context),
            patch.object(capture_module.http.client, "HTTPConnection") as http,
        ):
            connection = http.return_value
            connection.getresponse.return_value.__enter__.return_value = response
            reply = capture_module._request(
                capture_module._destination(SOURCE, scope()),
                (socket.AF_INET, (PUBLIC, 443)),
                monotonic() + 5,
            )
        self.assertEqual(reply.body, b"hello")
        raw.connect.assert_called_once_with((PUBLIC, 443))
        context.wrap_socket.assert_called_once_with(
            raw, server_hostname="press.example.org", do_handshake_on_connect=False
        )
        secure.do_handshake.assert_called_once()
        self.assertIs(connection.sock, secure)
        self.assertEqual(connection.request.call_args.args, ("GET", "/article"))
        self.assertEqual(
            connection.request.call_args.kwargs["headers"]["Accept-Encoding"],
            "identity",
        )

    def test_large_html_academic_dates_flexible_dates_and_public_json(self):
        # 700 KB HTML page with large script/style bloat whose visible text fits cleanly.
        bloat = "<style>" + ("a{color:red}" * 60_000) + "</style>"
        html = (
            "<!doctype html><html><head><title>Clinical Study Report</title>"
            '<meta name="citation_publication_date" content="2024/06/15">'
            f"{bloat}</head><body><article><p>Observed adverse events in cohort A.</p></article></body></html>"
        ).encode("utf-8")
        self.assertGreater(len(html), 512 * 1024)
        with (
            patch.object(capture_module, "_dns_records", return_value=[record(PUBLIC)]),
            patch.object(
                capture_module,
                "_request",
                return_value=capture_module._Reply(200, HEADERS, html),
            ),
        ):
            page = capture(SOURCE, scope(date_from=date(2024, 1, 1)))
        self.assertEqual(page.published_on, date(2024, 6, 15))
        self.assertEqual(page.text, "Observed adverse events in cohort A.")

        # JSON-LD datePublished and <time itemprop="datePublished"> are recognized.
        jsonld_html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"ScholarlyArticle","datePublished":"2024-07-01T00:00:00Z"}'
            "</script></head><body><p>Trial findings.</p></body></html>"
        ).encode("utf-8")
        time_html = (
            '<html><body><time itemprop="datePublished" datetime="2024-08-02">Aug 2</time>'
            "<p>Trial update.</p></body></html>"
        ).encode("utf-8")
        for body, expected_date in (
            (jsonld_html, date(2024, 7, 1)),
            (time_html, date(2024, 8, 2)),
        ):
            with (
                patch.object(capture_module, "_dns_records", return_value=[record(PUBLIC)]),
                patch.object(
                    capture_module,
                    "_request",
                    return_value=capture_module._Reply(200, HEADERS, body),
                ),
            ):
                parsed_page = capture(SOURCE, scope(date_from=date(2024, 1, 1)))
            self.assertEqual(parsed_page.published_on, expected_date)

        # Default strict_dates=False keeps undated sources while rejecting out-of-range dated sources.
        undated = b"<html><body><p>Undated primary study text.</p></body></html>"
        old_dated = b'<meta name="citation_date" content="2021-05-01"><p>Old report.</p>'
        with (
            patch.object(capture_module, "_dns_records", return_value=[record(PUBLIC)]),
            patch.object(
                capture_module,
                "_request",
                return_value=capture_module._Reply(200, HEADERS, undated),
            ),
        ):
            kept = capture(SOURCE, scope(date_from=date(2024, 1, 1)))
        self.assertIsNone(kept.published_on)
        with (
            patch.object(capture_module, "_dns_records", return_value=[record(PUBLIC)]),
            patch.object(
                capture_module,
                "_request",
                return_value=capture_module._Reply(200, HEADERS, old_dated),
            ),
            self.assertRaises(CaptureGap) as err,
        ):
            capture(SOURCE, scope(date_from=date(2024, 1, 1)))
        self.assertEqual(err.exception.code, "out_of_scope")

        # Generic public JSON endpoints work without custom connectors and ignore non-ISO sibling fields.
        ct_url = "https://clinicaltrials.gov/api/v2/studies/NCT00000001"
        ct_body = (
            b'{"published":"yes","protocolSection":{"identificationModule":{"briefTitle":"Phase 3 Safety Study"},'
            b'"statusModule":{"studyFirstPostDate":"2024-03-10"}},'
            b'"resultsSection":{"adverseEventsModule":{"eventRatePercent":14.2}}}'
        )
        with (
            patch.object(capture_module, "_dns_records", return_value=[record(PUBLIC)]),
            patch.object(
                capture_module,
                "_request",
                return_value=capture_module._Reply(
                    200, (("Content-Type", "application/json"),), ct_body
                ),
            ),
        ):
            json_page = capture(ct_url, scope(date_from=date(2024, 1, 1)))
        self.assertEqual(json_page.title, "Phase 3 Safety Study")
        self.assertEqual(json_page.published_on, date(2024, 3, 10))
        self.assertEqual(json_page.content_type, "text/plain")
        self.assertIn("eventRatePercent = 14.2", json_page.text)

    @unittest.skipUnless(sys.platform == "darwin", "macOS trust store")
    def test_macos_capture_uses_native_trust_with_hostname_verification(self):
        import truststore

        context = capture_module._tls_context()
        self.assertIsInstance(context, truststore.SSLContext)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)


if __name__ == "__main__":
    unittest.main()
