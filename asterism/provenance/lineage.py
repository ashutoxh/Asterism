"""Append and replay local evidence-origin and source-correction decisions."""

import re
from uuid import UUID, uuid4

from ..store import DomainError, require_project


ORIGIN_KEY = re.compile(r"[a-z0-9][a-z0-9._:-]{0,127}")


def _reason(value: str) -> str:
    reason = value.strip()
    if not reason or "\x00" in reason:
        raise DomainError("A provenance decision requires a reason")
    return reason


def set_origin(
    conn,
    owner: str,
    project_id: UUID,
    evidence_id: UUID,
    origin_key: str | None,
    reason: str,
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    if origin_key is not None and not ORIGIN_KEY.fullmatch(origin_key):
        raise DomainError(
            "Use a lowercase origin key with letters, digits, dots, underscores, colons or hyphens"
        )
    reason = _reason(reason)
    allowed = conn.execute(
        """select 1 from evidence_item e
        join source_access a on (a.project_id, a.snapshot_id) = (e.project_id, e.snapshot_id)
        where e.project_id = %s and e.id = %s and a.allowed""",
        (project_id, evidence_id),
    ).fetchone()
    if allowed is None:
        raise DomainError("Evidence item not found or access denied")
    return conn.execute(
        """insert into evidence_origin (project_id, id, evidence_id, origin_key, reason, recorded_at)
        values (%(project)s, %(id)s, %(evidence)s, %(origin)s, %(reason)s,
            greatest(statement_timestamp(), (
                select max(recorded_at) + interval '1 microsecond' from evidence_origin
                where project_id = %(project)s and evidence_id = %(evidence)s
            ))) returning *""",
        {
            "project": project_id,
            "id": uuid4(),
            "evidence": evidence_id,
            "origin": origin_key,
            "reason": reason,
        },
    ).fetchone()


def correct_source(
    conn,
    owner: str,
    project_id: UUID,
    snapshot_id: UUID,
    replacement_id: UUID | None,
    reason: str,
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    reason = _reason(reason)
    if snapshot_id == replacement_id:
        raise DomainError(
            "A source correction requires a different replacement snapshot"
        )
    references = (
        [snapshot_id] if replacement_id is None else [snapshot_id, replacement_id]
    )
    allowed = conn.execute(
        """select snapshot_id from source_access
        where project_id = %s and snapshot_id = any(%s) and allowed""",
        (project_id, references),
    ).fetchall()
    if len(allowed) != len(references):
        raise DomainError("Source snapshot not found or access denied")
    if conn.execute(
        """select 1 from source_correction
        where project_id = %s and snapshot_id = any(%s) limit 1""",
        (project_id, references),
    ).fetchone():
        raise DomainError("A source correction requires current snapshots")
    return conn.execute(
        """insert into source_correction (project_id, id, snapshot_id, replacement_id, reason, recorded_at)
        values (%(project)s, %(id)s, %(snapshot)s, %(replacement)s, %(reason)s,
            greatest(statement_timestamp(), (
                select max(recorded_at) + interval '1 microsecond' from source_correction
                where project_id = %(project)s
            ))) returning *""",
        {
            "project": project_id,
            "id": uuid4(),
            "snapshot": snapshot_id,
            "replacement": replacement_id,
            "reason": reason,
        },
    ).fetchone()


def source_corrections(conn, project_id: UUID, known_at=None) -> list[dict]:
    return conn.execute(
        """select * from source_correction
        where project_id = %s and (%s::timestamptz is null or recorded_at <= %s)
        order by recorded_at, id""",
        (project_id, known_at, known_at),
    ).fetchall()


def origin_history(conn, project_id: UUID) -> list[dict]:
    return conn.execute(
        """select * from evidence_origin where project_id = %s order by recorded_at, id""",
        (project_id,),
    ).fetchall()


def active_origins(conn, project_id: UUID, known_at=None) -> dict[UUID, str | None]:
    rows = conn.execute(
        """select distinct on (evidence_id) evidence_id, origin_key
        from evidence_origin where project_id = %s and (%s::timestamptz is null or recorded_at <= %s)
        order by evidence_id, recorded_at desc, id desc""",
        (project_id, known_at, known_at),
    )
    return {row["evidence_id"]: row["origin_key"] for row in rows}


def validate_lineage_history(conn, project_id: UUID) -> None:
    snapshots = {
        row["id"]: row["captured_at"]
        for row in conn.execute(
            "select id, captured_at from source_snapshot where project_id = %s",
            (project_id,),
        )
    }
    evidence_snapshots = {
        row["id"]: row["snapshot_id"]
        for row in conn.execute(
            "select id, snapshot_id from evidence_item where project_id = %s",
            (project_id,),
        )
    }
    for row in origin_history(conn, project_id):
        key = row["origin_key"]
        if key is not None and not ORIGIN_KEY.fullmatch(key):
            raise DomainError("Invalid origin key in provenance history")
        if snapshots[evidence_snapshots[row["evidence_id"]]] > row["recorded_at"]:
            raise DomainError("Origin decision precedes captured evidence")

    corrected = set()
    for row in source_corrections(conn, project_id):
        before, after = row["snapshot_id"], row["replacement_id"]
        if before in corrected or after in corrected or before == after:
            raise DomainError("Invalid source correction history")
        if any(
            snapshots[snapshot] > row["recorded_at"]
            for snapshot in (before, after)
            if snapshot is not None
        ):
            raise DomainError("Source correction precedes a referenced snapshot")
        corrected.add(before)
