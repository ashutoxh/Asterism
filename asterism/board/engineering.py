"""Read-only diagnostics for a project's eligible board and latest worker batch."""

from uuid import UUID

from ..evidence.review import format_statement
from ..workers.local import worker_status
from .workspace import get_board_evidence, get_workspace


_BATCH_FIELDS = (
    "id",
    "run_id",
    "scope_id",
    "created_at",
    "max_workers",
    "budget_units",
    "reserved_units",
    "spent_units",
    "task_count",
    "active_tasks",
    "pending_tasks",
    "completed_tasks",
    "failed_tasks",
    "cancelled_tasks",
)
_ATTEMPT_FIELDS = (
    "id",
    "task_id",
    "attempt_no",
    "leased_at",
    "expires_at",
    "finished_at",
    "status",
    "effective_status",
)
_TRACE_FIELDS = (
    "claim_revision_id",
    "decision_id",
    "review_basis",
    "reviewed_at",
    "evidence_id",
    "snapshot_id",
    "locator",
    "sha256",
    "source_published_on",
    "captured_at",
    "start_offset",
    "end_offset",
    "quotation",
)


def _latest_batch(conn, owner: str, project_id: UUID) -> dict | None:
    batch = conn.execute(
        """select b.id from worker_batch b
           where b.project_id = %(project)s and b.scope_id = (
               select id from scope where project_id = %(project)s order by version desc limit 1
           )
           order by b.created_at desc, b.id desc limit 1""",
        {"project": project_id},
    ).fetchone()
    if batch is None:
        return None

    status = worker_status(conn, owner, project_id, batch["id"])
    attempts = [
        {field: attempt[field] for field in _ATTEMPT_FIELDS}
        for attempt in status["attempts"]
    ]
    cancellation = status["cancellation"]
    return {
        **{field: status[field] for field in _BATCH_FIELDS},
        "remaining_units": status["budget_units"]
        - status["reserved_units"]
        - status["spent_units"],
        "cancelled_at": cancellation["recorded_at"] if cancellation else None,
        "retry_count": sum(attempt["attempt_no"] > 1 for attempt in attempts),
        "assignments": [
            attempt for attempt in attempts if attempt["effective_status"] == "leased"
        ],
        "attempts": attempts,
    }


def get_engineering(
    conn, artifacts, owner: str, project_id: UUID, revision_id: UUID | None = None
) -> dict:
    with conn.transaction():
        workspace = get_workspace(conn, artifacts, owner, project_id, revision_id)
        return {
            "findings": [
                {
                    "claim_revision_id": finding["claim_revision_id"],
                    "statement": finding["statement"],
                }
                for finding in workspace["findings"]
            ],
            "batch": _latest_batch(conn, owner, project_id)
            if revision_id is None
            else None,
        }


def get_engineering_trace(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    claim_id: UUID,
    revision_id: UUID | None = None,
) -> dict:
    with conn.transaction():
        evidence = get_board_evidence(
            conn, artifacts, owner, project_id, claim_id, revision_id
        )
        # Resolve identity and publication metadata only after board eligibility succeeds.
        claim = conn.execute(
            """select c.predicate, c.event_state, c.money_original, p.published_at,
                      s.id as subject_id, s.name as subject_name, s.kind as subject_kind,
                      w.id as work_id, w.name as work_name, w.kind as work_kind
               from claim_revision c
               join publication p on (p.project_id, p.claim_revision_id) = (c.project_id, c.id)
               join entity s on (s.project_id, s.id) = (c.project_id, c.subject_id)
               join entity w on (w.project_id, w.id) = (c.project_id, c.work_id)
               where c.project_id = %s and c.id = %s""",
            (project_id, evidence["claim_revision_id"]),
        ).fetchone()
        return {
            **{field: evidence[field] for field in _TRACE_FIELDS},
            "statement": format_statement(claim),
            "subject": {
                field: claim[f"subject_{field}"] for field in ("id", "name", "kind")
            },
            "work": {field: claim[f"work_{field}"] for field in ("id", "name", "kind")},
            "predicate": claim["predicate"],
            "event_state": claim["event_state"],
            "published_at": claim["published_at"],
        }
