"""Exercise the bundled launcher protocol without vendor traffic."""

import os
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from asterism.live import cli_isolation
from asterism.live.provider_cli import _codex_reply
from asterism.store import DomainError


class LauncherProtocolTests(unittest.TestCase):
    def test_codex_distinguishes_native_warning_and_tool_frames(self):
        success = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"claims":[]}'},
            },
            {"type": "turn.completed", "usage": {}},
        ]

        def notice(message):
            return {
                "type": "item.completed",
                "item": {"type": "error", "id": "item_0", "message": message},
            }

        output, _ = _codex_reply(
            [notice("Unrelated experimental features are disabled"), *success]
        )
        self.assertEqual(output, '{"claims":[]}')
        for frame, expected in (
            (
                notice("in-process app-server event stream lagged; dropped 1 events"),
                "lost events",
            ),
            (notice("model rerouted: model-1 -> model-2"), "rerouted"),
            ({"type": "error", "message": "private details"}, "unsuccessful turn"),
            (
                {
                    "type": "item.completed",
                    "item": {"type": "command_execution", "command": "private input"},
                },
                "command_execution",
            ),
            (
                {"type": "item.completed", "item": {"type": "private type"}},
                "unknown_event",
            ),
        ):
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(DomainError, expected) as error:
                    _codex_reply([frame, *success])
                self.assertNotIn("private", str(error.exception))

    def test_codex_proxy_allows_post_to_vendor_hosts_only(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            workspace = root / "workspace"
            workspace.mkdir()
            profile = root / "profile"
            profile.mkdir()
            (profile / "auth.json").write_text("{}", encoding="utf-8")
            with (
                patch.object(cli_isolation.Path, "cwd", return_value=workspace),
                patch.dict(
                    os.environ,
                    {
                        "ASTERISM_CODEX_ISOLATOR": sys.executable,
                        "CODEX_HOME": str(profile),
                    },
                    clear=True,
                ),
            ):
                arguments, _ = cli_isolation._invocation(
                    "codex-cli", sys.executable, network=True
                )
            network = f"permissions.{cli_isolation.PROFILE}.network"
            self.assertIn(f'{network}.mode="full"', arguments)
            self.assertIn(f"{network}.allow_local_binding=false", arguments)
            self.assertIn(f"{network}.allow_upstream_proxy=false", arguments)
            self.assertIn(f"{network}.enable_socks5=false", arguments)
            self.assertIn(
                f"CODEX_CA_CERTIFICATE={cli_isolation.MACOS_CA_CERTIFICATES}",
                arguments,
            )
            self.assertIn(
                f"SSL_CERT_FILE={cli_isolation.MACOS_CA_CERTIFICATES}",
                arguments,
            )
            self.assertIn(
                f'{network}.domains={{"chatgpt.com"="allow","auth.openai.com"="allow",'
                '"api.openai.com"="allow"}',
                arguments,
            )

    def test_run_preserves_vendor_flags_after_separator(self):
        for provider, action in (("codex-cli", "run"), ("claude-cli", "run-search")):
            with self.subTest(provider=provider):
                argv = [
                    "launcher",
                    cli_isolation.PROTOCOL,
                    action,
                    provider,
                    "signin",
                    "/vendor/cli",
                    "--",
                    "--print",
                    "--output-format",
                    "stream-json",
                ]
                launch = (["/isolated/vendor"], {"PATH": "/usr/bin:/bin"})
                with (
                    patch.object(cli_isolation.sys, "platform", "darwin"),
                    patch.object(cli_isolation.sys, "argv", argv),
                    patch.object(cli_isolation, "_invocation", return_value=launch),
                    patch.object(
                        cli_isolation, "claude_invocation", return_value=launch
                    ),
                    patch.object(
                        cli_isolation, "claude_proxy", return_value=nullcontext(4567)
                    ),
                    patch.object(cli_isolation.subprocess, "run") as run,
                ):
                    run.return_value.returncode = 0
                    self.assertEqual(cli_isolation.main(), 0)
                    run.assert_called_once_with(
                        [
                            "/isolated/vendor",
                            "--print",
                            "--output-format",
                            "stream-json",
                        ],
                        env=launch[1],
                        check=False,
                    )

    def test_run_requires_protocol_separator(self):
        argv = [
            "launcher",
            cli_isolation.PROTOCOL,
            "run",
            "codex-cli",
            "signin",
            "/vendor/cli",
            "exec",
        ]
        with (
            patch.object(cli_isolation.sys, "platform", "darwin"),
            patch.object(cli_isolation.sys, "argv", argv),
            patch.object(cli_isolation.subprocess, "run") as run,
        ):
            self.assertEqual(cli_isolation.main(), 1)
            run.assert_not_called()
