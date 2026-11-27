import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from asterism.live import provider_health
from asterism.store import DomainError


class ProviderHealthTests(unittest.TestCase):
    def test_model_metadata_uses_fixed_endpoints_without_proxy_or_redirects(self):
        cases = (
            (
                "openai",
                "ft:model:team:suffix",
                "https://api.openai.com/v1/models/ft%3Amodel%3Ateam%3Asuffix",
                b'{"object":"model","id":"ft:model:team:suffix"}',
                {"Authorization": "Bearer synthetic-key"},
            ),
            (
                "anthropic",
                "claude-testing-latest",
                "https://api.anthropic.com/v1/models/claude-testing-latest",
                b'{"type":"model","id":"claude-testing-1"}',
                {"X-api-key": "synthetic-key", "Anthropic-version": "2023-06-01"},
            ),
        )
        for provider, model, url, body, headers in cases:
            with (
                self.subTest(provider=provider),
                patch.object(provider_health, "build_opener") as build,
            ):
                opener = build.return_value
                opener.open.return_value = BytesIO(body)
                self.assertTrue(
                    provider_health.check_api_model(provider, "synthetic-key", model)[
                        "ok"
                    ]
                )
                opener.open.assert_called_once()
                request = opener.open.call_args.args[0]
                self.assertEqual(request.full_url, url)
                self.assertEqual(request.get_method(), "GET")
                self.assertIsNone(request.data)
                self.assertEqual(dict(request.header_items()), headers)
                self.assertEqual(opener.open.call_args.kwargs, {"timeout": 8})
                proxy, redirects = build.call_args.args
                self.assertEqual(proxy.proxies, {})
                self.assertIsNone(
                    redirects.redirect_request(
                        request, None, 307, "", {}, "https://example.org"
                    )
                )

    def test_transport_and_metadata_failures_keep_vendor_details_private(self):
        for code in (302, 401, 403, 404, 429, 503):
            with (
                self.subTest(code=code),
                patch.object(provider_health, "build_opener") as build,
            ):
                response = BytesIO(b"synthetic-key vendor-only details")
                build.return_value.open.side_effect = HTTPError(
                    "https://api.openai.com", code, "vendor-only details", {}, response
                )
                result = provider_health.check_api_model(
                    "openai", "synthetic-key", "model"
                )
                self.assertFalse(result["ok"])
                self.assertIn(f"HTTP {code}", result["message"])
                self.assertNotIn("synthetic-key", result["message"])
                self.assertNotIn("vendor-only details", result["message"])
                self.assertTrue(response.closed)

        with patch.object(provider_health, "build_opener") as build:
            opener = build.return_value
            opener.open.side_effect = TimeoutError("synthetic-key vendor-only details")
            result = provider_health.check_api_model("openai", "synthetic-key", "model")
            self.assertEqual(
                result,
                {
                    "ok": False,
                    "message": "Could not reach the provider for model metadata.",
                },
            )
            opener.open.side_effect = None
            for body in (
                b"not JSON",
                b'{"object":"model","id":"other-model"}',
                b'{"object":"list","id":"model"}',
                b'{"object":"model","id":"model","data":"' + b"x" * 131_072 + b'"}',
            ):
                opener.open.return_value = BytesIO(body)
                result = provider_health.check_api_model(
                    "openai", "synthetic-key", "model"
                )
                self.assertFalse(result["ok"])

    def test_local_only_or_invalid_settings_are_never_dispatched(self):
        with patch.object(provider_health, "build_opener") as build:
            for provider in ("zai", "claude-cli", "codex-cli", "cursor-cli"):
                self.assertFalse(provider_health.can_test(provider))
                with self.assertRaises(DomainError):
                    provider_health.check_api_model(provider, "synthetic-key", "model")
            for key, model in (("bad\nkey", "model"), ("synthetic-key", "..")):
                self.assertFalse(
                    provider_health.check_api_model("openai", key, model)["ok"]
                )
            build.assert_not_called()
