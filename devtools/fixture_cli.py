"""Developer CLI for running Asterism's synthetic integration fixtures."""

from datetime import date
from pathlib import Path
from uuid import UUID

from asterism import findings, fixture, store
from asterism.board.saved import BOARD_FIXTURES
from asterism.cli import (
    admin_command,
    project_command,
    run,
    timestamp,
    workspace_parser,
)
from asterism.evidence.pipeline import process_local
from asterism.expansion.service import (
    approve_follow_up,
    expansion_status,
    run_follow_up,
    start_expansion,
)
from asterism.workers.adapters.providers import ADAPTERS
from asterism.workers.local import cancel_local, queue_local, work_local, worker_status


def parser():
    cli, commands = workspace_parser(
        "Development tools for synthetic Asterism fixtures"
    )
    commands.add_parser("create-project").add_argument("title")

    def adapter_options(command):
        command.add_argument(
            "--adapter", choices=("native", *ADAPTERS), default="native"
        )
        command.add_argument("--mock-responses", type=Path, metavar="FILE")

    project_command(commands, "approve-scope")
    project_command(commands, "load-fixture").add_argument(
        "--hold-review", action="store_true"
    )
    project_command(commands, "process-local").add_argument("manifest", type=Path)
    queue = project_command(commands, "queue-local")
    queue.add_argument("manifest", type=Path)
    queue.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    queue.add_argument("--budget", type=int, required=True, metavar="UNITS")
    work = project_command(commands, "work-local")
    adapter_options(work)
    work.add_argument("batch_id", type=UUID)
    work.add_argument("--lease-seconds", type=float, default=10)
    work.add_argument("--time-limit", type=float, metavar="SECONDS")
    work.add_argument(
        "--recover",
        action="store_true",
        help="Wait for outstanding leases before resuming",
    )
    project_command(commands, "worker-status").add_argument("batch_id", type=UUID)
    cancel = project_command(commands, "cancel-local")
    cancel.add_argument("batch_id", type=UUID)
    cancel.add_argument("--reason", required=True)
    expansion = project_command(commands, "start-expansion")
    expansion.add_argument("anchor_id", type=UUID)
    expansion.add_argument("--depth", type=int, choices=range(4), required=True)
    expansion.add_argument("--budget", type=int, required=True, metavar="UNITS")
    expansion.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    project_command(commands, "expansion-status").add_argument("plan_id", type=UUID)
    project_command(commands, "approve-follow-up").add_argument("step_id", type=UUID)
    follow_up = project_command(commands, "run-follow-up")
    follow_up.add_argument("step_id", type=UUID)
    adapter_options(follow_up)
    board = project_command(commands, "serve")
    board.add_argument("--port", type=int, metavar="PORT", default=8765)
    board.add_argument(
        "--fixture",
        choices=BOARD_FIXTURES,
        default="announcement",
        help="Bundled local announcement to use for a new board run",
    )
    findings = project_command(commands, "findings")
    findings.add_argument("--known-at", type=timestamp)
    findings.add_argument("--event-on", type=date.fromisoformat)
    evidence = project_command(commands, "evidence")
    evidence.add_argument("claim_revision_id", type=UUID)
    evidence.add_argument("--known-at", type=timestamp)
    project_command(commands, "review").add_argument("--known-at", type=timestamp)
    return cli


def fixture_command(conn, artifacts, args):
    if args.command == "create-project":
        return store.create_project(conn, args.owner, args.title)
    if args.command in ("migrate", "import"):
        return admin_command(conn, artifacts, args)
    project = (args.owner, args.project_id)
    match args.command:
        case "approve-scope":
            return store.approve_scope(conn, *project)
        case "load-fixture":
            return fixture.load_fixture(
                conn, artifacts, *project, hold_review=args.hold_review
            )
        case "process-local":
            return process_local(conn, artifacts, *project, args.manifest)
        case "queue-local":
            return queue_local(
                conn, artifacts, *project, args.manifest, args.workers, args.budget
            )
        case "worker-status":
            return worker_status(conn, *project, args.batch_id)
        case "cancel-local":
            return cancel_local(conn, *project, args.batch_id, args.reason)
        case "start-expansion":
            return start_expansion(
                conn,
                artifacts,
                *project,
                args.anchor_id,
                args.depth,
                args.budget,
                args.workers,
            )
        case "expansion-status":
            return expansion_status(conn, *project, args.plan_id)
        case "approve-follow-up":
            return approve_follow_up(conn, artifacts, *project, args.step_id)
        case "findings":
            return findings.eligible_findings(
                conn,
                artifacts,
                *project,
                known_at=args.known_at,
                event_on=args.event_on,
            )
        case "evidence":
            return findings.inspect_evidence(
                conn,
                artifacts,
                *project,
                args.claim_revision_id,
                known_at=args.known_at,
            )
        case "review":
            return findings.review_history(
                conn, artifacts, *project, known_at=args.known_at
            )
    return admin_command(conn, artifacts, args)


def execute(args, artifacts):
    if (
        args.command in ("work-local", "run-follow-up")
        and args.adapter == "native"
        and args.mock_responses is not None
    ):
        raise store.DomainError("--mock-responses requires a provider adapter")
    if args.command == "work-local":
        return work_local(
            args.dsn,
            artifacts,
            args.owner,
            args.project_id,
            args.batch_id,
            lease_seconds=args.lease_seconds,
            time_limit=args.time_limit,
            recover=args.recover,
            adapter=args.adapter,
            mock_responses=args.mock_responses,
        )
    if args.command == "run-follow-up":
        return run_follow_up(
            args.dsn,
            artifacts,
            args.owner,
            args.project_id,
            args.step_id,
            adapter=args.adapter,
            mock_responses=args.mock_responses,
        )
    if args.command == "serve":
        from asterism.board.server import serve

        return serve(
            args.dsn,
            artifacts,
            args.owner,
            args.project_id,
            args.port,
            manifest=BOARD_FIXTURES[args.fixture],
        )
    if args.command in (
        "queue-local",
        "worker-status",
        "cancel-local",
        "start-expansion",
        "expansion-status",
        "approve-follow-up",
    ):
        store.require_local_database(args.dsn)
    with store.connect(args.dsn) as conn:
        return fixture_command(conn, artifacts, args)


def main() -> int:
    return run(parser(), execute)


if __name__ == "__main__":
    raise SystemExit(main())
