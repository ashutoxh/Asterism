import io
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from uuid import UUID

from asterism import __main__ as product
from devtools import fixture_cli


class ResearchCommandBoundaryTest(unittest.TestCase):
    def test_source_ingestion_and_synthetic_board_are_developer_only(self):
        project = str(UUID(int=1))
        commands = (
            ["serve", project],
            ["load-fixture", project],
            ["process-local", project, "manifest.json"],
            ["queue-local", project, "manifest.json", "--budget", "1"],
            [
                "work-local",
                project,
                project,
                "--adapter",
                "codex",
                "--mock-responses",
                "mock.json",
            ],
        )
        public, developer = product.parser(), fixture_cli.parser()
        for arguments in commands:
            with self.subTest(command=arguments[0]):
                with (
                    redirect_stderr(io.StringIO()),
                    self.assertRaises(SystemExit) as error,
                ):
                    public.parse_args(arguments)
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(developer.parse_args(arguments).command, arguments[0])

    def test_live_runner_and_private_backup_remain_available(self):
        public = product.parser()
        self.assertTrue(
            public.parse_args(
                ["serve-web", "--use-existing-cli-logins"]
            ).use_existing_cli_logins
        )
        self.assertTrue(public.parse_args(["work-web", "--once"]).once)
        self.assertEqual(
            public.parse_args(["import", "backup.json"]).source, Path("backup.json")
        )
