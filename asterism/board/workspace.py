"""Save and reopen one scoped, offline investigation for the research board."""

from collections import Counter
from datetime import timezone
from pathlib import Path
from uuid import UUID, uuid5

from ..evidence.capture import DEMO_MANIFEST
from ..evidence.pipeline import LOCAL_FINANCING_QUESTION, process_local
from ..findings import eligible_findings, inspect_evidence
from ..store import DomainError, approve_scope, require_project
from .artwork import fixture_artwork


def _question_id(scope_id: UUID) -> UUID:
    return uuid5(scope_id, "board-local-financing-v1")


def _active_question(conn, project_id: UUID) -> dict | None:
    scope = conn.execute(
        "select id from scope where project_id = %s order by version desc limit 1",
        (project_id,),
    ).fetchone()
    if scope is None:
        return None
    scope_id = scope["id"]
    return conn.execute(
        """select id, scope_id from question
        where project_id = %s and scope_id = %s and id = %s and prompt = %s""",
        (project_id, scope_id, _question_id(scope_id), LOCAL_FINANCING_QUESTION),
    ).fetchone()


def _question_state(question: dict | None) -> dict:
    return {
        "text": LOCAL_FINANCING_QUESTION,
        "approved": question is not None,
        "scope_id": question["scope_id"] if question is not None else None,
    }


def _latest_run(conn, project_id: UUID, question: dict) -> dict | None:
    return conn.execute(
        """select id, recorded_at from run
        where project_id = %s and scope_id = %s and question_id = %s
        order by recorded_at desc, id desc limit 1""",
        (project_id, question["scope_id"], question["id"]),
    ).fetchone()


def _revisions(conn, project_id: UUID) -> list[dict]:
    runs = {
        row["run_id"]: row
        for row in conn.execute(
            """select r.id as run_id, r.scope_id, s.version as scope_version, q.id as question_id,
                      greatest(r.recorded_at, coverage.last_review, coverage.last_publication) as baseline,
                      next_scope.approved_at as superseded_at
               from run r
               join scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
               join question q on (q.project_id, q.scope_id, q.id) = (r.project_id, r.scope_id, r.question_id)
               join lateral (
                   select count(*) as claims, count(d.id) as reviewed,
                          max(d.recorded_at) as last_review, max(p.published_at) as last_publication
                   from claim_revision c
                   left join review_decision d on (d.project_id, d.claim_revision_id) = (c.project_id, c.id)
                   left join publication p on (p.project_id, p.claim_revision_id) = (c.project_id, c.id)
                   where c.project_id = r.project_id and c.run_id = r.id
               ) coverage on coverage.claims > 0 and coverage.claims = coverage.reviewed
               left join lateral (
                   select newer.approved_at from scope newer
                   where newer.project_id = s.project_id and newer.version > s.version
                   order by newer.version limit 1
               ) next_scope on true
               where r.project_id = %s and q.prompt = %s""",
            (project_id, LOCAL_FINANCING_QUESTION),
        )
        if row["question_id"] == _question_id(row["scope_id"])
    }
    if not runs:
        return []

    revisions = [
        {
            "id": run_id,
            "kind": "run",
            "scope_id": row["scope_id"],
            "scope_version": row["scope_version"],
            "run_id": run_id,
            "known_at": row["baseline"].astimezone(timezone.utc),
        }
        for run_id, row in runs.items()
    ]
    for correction in conn.execute(
        """select distinct c.run_id, correction.id, correction.recorded_at
           from source_correction correction
           join evidence_item e on (e.project_id, e.snapshot_id) = (correction.project_id, correction.snapshot_id)
           join evidence_link l on (l.project_id, l.evidence_id) = (e.project_id, e.id)
           join publication p on (p.project_id, p.claim_revision_id) = (l.project_id, l.claim_revision_id)
           join claim_revision c on (c.project_id, c.id) = (p.project_id, p.claim_revision_id)
           where correction.project_id = %s and c.run_id = any(%s)""",
        (project_id, list(runs)),
    ):
        run_id = correction["run_id"]
        run = runs[run_id]
        cutoff = correction["recorded_at"]
        if cutoff <= run["baseline"] or (
            run["superseded_at"] is not None and cutoff >= run["superseded_at"]
        ):
            continue
        revisions.append(
            {
                "id": uuid5(run_id, f"board-source-correction-v1:{correction['id']}"),
                "kind": "correction",
                "scope_id": run["scope_id"],
                "scope_version": run["scope_version"],
                "run_id": run_id,
                "known_at": cutoff.astimezone(timezone.utc),
            }
        )
    return sorted(
        revisions,
        key=lambda row: (row["known_at"], row["scope_version"], row["id"]),
        reverse=True,
    )


def list_revisions(conn, owner: str, project_id: UUID) -> list[dict]:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="read")
        return _revisions(conn, project_id)


