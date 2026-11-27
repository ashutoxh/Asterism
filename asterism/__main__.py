"""Entry point for Asterism's public-web research workspace."""

import os

from . import store
from .cli import admin_command, run, workspace_parser


def parser():
    cli, commands = workspace_parser(
        "Asterism public-web research and relationship graphs"
    )
    web = commands.add_parser(
        "serve-web", help="Open the private live research workspace"
    )
    web.add_argument("--port", type=int, metavar="PORT", default=8765)
    web.add_argument(
        "--external-runner", action="store_true", help="Use a separate work-web command"
    )
    live_worker = commands.add_parser("work-web", help="Run the live research worker")
    live_worker.add_argument(
        "--once", action="store_true", help="Drain ready work and exit"
    )
    for command in (web, live_worker):
        command.add_argument(
            "--use-existing-cli-logins",
            action="store_true",
            help="Use the signed-in native Claude Code and Codex CLIs on macOS",
        )
    return cli


def execute(args, artifacts):
    if getattr(args, "use_existing_cli_logins", False):
        os.environ["ASTERISM_USE_EXISTING_CLI_LOGINS"] = "1"
    if args.command == "serve-web":
        from .live.serve import serve

        return serve(
            args.dsn,
            artifacts,
            args.owner,
            args.port,
            external_runner=args.external_runner,
        )
    if args.command == "work-web":
        from .live.provider_settings import ProviderSettings
        from .live.providers import Providers
        from .live.runner import work

        providers = Providers(settings=ProviderSettings(artifacts.root))
        return work(args.dsn, artifacts, args.owner, providers, once=args.once)
    with store.connect(args.dsn) as conn:
        return admin_command(conn, artifacts, args)


def main() -> int:
    return run(parser(), execute)


if __name__ == "__main__":
    raise SystemExit(main())
