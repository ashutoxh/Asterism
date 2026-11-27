"""Shared publication boundary, evidence inspection, and private review history."""

from datetime import date, datetime
from hashlib import sha256
from uuid import UUID

from .evidence.review import LOCAL_TEXT_REVIEW, assess_support, format_statement
from .provenance.comparison import finding_provenance
from .provenance.lineage import source_corrections
from .store import DomainError, require_project
from .synthetic import (
    EVENT_ON,
    FIXTURE_CLAIMS,
    FIXTURE_REVIEW,
    NORMALIZED_INR,
    PASSAGE,
    SOURCE_LOCATOR,
    TARGET,
)


# Both published findings and review history use the same evidence linkage.
_EVIDENCE_JOIN = """
    left join evidence_link l on (l.project_id, l.claim_revision_id) = (c.project_id, c.id)
    left join evidence_item e on (e.project_id, e.id) = (l.project_id, l.evidence_id)
    left join source_snapshot s on (s.project_id, s.id) = (e.project_id, e.snapshot_id)
    left join source_access a on (a.project_id, a.snapshot_id) = (s.project_id, s.id)
"""

_PROVENANCE_FIELDS = """
    e.id as evidence_id, s.id as snapshot_id, s.locator, s.sha256,
    e.start_offset, e.end_offset, e.quotation, s.source_published_on, s.captured_at, a.allowed
"""


def _publication_rows(conn, project_id: UUID, *, run_id: UUID | None = None):
    return conn.execute(
        f"""select c.*, p.published_at, d.id as decision_id, d.status, d.basis, d.reason,
            d.recorded_at as reviewed_at, subject.kind as subject_kind, subject.name as subject_name,
            work.kind as work_kind, work.name as work_name, {_PROVENANCE_FIELDS}
        from publication p
        join claim_revision c on (c.project_id, c.id) = (p.project_id, p.claim_revision_id)
        join review_decision d on (d.project_id, d.claim_revision_id, d.id) =
                                 (p.project_id, p.claim_revision_id, p.decision_id)
        join entity subject on (subject.project_id, subject.id) = (c.project_id, c.subject_id)
        join entity work on (work.project_id, work.id) = (c.project_id, c.work_id)
        {_EVIDENCE_JOIN}
        where p.project_id = %s and (%s::uuid is null or c.run_id = %s)
        order by p.published_at, c.id""",
        (project_id, run_id, run_id),
    )


def _verified_evidence(artifacts, row: dict) -> tuple[dict, str]:
    if not row["allowed"] or not row["sha256"]:
        raise DomainError("Required evidence unavailable")
    source_text = verify_source_excerpt(artifacts, row["sha256"], row)
    fields = (
        "evidence_id",
        "snapshot_id",
        "locator",
        "sha256",
        "quotation",
        "start_offset",
        "end_offset",
        "source_published_on",
        "captured_at",
    )
    return {field: row[field] for field in fields}, source_text


def verify_source_excerpt(artifacts, digest: str, anchor: dict) -> str:
    try:
        text = artifacts.read(digest).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DomainError("Evidence artifact is not UTF-8") from exc
    start, end = anchor["start_offset"], anchor["end_offset"]
    if not 0 <= start < end <= len(text) or text[start:end] != anchor["quotation"]:
        raise DomainError("Invalid evidence anchor")
    return text


def _verify_legacy_fixture(row: dict) -> None:
    # Prerecorded support is valid for the exact F01 input and claim semantics.
    # A persisted acceptance flag alone never grants eligibility.
    expected = {
        "predicate": TARGET.predicate,
        "event_state": TARGET.event_state,
        "attribution": "studio_announcement",
        "amount_kind": TARGET.amount_kind,
        "money_original": TARGET.money_original,
        "amount": NORMALIZED_INR,
        "currency": "INR",
        "unit": "crore",
        "event_on": EVENT_ON,
        "subject_kind": "organization",
        "subject_name": "Studio A",
        "work_kind": "work",
        "work_name": "Project B",
        "locator": SOURCE_LOCATOR,
        "sha256": sha256(PASSAGE.encode("utf-8")).hexdigest(),
        "quotation": PASSAGE,
        "source_published_on": EVENT_ON,
    }
    if any(row[field] != value for field, value in expected.items()):
        raise DomainError("Publication does not have the required fixture support")


def _verify_publication(artifacts, row: dict) -> dict:
    if row["status"] != "accepted":
        raise DomainError("Publication does not have an accepted review decision")
    if (
        row["captured_at"] is None
        or not row["captured_at"]
        <= row["recorded_at"]
        <= row["reviewed_at"]
        <= row["published_at"]
    ):
        raise DomainError("Publication provenance timestamps are out of order")
    evidence, source_text = _verified_evidence(artifacts, row)
    if row["basis"] == FIXTURE_REVIEW:
        _verify_legacy_fixture(row)
    elif row["basis"] == LOCAL_TEXT_REVIEW:
        if row["locator"] != f"fixture://local-announcement/{row['sha256']}":
            raise DomainError(
                "Publication does not reference a local announcement snapshot"
            )
        status, reason = assess_support(source_text, evidence, row)
        if status != "accepted" or row["reason"] != reason:
            raise DomainError("Publication does not have local announcement support")
    else:
        raise DomainError("Publication does not have the required review basis")
    return evidence


