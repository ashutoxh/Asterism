"""Serve synthetic boards over loopback for developer verification."""

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import psycopg

from ..evidence.capture import DEMO_MANIFEST
from ..events import read_events
from ..serialization import json_scalar
from ..store import (
    ArtifactStore,
    DomainError,
    ProjectUnavailable,
    connect,
    delete_investigation,
    require_local_database,
)
from . import STATIC_ROOT
from .artwork import LANTERN_FILM_ARTWORK
from .engineering import get_engineering, get_engineering_trace
from .reports import REPORT_FORMATS, export_report, get_report
from .saved import (
    create_investigation,
    default_investigation,
    investigation_manifest,
    list_investigations,
    require_console,
    require_fixture_project,
)
from .workspace import (
    approve_question,
    get_board_evidence,
    get_workspace,
    list_revisions,
    run_question,
)


STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/fixture-investigations.js": (
        STATIC_ROOT.parent / "fixtures" / "fixture-investigations.js",
        "text/javascript; charset=utf-8",
    ),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/engineering.css": ("engineering.css", "text/css; charset=utf-8"),
    "/graph.css": ("graph.css", "text/css; charset=utf-8"),
    "/investigations.css": ("investigations.css", "text/css; charset=utf-8"),
    "/paths.css": ("paths.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/workspace-session.js": ("workspace-session.js", "text/javascript; charset=utf-8"),
    "/live.js": ("live.js", "text/javascript; charset=utf-8"),
    "/restored-runs.js": ("restored-runs.js", "text/javascript; charset=utf-8"),
    "/live.css": ("live.css", "text/css; charset=utf-8"),
    "/settings.css": ("settings.css", "text/css; charset=utf-8"),
    "/settings.js": ("settings.js", "text/javascript; charset=utf-8"),
    "/engineering.js": ("engineering.js", "text/javascript; charset=utf-8"),
    "/graph.js": ("graph.js", "text/javascript; charset=utf-8"),
    "/graph-layout.js": ("graph-layout.js", "text/javascript; charset=utf-8"),
    "/investigations.js": ("investigations.js", "text/javascript; charset=utf-8"),
    "/paths.js": ("paths.js", "text/javascript; charset=utf-8"),
    LANTERN_FILM_ARTWORK: (
        STATIC_ROOT.parent / LANTERN_FILM_ARTWORK.lstrip("/"),
        "image/webp",
    ),
}
EVIDENCE_PREFIX = "/api/evidence/"
ENGINEERING_TRACE_PREFIX = "/api/engineering/trace/"
INVESTIGATIONS_PATH = "/api/investigations"
POST_ROUTES = {"/api/approve", "/api/run"}
GET_ROUTES = {
    "/api/workspace",
    "/api/history",
    "/api/report",
    "/api/export",
    "/api/engineering",
}


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return value


def _project_id(value: str | None) -> UUID | None:
    if value is None:
        return None
    identifier = UUID(value)
    if str(identifier) != value:
        raise ValueError("Invalid project ID")
    return identifier


class BoardServer(ThreadingHTTPServer):
    def __init__(
        self,
        port: int,
        dsn: str,
        artifacts: ArtifactStore,
        owner: str,
        project_id: UUID,
        manifest: Path,
    ):
        self.dsn = dsn
        self.artifacts = artifacts
        self.owner = owner
        self.project_id = project_id
        self.manifest = manifest
        super().__init__(("127.0.0.1", port), BoardHandler)

    @property
    def authority(self) -> str:
        return f"127.0.0.1:{self.server_port}"


