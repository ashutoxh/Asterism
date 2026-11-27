"""Persist local capture, review decisions, and eligible publications together."""

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid5

from ..findings import validate_publications
from ..store import DomainError, approved_scope, audit, require_project
from .capture import Candidate, Capture, capture
from .review import LOCAL_TEXT_REVIEW, assess_support

LOCAL_FINANCING_QUESTION = (
    "Which financing targets or receipts does the local synthetic announcement support?"
)


@dataclass(frozen=True)
class PreparedCandidate:
    candidate: Candidate
    anchor: dict | None
    status: str
    basis: str
    reason: str


def _stage_source(conn, artifacts, project_id, snapshot_id, source):
    artifacts.put(source.payload)
    inserted = conn.execute(
        """insert into source_snapshot (project_id, id, locator, sha256, source_published_on, captured_at)
        values (%s, %s, %s, %s, %s, statement_timestamp())
        on conflict (project_id, id) do nothing returning id""",
        (
            project_id,
            snapshot_id,
            f"fixture://local-announcement/{source.digest}",
            source.digest,
            source.published_on,
        ),
    ).fetchone()
    if inserted:
        conn.execute(
            "insert into source_access values (%s, %s, true)", (project_id, snapshot_id)
        )
        audit(conn, project_id, "source_captured", snapshot=snapshot_id)


def _register_entity(conn, project_id, kind, name):
    entity = conn.execute(
        """select id from entity where project_id = %s and kind = %s and name = %s""",
        (project_id, kind, name),
    ).fetchone()
    if entity:
        return entity["id"]
    entity_id = uuid5(project_id, f"local-evidence:{kind}:{name}")
    conn.execute(
        "insert into entity (project_id, id, kind, name) values (%s, %s, %s, %s)",
        (project_id, entity_id, kind, name),
    )
    return entity_id


def prepare_candidate(source: Capture, candidate: Candidate) -> PreparedCandidate:
    """Find the unique source anchor and assess it without database or file access."""
    anchors = source.matching_anchors(candidate.quotation)
    if not anchors:
        if candidate.quotation is None:
            return PreparedCandidate(
                candidate,
                None,
                "held",
                "evidence_check_v1",
                "Candidate has no evidence quotation.",
            )
        return PreparedCandidate(
            candidate,
            None,
            "rejected",
            "evidence_check_v1",
            "Quotation does not match a complete captured source line.",
        )
    if len(anchors) != 1:
        return PreparedCandidate(
            candidate,
            None,
            "held",
            "evidence_check_v1",
            "Quotation matches multiple source locations.",
        )

    anchor = anchors[0]
    claim = {**candidate.claim(), "source_published_on": source.published_on}
    status, reason = assess_support(source.text, anchor, claim)
    return PreparedCandidate(candidate, anchor, status, LOCAL_TEXT_REVIEW, reason)


def _store_evidence(conn, project_id, revision_id, snapshot_id, anchor: dict) -> None:
    evidence_id = uuid5(snapshot_id, f"{anchor['start_offset']}:{anchor['end_offset']}")
    conn.execute(
        """insert into evidence_item (project_id, id, snapshot_id, start_offset, end_offset, quotation)
        values (%s, %s, %s, %s, %s, %s) on conflict (project_id, id) do nothing""",
        (
            project_id,
            evidence_id,
            snapshot_id,
            anchor["start_offset"],
            anchor["end_offset"],
            anchor["quotation"],
        ),
    )
    conn.execute(
        "insert into evidence_link values (%s, %s, %s)",
        (project_id, revision_id, evidence_id),
    )