def validate_publications(
    conn, artifacts, project_id: UUID, *, claim_revision_id=None
) -> None:
    """Reject publication data that cannot be restored as a valid private bundle."""
    for row in _publication_rows(conn, project_id):
        if claim_revision_id is None or row["id"] == claim_revision_id:
            _verify_publication(artifacts, row)


def _eligible_rows(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    *,
    known_at=None,
    event_on=None,
    run_id: UUID | None = None,
):
    require_project(conn, owner, project_id, lock="read")
    if run_id is not None and known_at is not None:
        # A saved run pins its scope. Another scope can have an earlier transaction
        # timestamp if its approval had to wait for the run to finish.
        scope = conn.execute(
            """select s.id from run r
               join scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
               where r.project_id = %s and r.id = %s
                 and s.approved_at <= %s and r.recorded_at <= %s""",
            (project_id, run_id, known_at, known_at),
        ).fetchone()
    else:
        scope = conn.execute(
            """select id from scope where project_id = %s and approved_at <= coalesce(%s, now())
               order by version desc limit 1""",
            (project_id, known_at),
        ).fetchone()
    if scope is None:
        return
    corrected = {
        record["snapshot_id"]
        for record in source_corrections(conn, project_id, known_at)
    }
    for row in _publication_rows(conn, project_id, run_id=run_id):
        if row["scope_id"] != scope["id"] or (
            known_at is not None and row["published_at"] > known_at
        ):
            continue
        if event_on is not None and row["event_on"] != event_on:
            continue
        if row["snapshot_id"] in corrected:
            continue
        try:
            evidence = _verify_publication(artifacts, row)
        except DomainError:
            continue
        yield row, evidence


def _findings_with_provenance(
    conn, artifacts, owner, project_id, *, known_at=None, event_on=None, run_id=None
):
    rows = list(
        _eligible_rows(
            conn,
            artifacts,
            owner,
            project_id,
            known_at=known_at,
            event_on=event_on,
            run_id=run_id,
        )
    )
    provenance = finding_provenance(conn, project_id, rows, known_at)
    for row, evidence in rows:
        yield row, evidence, provenance[row["id"]]


def eligible_findings(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    *,
    known_at: datetime | None = None,
    event_on: date | None = None,
    run_id: UUID | None = None,
    include_evidence: bool = False,
) -> list[dict]:
    fields = (
        "predicate",
        "event_state",
        "attribution",
        "amount_kind",
        "money_original",
        "amount",
        "currency",
        "unit",
        "event_on",
        "published_at",
        "evidence_id",
    )
    return [
        {
            "claim_revision_id": row["id"],
            "statement": format_statement(row),
            **{field: row[field] for field in fields},
            **provenance,
            **({"evidence": evidence} if include_evidence else {}),
        }
        for row, evidence, provenance in _findings_with_provenance(
            conn,
            artifacts,
            owner,
            project_id,
            known_at=known_at,
            event_on=event_on,
            run_id=run_id,
        )
    ]


def inspect_evidence(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    claim_id: UUID,
    *,
    known_at=None,
    run_id: UUID | None = None,
) -> dict:
    for row, evidence, provenance in _findings_with_provenance(
        conn,
        artifacts,
        owner,
        project_id,
        known_at=known_at,
        run_id=run_id,
    ):
        if row["id"] == claim_id:
            return {
                **evidence,
                "claim_revision_id": row["id"],
                "decision_id": row["decision_id"],
                "review_basis": row["basis"],
                "reviewed_at": row["reviewed_at"],
                **provenance,
            }
    raise DomainError("Finding not eligible or access denied")


def review_history(
    conn, artifacts, owner: str, project_id: UUID, *, known_at=None
) -> list[dict]:
    require_project(conn, owner, project_id, lock="read")
    rows = conn.execute(
        f"""select c.id as claim_revision_id, c.predicate, c.event_state, c.money_original,
            subject.name as subject_name, work.name as work_name,
            d.status, d.basis, d.reason, d.recorded_at, {_PROVENANCE_FIELDS}
        from review_decision d
        join claim_revision c on (c.project_id, c.id) = (d.project_id, d.claim_revision_id)
        join entity subject on (subject.project_id, subject.id) = (c.project_id, c.subject_id)
        join entity work on (work.project_id, work.id) = (c.project_id, c.work_id)
        {_EVIDENCE_JOIN}
        where d.project_id = %s and d.recorded_at <= coalesce(%s, now())
        order by d.recorded_at, d.id""",
        (project_id, known_at),
    )
    history = []
    fields = (
        "claim_revision_id",
        "predicate",
        "event_state",
        "money_original",
        "status",
        "basis",
        "reason",
        "recorded_at",
    )
    for row in rows:
        record = {field: row[field] for field in fields}
        if row["basis"] in (FIXTURE_REVIEW, "required_review_unavailable"):
            record["candidate_statement"] = FIXTURE_CLAIMS[row["predicate"]].statement
        else:
            record["candidate_statement"] = format_statement(row)
        try:
            evidence, _ = _verified_evidence(artifacts, row)
            record.update(evidence)
        except DomainError:
            record["evidence_available"] = False
        history.append(record)
    return history
