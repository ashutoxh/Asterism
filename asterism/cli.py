"""Administrative commands shared by the web application and fixture test tools."""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID

import psycopg

from . import bundle, store
from .events import read_events
from .live import publication as live_publication
from .provenance.identity import merge_entities, undo_merge
from .provenance.lineage import correct_source, set_origin
from .provenance.project import list_entities, provenance_history
from .serialization import json_scalar


def timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use an ISO 8601 timestamp") from exc
    if parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("Timestamp must include a UTC offset")
    return parsed


def project_command(commands, name):
    command = commands.add_parser(name)
    command.add_argument("project_id", type=UUID)
    return command


def workspace_parser(description):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument(
        "--dsn", default=os.environ.get("ASTERISM_DSN"), help="Local PostgreSQL DSN"
    )
    cli.add_argument(
        "--artifacts",
        type=Path,
        default=os.environ.get("ASTERISM_ARTIFACTS", ".asterism/artifacts"),
    )
    cli.add_argument("--owner", default=os.environ.get("ASTERISM_OWNER", "local-owner"))
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    restore = commands.add_parser("import", help="Restore a private Asterism backup")
    restore.add_argument("source", type=Path)
    events = project_command(commands, "project-events")
    events.add_argument("--after", type=int, default=0)
    project_command(commands, "revoke-source").add_argument("snapshot_id", type=UUID)
    project_command(commands, "entities").add_argument("--known-at", type=timestamp)
    merge = project_command(commands, "merge-entities")
    merge.add_argument("source_id", type=UUID)
    merge.add_argument("target_id", type=UUID)
    undo = project_command(commands, "undo-merge")
    undo.add_argument("decision_id", type=UUID)
    origin = project_command(commands, "set-origin")
    origin.add_argument("evidence_id", type=UUID)
    origin.add_argument("--origin")
    correction = project_command(commands, "correct-source")
    correction.add_argument("snapshot_id", type=UUID)
    correction.add_argument("--replacement", type=UUID)
    for decision in (merge, undo, origin, correction):
        decision.add_argument("--reason", required=True)
    project_command(commands, "provenance-history")
    project_command(commands, "export").add_argument("destination", type=Path)
    return cli, commands


def _is_live_project(conn, owner: str, project_id: UUID) -> bool:
    row = conn.execute(
        """select 1 from live_investigation i join project p on p.id = i.project_id
           where p.id = %s and p.owner = %s""",
        (project_id, owner),
    ).fetchone()
    return row is not None


def admin_command(conn, artifacts, args):
    if args.command == "migrate":
        return store.migrate(conn)
    if args.command == "import":
        return bundle.import_bundle(conn, artifacts, args.owner, args.source)

    project = (args.owner, args.project_id)
    match args.command:
        case "project-events":
            return read_events(conn, *project, args.after)
        case "revoke-source":
            return store.revoke_source(conn, *project, args.snapshot_id)
        case "entities":
            if _is_live_project(conn, *project):
                return live_publication.list_entities(
                    conn, artifacts, *project, args.known_at
                )
            return list_entities(conn, *project, args.known_at)
        case "merge-entities":
            if _is_live_project(conn, *project):
                return live_publication.merge_entities(
                    conn,
                    artifacts,
                    *project,
                    args.source_id,
                    args.target_id,
                    args.reason,
                )
            return merge_entities(
                conn, *project, args.source_id, args.target_id, args.reason
            )
        case "undo-merge":
            if _is_live_project(conn, *project):
                return live_publication.undo_merge(
                    conn, *project, args.decision_id, args.reason
                )
            return undo_merge(conn, *project, args.decision_id, args.reason)
        case "set-origin":
            return set_origin(
                conn, *project, args.evidence_id, args.origin, args.reason
            )
        case "correct-source":
            return correct_source(
                conn, *project, args.snapshot_id, args.replacement, args.reason
            )
        case "provenance-history":
            history = provenance_history(conn, *project)
            if _is_live_project(conn, *project):
                history["identity_decisions"] = live_publication.identity_history(
                    conn, *project
                )
            return history
        case "export":
            return bundle.export_bundle(conn, artifacts, *project, args.destination)
    raise AssertionError(f"Unmapped command: {args.command}")


def run(parser, execute):
    args = parser.parse_args()
    if not args.dsn:
        parser.error("Set ASTERISM_DSN or use --dsn")
    if hasattr(args, "port") and not 0 <= args.port <= 65535:
        parser.error("The board port must be between 0 and 65535")
    try:
        if args.command == "project-events":
            store.require_local_database(args.dsn)
        result = execute(args, store.ArtifactStore(args.artifacts))
    except (store.DomainError, OSError, psycopg.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, default=json_scalar, ensure_ascii=False, indent=2))
    return 0