def _selected_run(conn, project_id: UUID, revision_id: UUID | None):
    if revision_id is None:
        question = _active_question(conn, project_id)
        return (
            question,
            _latest_run(conn, project_id, question) if question else None,
            None,
        )

    revision = next(
        (row for row in _revisions(conn, project_id) if row["id"] == revision_id), None
    )
    if revision is None:
        raise DomainError("Workspace revision not found or access denied")
    run = conn.execute(
        "select id, recorded_at from run where project_id = %s and scope_id = %s and id = %s",
        (project_id, revision["scope_id"], revision["run_id"]),
    ).fetchone()
    return {"scope_id": revision["scope_id"]}, run, revision


def _run_claims(conn, project_id: UUID, run_id: UUID, known_at=None) -> dict:
    rows = conn.execute(
        """select c.id, d.status,
                  subject.id as subject_id, subject.name as subject_name, subject.kind as subject_kind,
                  work.id as work_id, work.name as work_name, work.kind as work_kind
        from claim_revision c
        join review_decision d on (d.project_id, d.claim_revision_id) = (c.project_id, c.id)
        join entity subject on (subject.project_id, subject.id) = (c.project_id, c.subject_id)
        join entity work on (work.project_id, work.id) = (c.project_id, c.work_id)
        where c.project_id = %s and c.run_id = %s
          and (%s::timestamptz is null or (c.recorded_at <= %s and d.recorded_at <= %s))""",
        (project_id, run_id, known_at, known_at, known_at),
    )
    return {row["id"]: row for row in rows}


def get_workspace(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    revision_id: UUID | None = None,
    *,
    include_evidence: bool = False,
) -> dict:
    with conn.transaction():
        project = require_project(conn, owner, project_id, lock="read")
        question, run, revision = _selected_run(conn, project_id, revision_id)
        workspace = {
            "project": {"id": project["id"], "title": project["title"]},
            "question": _question_state(question),
            "run": None,
            "findings": [],
            "overview": None,
        }
        known_at = None
        if revision is not None:
            workspace["revision"] = revision
            known_at = revision["known_at"]
        if run is None:
            return workspace

        claims = _run_claims(conn, project_id, run["id"], known_at)
        findings = []
        for finding in eligible_findings(
            conn,
            artifacts,
            owner,
            project_id,
            known_at=known_at,
            run_id=run["id"],
            include_evidence=True,
        ):
            claim = claims.get(finding["claim_revision_id"])
            if claim is None:
                continue
            work = {
                "id": claim["work_id"],
                "name": claim["work_name"],
                "kind": claim["work_kind"],
            }
            if not include_evidence:
                # The proof identifies the bundled demo without exposing a quote on the board.
                artwork = fixture_artwork(work, finding.pop("evidence"))
                if artwork is not None:
                    work["image"] = artwork
            findings.append(
                {
                    **finding,
                    "subject": {
                        "id": claim["subject_id"],
                        "name": claim["subject_name"],
                        "kind": claim["subject_kind"],
                    },
                    "work": work,
                }
            )
        decisions = Counter(claim["status"] for claim in claims.values())
        return {
            **workspace,
            "run": {**run, "status": "completed", "worker_count": 1},
            "findings": findings,
            "overview": {
                "published_count": len(findings),
                "rejected_count": decisions["rejected"],
                "held_count": decisions["held"],
            },
        }


def get_board_evidence(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    claim_id: UUID,
    revision_id: UUID | None = None,
) -> dict:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="read")
        _, run, revision = _selected_run(conn, project_id, revision_id)
        if run is None:
            raise DomainError("Finding not available on this board")
        return inspect_evidence(
            conn,
            artifacts,
            owner,
            project_id,
            claim_id,
            known_at=revision["known_at"] if revision is not None else None,
            run_id=run["id"],
        )


def approve_question(conn, owner: str, project_id: UUID) -> dict:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="write")
        question = _active_question(conn, project_id)
        if question is None:
            scope_id = approve_scope(conn, owner, project_id)["scope_id"]
            question = {"id": _question_id(scope_id), "scope_id": scope_id}
            conn.execute(
                "insert into question (project_id, id, scope_id, prompt) values (%s, %s, %s, %s)",
                (project_id, question["id"], scope_id, LOCAL_FINANCING_QUESTION),
            )
        return _question_state(question)


def run_question(
    conn, artifacts, owner: str, project_id: UUID, *, manifest: Path = DEMO_MANIFEST
) -> dict:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="write")
        question = _active_question(conn, project_id)
        if question is None:
            raise DomainError(
                "Approve the board question before running the investigation"
            )
        if _latest_run(conn, project_id, question) is None:
            process_local(
                conn,
                artifacts,
                owner,
                project_id,
                manifest,
                question_id=question["id"],
            )
        return get_workspace(conn, artifacts, owner, project_id)