def store_prepared_candidate(
    conn,
    artifacts,
    project_id,
    scope_id,
    run_id,
    snapshot_id,
    prepared: PreparedCandidate,
) -> dict:
    """Commit pre-reviewed local material within the caller's authorized transaction."""
    candidate = prepared.candidate
    revision_id = uuid5(run_id, candidate.identity())
    existing = conn.execute(
        "select status from review_decision where project_id = %s and claim_revision_id = %s",
        (project_id, revision_id),
    ).fetchone()
    if existing:
        return {"claim_revision_id": revision_id, "status": existing["status"]}

    subject_id = _register_entity(conn, project_id, "organization", candidate.subject)
    work_id = _register_entity(conn, project_id, "work", candidate.work)
    claim = candidate.claim()
    conn.execute(
        """insert into claim_revision (
            project_id, id, claim_id, revision, run_id, scope_id, subject_id, work_id,
            predicate, event_state, attribution, money_original, amount, currency, unit, amount_kind, event_on,
            recorded_at
        ) values (%(project_id)s, %(revision_id)s, %(revision_id)s, 1, %(run_id)s, %(scope_id)s,
                  %(subject_id)s, %(work_id)s,
                  %(predicate)s, %(event_state)s, %(attribution)s, %(money_original)s, %(amount)s,
                  %(currency)s, %(unit)s, %(amount_kind)s, %(event_on)s, statement_timestamp())""",
        {
            **claim,
            "project_id": project_id,
            "revision_id": revision_id,
            "run_id": run_id,
            "scope_id": scope_id,
            "subject_id": subject_id,
            "work_id": work_id,
        },
    )
    if prepared.anchor is not None:
        _store_evidence(conn, project_id, revision_id, snapshot_id, prepared.anchor)
    decision_id = uuid5(revision_id, "review")
    conn.execute(
        """insert into review_decision (project_id, id, claim_revision_id, status, basis, reason, recorded_at)
        values (%s, %s, %s, %s, %s, %s, statement_timestamp())""",
        (
            project_id,
            decision_id,
            revision_id,
            prepared.status,
            prepared.basis,
            prepared.reason,
        ),
    )
    audit(conn, project_id, "review_recorded", claim=revision_id)
    if prepared.status == "accepted":
        conn.execute(
            """insert into publication (project_id, claim_revision_id, decision_id, published_at)
                        values (%s, %s, %s, statement_timestamp())""",
            (project_id, revision_id, decision_id),
        )
        validate_publications(
            conn, artifacts, project_id, claim_revision_id=revision_id
        )
        audit(conn, project_id, "finding_published", claim=revision_id)
    return {"claim_revision_id": revision_id, "status": prepared.status}


def stage_local_source(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    source: Capture,
    *,
    question_id: UUID | None = None,
    question_prompt: str = LOCAL_FINANCING_QUESTION,
) -> dict:
    """Persist the source snapshot and stable run under the active approved scope."""
    require_project(conn, owner, project_id, lock="write")
    scope_id = approved_scope(conn, project_id)
    # Preserve CLI run IDs while isolating runs for an explicitly approved question.
    run_namespace = scope_id
    if question_id is None:
        question_id = uuid5(scope_id, "local-financing-v1")
        conn.execute(
            """insert into question (project_id, id, scope_id, prompt) values (%s, %s, %s, %s)
            on conflict (project_id, id) do nothing""",
            (project_id, question_id, scope_id, LOCAL_FINANCING_QUESTION),
        )
    else:
        approved_question = conn.execute(
            """select id from question
            where project_id = %s and scope_id = %s and id = %s and prompt = %s""",
            (project_id, scope_id, question_id, question_prompt),
        ).fetchone()
        if approved_question is None:
            raise DomainError(
                "The local financing question is outside the approved scope"
            )
        run_namespace = question_id

    snapshot_id = uuid5(
        project_id, f"local-announcement-v1:{source.published_on}:{source.digest}"
    )
    access = conn.execute(
        "select allowed from source_access where project_id = %s and snapshot_id = %s",
        (project_id, snapshot_id),
    ).fetchone()
    if access is not None and not access["allowed"]:
        raise DomainError("Access to this source snapshot was revoked")
    _stage_source(conn, artifacts, project_id, snapshot_id, source)

    run_id = uuid5(run_namespace, f"local-evidence:{snapshot_id}")
    conn.execute(
        """insert into run (project_id, id, scope_id, question_id, recorded_at)
        values (%s, %s, %s, %s, statement_timestamp())
        on conflict (project_id, id) do nothing""",
        (project_id, run_id, scope_id, question_id),
    )
    return {"scope_id": scope_id, "run_id": run_id, "snapshot_id": snapshot_id}


def process_local(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    manifest: Path,
    *,
    question_id: UUID | None = None,
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    approved_scope(conn, project_id)
    source = capture(manifest)
    staged = stage_local_source(
        conn, artifacts, owner, project_id, source, question_id=question_id
    )
    candidates = {
        candidate.case_id: store_prepared_candidate(
            conn,
            artifacts,
            project_id,
            **staged,
            prepared=prepare_candidate(source, candidate),
        )
        for candidate in source.candidates
    }
    return {
        "snapshot_id": staged["snapshot_id"],
        "run_id": staged["run_id"],
        "candidates": candidates,
    }
