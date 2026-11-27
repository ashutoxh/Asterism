"""Loopback FastAPI workspace for public-web investigations."""

import json
import re
import secrets
from time import sleep
from uuid import UUID

import psycopg
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from ..board import STATIC_ROOT
from ..events import read_events
from ..serialization import json_scalar
from ..store import DomainError, ProjectUnavailable, connect, require_local_database
from . import playbooks, publication, repository, views
from .contracts import (
    ApproveFollowUp,
    BatchReview,
    DismissFollowUp,
    Investigation,
    MergeRequest,
    Preview,
    Review,
    Scope,
    StartRun,
    UncertainCall,
    UndoMergeRequest,
)
from .settings_web import lock_settings, settings_routes
from .restored_runs import routes as restored_run_routes

HOST = re.compile(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", re.IGNORECASE)
PREVIEW = (
    "Draft an editable public-web search plan from the question, keywords, and source_strategy guidance. "
    "Write a concise goal that explains what evidence the research should establish. Turn the question into "
    "the fewest independently phrased, answerable evidence checks needed, respecting any source_strategy rules "
    "(such as separating holdings, income, committee receipts, and net-worth estimates, or distinguishing aid "
    "requests, appropriations, obligations, disbursements, and deliveries). Populate evidence_criteria with "
    "2 to 6 concise, topic-specific verification rules tailored to this subject (for example, for medical or "
    "scientific studies: study type such as RCT vs observational vs animal, drug/dose, sample size, treatment vs "
    "placebo incidence rates, trial ID/DOI, and key limitations; for technical/policy questions: primary source, "
    "methodology, scope, and caveats). Write compact, high-signal search queries that locate authoritative "
    "primary public sources (such as open-access journal repositories like PMC/PubMed, ClinicalTrials.gov, "
    "regulatory labels/filings, official government PDFs, or primary specs) rather than generic blogs. "
    "In query_questions, assign each search query to the exact approved questions it is intended to investigate. "
    "Avoid copying the full question into the goal, checks, or queries. Preserve the user's intent and any stated "
    "constraints. Leave date bounds, domain restrictions, and exclusions empty when unspecified. Do not browse, "
    "answer the question, or treat assumptions as established facts."
)


def app_for(dsn, artifacts, owner, providers, *, lifespan=None, settings=None):
    require_local_database(dsn)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.workspace_token = secrets.token_urlsafe(32)
    app.include_router(restored_run_routes(dsn, owner, providers))

    if settings is not None:

        def worker_status():
            worker = getattr(app.state, "research_worker", None)
            if worker is None:
                return "external"
            return "running" if worker.is_alive() else "stopped"

        app.include_router(settings_routes(dsn, providers, settings, worker_status))

    def _with_security_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.middleware("http")
    async def local_request(request: Request, call_next):
        host = request.headers.get("host", "")
        site = request.headers.get("sec-fetch-site", "none")
        origin = request.headers.get("origin")
        if (
            not HOST.fullmatch(host)
            or site in ("cross-site", "same-site")
            or (origin is not None and origin != f"http://{host}")
        ):
            return _with_security_headers(
                JSONResponse(
                    {"error": "Use the local Asterism browser address"}, status_code=403
                )
            )
        if request.url.path.startswith("/api/") or request.url.path == "/api":
            expected = f"Bearer {app.state.workspace_token}".encode("ascii")
            authorization = request.headers.getlist("authorization")
            if len(authorization) != 1 or not secrets.compare_digest(
                authorization[0].encode("latin-1"), expected
            ):
                return _with_security_headers(
                    JSONResponse(
                        {
                            "error": "Open the private link from the running Asterism server."
                        },
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                )
        if request.method in ("POST", "PUT", "PATCH"):
            if (
                request.headers.get("content-length", "0").isdigit()
                and int(request.headers.get("content-length", "0")) > 65_536
            ):
                return _with_security_headers(
                    JSONResponse({"error": "Request is too large"}, status_code=413)
                )
            if not request.headers.get("content-type", "").startswith(
                "application/json"
            ):
                return _with_security_headers(
                    JSONResponse({"error": "Use a JSON request"}, status_code=415)
                )
        return _with_security_headers(await call_next(request))

    @app.exception_handler(ProjectUnavailable)
    async def unavailable(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=404)

    @app.exception_handler(DomainError)
    async def domain_error(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=409)

    @app.exception_handler(UncertainCall)
    async def uncertain_error(_request, exc):
        return JSONResponse(
            {"error": str(exc), "charge_uncertain": True}, status_code=502
        )

    @app.exception_handler(psycopg.Error)
    async def database_error(_request, _exc):
        return JSONResponse(
            {"error": "The local database is unavailable or needs migration"},
            status_code=503,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(_request, exc):
        message = "; ".join(
            f"{'.'.join(str(piece) for piece in item['loc'][1:])}: {item['msg']}"
            for item in exc.errors()[:5]
        )
        return JSONResponse({"error": message or "Invalid request"}, status_code=422)

    @app.get("/api/investigations")
    def catalog():
        with connect(dsn) as conn:
            return repository.catalog(conn, owner)

    @app.delete("/api/investigations/{project}")
    def delete(project: UUID):
        with connect(dsn) as conn:
            return repository.delete(conn, owner, project)

    @app.get("/api/live/config")
    def config():
        capabilities = providers.capabilities()
        default = next(
            (
                name
                for name, cap in capabilities.items()
                if cap["ready"] and cap["discovery"]
            ),
            "openai",
        )
        return {"providers": capabilities, "default_provider": default}

    @app.post("/api/live/investigations", status_code=201)
    def create(fields: Investigation):
        with connect(dsn) as conn:
            return repository.create(conn, owner, fields)

    @app.post("/api/live/{project}/preview")
    def preview(project: UUID, fields: Preview):
        with connect(dsn) as conn:
            repository.require_investigation(conn, owner, project)
        strategy = playbooks.select_source_strategy(fields.question, fields.keywords)
        scope, usage = providers.complete(
            fields.provider,
            PREVIEW,
            {
                "question": fields.question,
                "keywords": fields.keywords,
                "source_strategy": strategy,
            },
            Scope,
        )
        with connect(dsn) as conn:
            repository.record_preview_usage(
                conn, owner, project, fields.provider, fields.question, usage
            )
        return {"scope": scope, "usage": usage, "source_strategy": strategy}

    @app.post("/api/live/{project}/runs", status_code=202)
    def start(project: UUID, fields: StartRun):
        with connect(dsn) as conn:
            if settings is not None:
                lock_settings(conn)
            repository.require_investigation(conn, owner, project)
            providers.validate(fields.roles.model_dump(), fields.scope)
            return repository.approval(conn, owner, project, fields)

    @app.post("/api/live/{project}/runs/{run}/cancel")
    def cancel(project: UUID, run: UUID):
        with connect(dsn) as conn:
            return repository.cancel(conn, owner, project, run)

    @app.post("/api/live/{project}/follow-ups/{proposal}/approve", status_code=202)
    def approve_follow_up(project: UUID, proposal: UUID, fields: ApproveFollowUp):
        with connect(dsn) as conn:
            if settings is not None:
                lock_settings(conn)
            return repository.approve_follow_up(
                conn, owner, project, proposal, fields, providers
            )

    @app.post("/api/live/{project}/follow-ups/{proposal}/dismiss")
    def dismiss_follow_up(project: UUID, proposal: UUID, fields: DismissFollowUp):
        with connect(dsn) as conn:
            return repository.dismiss_follow_up(conn, owner, project, proposal, fields)

    @app.post("/api/live/{project}/merges", status_code=201)
    def merge_entities(project: UUID, fields: MergeRequest):
        with connect(dsn) as conn:
            return publication.merge_entities(
                conn,
                artifacts,
                owner,
                project,
                fields.source_id,
                fields.target_id,
                fields.reason,
            )

    @app.post("/api/live/{project}/merges/{decision}/undo")
    def undo_merge(project: UUID, decision: UUID, fields: UndoMergeRequest):
        with connect(dsn) as conn:
            return publication.undo_merge(conn, owner, project, decision, fields.reason)

    @app.get("/api/live/{project}/workspace")
    def live_workspace(project: UUID, revision: int | None = Query(None, ge=1)):
        with connect(dsn) as conn:
            return views.workspace(conn, artifacts, owner, project, revision)

    @app.post("/api/live/{project}/review/{candidate}")
    def review(project: UUID, candidate: UUID, fields: Review):
        with connect(dsn) as conn:
            return publication.decide(
                conn, artifacts, owner, project, candidate, fields
            )

    @app.post("/api/live/{project}/review-batch")
    def review_batch(project: UUID, fields: BatchReview):
        with connect(dsn) as conn:
            return publication.decide_batch(conn, artifacts, owner, project, fields)

    @app.get("/api/live/{project}/evidence/{candidate}")
    def evidence(
        project: UUID, candidate: UUID, revision: int | None = Query(None, ge=1)
    ):
        with connect(dsn) as conn:
            return publication.evidence(
                conn, artifacts, owner, project, candidate, revision=revision
            )

    @app.get("/api/live/{project}/report")
    def live_report(
        project: UUID,
        revision: int | None = Query(None, ge=1),
        format: str | None = None,
    ):
        with connect(dsn) as conn:
            value = views.report(conn, artifacts, owner, project, revision)
        if format is None:
            return value
        media, content = views.export_report(value, format)
        return Response(
            content,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="asterism-report.{format}"'
            },
        )

    @app.get("/api/live/{project}/events")
    def live_events(request: Request, project: UUID, after: int = Query(0, ge=0)):
        raw = request.headers.get("last-event-id", str(after))
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 18:
            raise DomainError("Use a nonnegative event cursor")
        for _ in range(4):
            with connect(dsn) as conn:
                repository.require_investigation(conn, owner, project)
                page = read_events(conn, owner, project, int(raw))
            if page["events"] or page["reset"]:
                break
            sleep(0.25)
        if request.headers.get("accept") == "application/json":
            return page
        frames = ["retry: 500\n\n"]
        if page["reset"]:
            cursor = page["cursor"]
            frames.append(
                f'id: {cursor}\nevent: snapshot_required\ndata: {{"cursor":{cursor}}}\n\n'
            )
        for item in page["events"]:
            data = json.dumps(item, default=json_scalar, ensure_ascii=False)
            frames.append(
                f"id: {item['sequence']}\nevent: project_event\ndata: {data}\n\n"
            )
        return Response("".join(frames), media_type="text/event-stream")

    app.mount("/", StaticFiles(directory=STATIC_ROOT, html=True), name="board")
    return app
