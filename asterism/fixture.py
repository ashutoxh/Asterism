"""Load the single synthetic investigation into an approved scope."""

from uuid import UUID, uuid5

from .findings import validate_publications
from .store import DomainError, approved_scope, audit, require_project
from .synthetic import (
    EVENT_ON,
    FIXTURE_REVIEW,
    NORMALIZED_INR,
    PASSAGE,
    RECEIPT,
    SOURCE_LOCATOR,
    TARGET,
)


def load_fixture(
    conn, artifacts, owner: str, project_id: UUID, *, hold_review: bool = False
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    scope_id = approved_scope(conn, project_id)
    target_id, receipt_id = (
        uuid5(scope_id, claim.predicate) for claim in (TARGET, RECEIPT)
    )
    snapshot_id = uuid5(scope_id, "snapshot")
    run_id = uuid5(scope_id, "run")
    result = {
        "accepted_candidate_id": target_id,
        "rejected_candidate_id": receipt_id,
        "snapshot_id": snapshot_id,
        "scope_id": scope_id,
    }
    if conn.execute(
        "select 1 from run where project_id = %s and id = %s", (project_id, run_id)
    ).fetchone():
        decision = conn.execute(
            "select status from review_decision where project_id = %s and claim_revision_id = %s",
            (project_id, target_id),
        ).fetchone()
        if (decision["status"] == "held") != hold_review:
            raise DomainError(
                "Fixture already loaded with a different review mode; approve a new scope to replay it"
            )
        return result

    question_id = uuid5(scope_id, "question")
    conn.execute(
        "insert into question (project_id, id, scope_id, prompt) values (%s, %s, %s, %s)",
        (
            project_id,
            question_id,
            scope_id,
            "What financing did Studio A announce or receive for Project B?",
        ),
    )
    conn.execute(
        "insert into run (project_id, id, scope_id, question_id) values (%s, %s, %s, %s)",
        (project_id, run_id, scope_id, question_id),
    )
    subject_id = uuid5(project_id, "studio-a")
    work_id = uuid5(project_id, "project-b")
    conn.execute(
        """insert into entity (project_id, id, kind, name) values
            (%s, %s, 'organization', 'Studio A'), (%s, %s, 'work', 'Project B')
            on conflict (project_id, id) do nothing""",
        (project_id, subject_id, project_id, work_id),
    )
    digest = artifacts.put(PASSAGE.encode("utf-8"))
    conn.execute(
        """insert into source_snapshot (project_id, id, locator, sha256, source_published_on)
        values (%s, %s, %s, %s, %s)""",
        (project_id, snapshot_id, SOURCE_LOCATOR, digest, EVENT_ON),
    )
    conn.execute(
        "insert into source_access values (%s, %s, true)", (project_id, snapshot_id)
    )
    evidence_id = uuid5(scope_id, "evidence")
    conn.execute(
        """insert into evidence_item (project_id, id, snapshot_id, start_offset, end_offset, quotation)
        values (%s, %s, %s, 0, %s, %s)""",
        (project_id, evidence_id, snapshot_id, len(PASSAGE), PASSAGE),
    )
    audit(conn, project_id, "source_captured", snapshot=snapshot_id)

    for fixture, revision_id in ((TARGET, target_id), (RECEIPT, receipt_id)):
        conn.execute(
            """insert into claim_revision (
                project_id, id, claim_id, revision, run_id, scope_id, subject_id, work_id,
                predicate, event_state, attribution, money_original, amount, currency, unit, amount_kind, event_on
            ) values (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s, 'studio_announcement', %s, %s, 'INR', 'crore', %s, %s)""",
            (
                project_id,
                revision_id,
                revision_id,
                run_id,
                scope_id,
                subject_id,
                work_id,
                fixture.predicate,
                fixture.event_state,
                fixture.money_original,
                NORMALIZED_INR,
                fixture.amount_kind,
                EVENT_ON,
            ),
        )
        conn.execute(
            "insert into evidence_link values (%s, %s, %s)",
            (project_id, revision_id, evidence_id),
        )
        decision_id = uuid5(revision_id, "review")
        if hold_review:
            status, basis, reason = (
                "held",
                "required_review_unavailable",
                "Required fixture review unavailable.",
            )
        elif fixture == TARGET:
            status, basis, reason = (
                "accepted",
                FIXTURE_REVIEW,
                "Captured announcement supports the proposed upper bound.",
            )
        else:
            status, basis, reason = (
                "rejected",
                FIXTURE_REVIEW,
                "Captured announcement does not support a completed receipt.",
            )
        conn.execute(
            """insert into review_decision (project_id, id, claim_revision_id, status, basis, reason)
            values (%s, %s, %s, %s, %s, %s)""",
            (project_id, decision_id, revision_id, status, basis, reason),
        )
        audit(conn, project_id, "review_recorded", claim=revision_id)
        if status == "accepted":
            conn.execute(
                "insert into publication (project_id, claim_revision_id, decision_id) values (%s, %s, %s)",
                (project_id, revision_id, decision_id),
            )
            validate_publications(
                conn, artifacts, project_id, claim_revision_id=revision_id
            )
            audit(conn, project_id, "finding_published", claim=revision_id)
    return result
