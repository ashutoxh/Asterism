"""Project-scoped reads for identity and provenance audit records."""

from uuid import UUID

from ..store import require_project
from .identity import canonical_entities, identity_history
from .lineage import origin_history, source_corrections


def list_entities(conn, owner: str, project_id: UUID, known_at=None) -> list[dict]:
    require_project(conn, owner, project_id, lock="read")
    canonical = canonical_entities(conn, project_id, known_at)
    rows = conn.execute(
        """select e.id, e.kind, e.name from entity e
        where e.project_id = %(project)s and (
            %(known_at)s::timestamptz is null or exists (
                select 1 from claim_revision c where c.project_id = e.project_id
                  and e.id in (c.subject_id, c.work_id) and c.recorded_at <= %(known_at)s
            )
        ) order by e.kind, e.name, e.id""",
        {"project": project_id, "known_at": known_at},
    )
    return [
        {**row, "canonical_id": canonical.get(row["id"], row["id"])} for row in rows
    ]


def provenance_history(conn, owner: str, project_id: UUID) -> dict:
    require_project(conn, owner, project_id, lock="read")
    allowed_snapshots = {
        row["snapshot_id"]
        for row in conn.execute(
            "select snapshot_id from source_access where project_id = %s and allowed",
            (project_id,),
        )
    }
    allowed_evidence = {
        row["id"]
        for row in conn.execute(
            """select id from evidence_item
            where project_id = %s and snapshot_id = any(%s)""",
            (project_id, list(allowed_snapshots)),
        )
    }
    return {
        "identity_decisions": identity_history(conn, project_id),
        "evidence_origins": [
            row
            for row in origin_history(conn, project_id)
            if row["evidence_id"] in allowed_evidence
        ],
        "source_corrections": [
            row
            for row in source_corrections(conn, project_id)
            if row["snapshot_id"] in allowed_snapshots
            and (
                row["replacement_id"] is None
                or row["replacement_id"] in allowed_snapshots
            )
        ],
    }