class BoardHandler(BaseHTTPRequestHandler):
    server: BoardServer
    timeout = 10

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'none'",
        )
        super().end_headers()

    def log_message(self, format, *args) -> None:
        # The browser gets an error response for failed requests. Do not log query data.
        return

    def _send(
        self,
        status: HTTPStatus,
        content_type: str,
        payload: bytes,
        *,
        filename: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if filename is not None:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{filename}"'
            )
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: HTTPStatus, value) -> None:
        payload = json.dumps(value, default=json_scalar, ensure_ascii=False).encode(
            "utf-8"
        )
        self._send(status, "application/json; charset=utf-8", payload)

    def _local_request(self) -> bool:
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        if hosts == [self.server.authority] and origins in (
            [],
            [f"http://{self.server.authority}"],
        ):
            return True
        self._json(
            HTTPStatus.FORBIDDEN, {"error": "Open the board using its local URL."}
        )
        return False

    def do_GET(self) -> None:
        if not self._local_request():
            return
        path = self.path.partition("?")[0]
        if path == "/" or self.path in STATIC_ROUTES:
            filename, content_type = STATIC_ROUTES[path]
            self._send(
                HTTPStatus.OK, content_type, (STATIC_ROOT / filename).read_bytes()
            )
        elif self.path == "/favicon.ico":
            self._send(HTTPStatus.NO_CONTENT, "image/x-icon", b"")
        elif path == "/api/events":
            self._event_stream()
        elif path == INVESTIGATIONS_PATH:
            self._investigations_request()
        elif path in GET_ROUTES or path.startswith(
            (EVIDENCE_PREFIX, ENGINEERING_TRACE_PREFIX)
        ):
            self._get_board_data(path)
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})

    def _query(self, allowed: set[str]) -> dict[str, str]:
        parsed = urlsplit(self.path)
        if parsed.fragment:
            raise ValueError
        query = parse_qs(
            parsed.query,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=len(allowed),
        )
        if query.keys() - allowed or any(len(values) != 1 for values in query.values()):
            raise ValueError
        return {key: values[0] for key, values in query.items()}

    def _get_board_data(self, path: str) -> None:
        allowed = {"project", "revision"} if path != "/api/history" else {"project"}
        if path == "/api/export":
            allowed.add("format")
        try:
            query = self._query(allowed)
            project_id = _project_id(query.get("project"))
            revision = UUID(query["revision"]) if "revision" in query else None
            export_format = query.get("format")
            if path == "/api/export" and export_format not in REPORT_FORMATS:
                raise ValueError
        except ValueError:
            self._json(
                HTTPStatus.BAD_REQUEST, {"error": "Invalid board request parameters."}
            )
            return
        self._workspace_request(
            path, project_id=project_id, revision=revision, export_format=export_format
        )

    def _event_stream(self) -> None:
        try:
            query = self._query({"project", "after"})
            project_id = _project_id(query.get("project"))
            header = self.headers.get_all("Last-Event-ID", [])
            if len(header) > 1:
                raise ValueError
            cursor = header[0] if header else query.get("after", "0")
            if not all(
                value.isascii() and value.isdecimal() and len(value) <= 19
                for value in (cursor, query.get("after", "0"))
            ):
                raise ValueError
            after = int(cursor)
        except ValueError:
            self._json(
                HTTPStatus.BAD_REQUEST, {"error": "Use a nonnegative event cursor."}
            )
            return

        try:
            page = self._wait_for_events(after, project_id)
        except DomainError as exc:
            self._json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return
        except (OSError, psycopg.Error):
            # A valid empty SSE response lets EventSource reconnect with its last cursor.
            page = {"cursor": after, "reset": False, "events": []}

        if self.headers.get("Accept") == "application/json":
            self._json(HTTPStatus.OK, page)
            return
        frames = ["retry: 400\n\n"]
        if page["reset"]:
            cursor = page["cursor"]
            frames.append(
                f'id: {cursor}\nevent: snapshot_required\ndata: {{"cursor":{cursor}}}\n\n'
            )
        for event in page["events"]:
            data = json.dumps(event, default=json_scalar, ensure_ascii=False)
            frames.append(
                f"id: {event['sequence']}\nevent: project_event\ndata: {data}\n\n"
            )
        if len(frames) == 1:
            frames.append(": keep-alive\n\n")
        self._send(
            HTTPStatus.OK,
            "text/event-stream; charset=utf-8",
            "".join(frames).encode("utf-8"),
        )

    def _wait_for_events(self, after, project_id):
        deadline = monotonic() + 1
        with connect(self.server.dsn) as conn:
            with conn.transaction():
                if project_id is None:
                    project_id = self._default_project(conn)
                else:
                    require_fixture_project(conn, self.server.owner, project_id)
            while True:
                page = read_events(conn, self.server.owner, project_id, after)
                if page["reset"] or page["events"] or monotonic() >= deadline:
                    return page
                sleep(0.2)

    def do_POST(self) -> None:
        if not self._local_request():
            return
        path = self.path.partition("?")[0]
        if path == INVESTIGATIONS_PATH:
            self._investigations_request()
            return
        if path not in POST_ROUTES:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})
            return
        try:
            project_id = _project_id(self._query({"project"}).get("project"))
        except ValueError:
            self._json(
                HTTPStatus.BAD_REQUEST, {"error": "Invalid board request parameters."}
            )
            return
        if self._json_object(256) != {}:
            self._json(
                HTTPStatus.BAD_REQUEST,
                {"error": "This action accepts an empty JSON object."},
            )
            return
        self._workspace_request(path, project_id=project_id)

    def do_DELETE(self) -> None:
        if not self._local_request():
            return
        path = self.path.partition("?")[0]
        if not path.startswith(f"{INVESTIGATIONS_PATH}/"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "Route not found."})
            return
        try:
            project_id = _project_id(path.removeprefix(f"{INVESTIGATIONS_PATH}/"))
        except ValueError:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid investigation ID."})
            return
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all(
            "Content-Length", []
        ) not in ([], ["0"]):
            self._json(
                HTTPStatus.BAD_REQUEST, {"error": "Deletion takes no request body."}
            )
            return
        self._investigations_request(project_id)

    def _json_object(self, maximum: int) -> dict | None:
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or self.headers.get_all("Transfer-Encoding")
            or self.headers.get_content_type() != "application/json"
        ):
            return None
        try:
            size = int(lengths[0])
            if not 2 <= size <= maximum:
                return None
            raw = self.rfile.read(size)
            if len(raw) != size:
                return None
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
            return value if isinstance(value, dict) else None
        except (ValueError, RecursionError):
            return None

    def _investigations_request(self, project_id: UUID | None = None) -> None:
        try:
            self._query(set())
            fields = self._json_object(8192) if self.command == "POST" else None
            if self.command == "POST" and fields is None:
                raise ValueError
        except ValueError:
            self._json(
                HTTPStatus.BAD_REQUEST, {"error": "Invalid investigation request."}
            )
            return

        try:
            with connect(self.server.dsn) as conn:
                if self.command == "GET":
                    value = list_investigations(
                        conn,
                        self.server.owner,
                        self.server.project_id,
                        self.server.manifest,
                    )
                elif self.command == "POST":
                    value = create_investigation(conn, self.server.owner, fields)
                else:
                    require_fixture_project(conn, self.server.owner, project_id)
                    value = delete_investigation(conn, self.server.owner, project_id)
        except ProjectUnavailable as exc:
            self._json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except DomainError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (OSError, psycopg.Error):
            self._storage_error()
        else:
            self._json(
                HTTPStatus.CREATED if self.command == "POST" else HTTPStatus.OK, value
            )

    def _default_project(self, conn) -> UUID:
        return default_investigation(conn, self.server.owner, self.server.project_id)

    def _storage_error(self) -> None:
        self._json(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            {
                "error": "The local database or fixture could not be read or saved. Check the local setup and retry."
            },
        )

    def _workspace_request(
        self,
        path: str,
        *,
        project_id: UUID | None = None,
        revision: UUID | None = None,
        export_format: str | None = None,
    ) -> None:
        try:
            with connect(self.server.dsn) as conn:
                selected = project_id or self._default_project(conn)
                value = self._dispatch(
                    conn,
                    path,
                    selected,
                    revision,
                    scoped_links=project_id is not None
                    or selected != self.server.project_id,
                )
                if export_format is not None:
                    content_type, filename, content = export_report(
                        value, export_format
                    )
        except ProjectUnavailable as exc:
            self._json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except DomainError as exc:
            status = (
                HTTPStatus.NOT_FOUND if self.command == "GET" else HTTPStatus.CONFLICT
            )
            self._json(status, {"error": str(exc)})
        except (OSError, psycopg.Error):
            self._storage_error()
        else:
            if export_format is None:
                self._json(HTTPStatus.OK, value)
            else:
                self._send(HTTPStatus.OK, content_type, content, filename=filename)

    def _dispatch(self, conn, path, project_id, revision, *, scoped_links):
        project = (self.server.owner, project_id)
        artifacts = self.server.artifacts
        require_fixture_project(conn, *project)
        if path == "/api/approve":
            approve_question(conn, *project)
        if path == "/api/run":
            manifest = investigation_manifest(
                conn, *project, self.server.project_id, self.server.manifest
            )
            return run_question(conn, artifacts, *project, manifest=manifest)
        if path == "/api/history":
            return {"revisions": list_revisions(conn, *project)}
        if path in {"/api/report", "/api/export"}:
            return get_report(
                conn,
                artifacts,
                *project,
                revision_id=revision,
                scoped_links=scoped_links,
            )
        if path == "/api/engineering":
            return get_engineering(conn, artifacts, *project, revision_id=revision)
        if path.startswith((EVIDENCE_PREFIX, ENGINEERING_TRACE_PREFIX)):
            prefix, read_trace = (
                (EVIDENCE_PREFIX, get_board_evidence)
                if path.startswith(EVIDENCE_PREFIX)
                else (ENGINEERING_TRACE_PREFIX, get_engineering_trace)
            )
            try:
                claim_id = UUID(path.removeprefix(prefix))
            except ValueError as exc:
                raise DomainError("Finding not available on this board.") from exc
            return read_trace(conn, artifacts, *project, claim_id, revision_id=revision)
        return get_workspace(conn, artifacts, *project, revision_id=revision)


def serve(
    dsn: str,
    artifacts: ArtifactStore,
    owner: str,
    project_id: UUID,
    port: int,
    *,
    manifest: Path = DEMO_MANIFEST,
) -> None:
    require_local_database(dsn)
    with connect(dsn) as conn:
        require_console(conn, owner, project_id)
    with BoardServer(port, dsn, artifacts, owner, project_id, manifest) as server:
        print(f"Asterism board: http://{server.authority}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
