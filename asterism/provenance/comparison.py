"""Compare only currently eligible financing claims in the same context."""

from collections import defaultdict
from uuid import UUID

from .identity import canonical_entities
from .lineage import active_origins


def finding_provenance(conn, project_id: UUID, rows: list, known_at=None) -> dict:
    if not rows:
        return {}
    canonical = canonical_entities(conn, project_id, known_at)
    origins = active_origins(conn, project_id, known_at)
    groups = defaultdict(list)
    result = {}
    for row, evidence in rows:
        subject = canonical.get(row["subject_id"], row["subject_id"])
        work = canonical.get(row["work_id"], row["work_id"])
        origin = origins.get(evidence["evidence_id"])
        result[row["id"]] = {
            "canonical_subject_id": subject,
            "canonical_work_id": work,
            "origin_key": origin,
            "independent_origin_count": int(origin is not None),
            "conflict_claim_revision_ids": [],
        }
        if row["event_on"] is not None:
            context = (
                subject,
                work,
                row["predicate"],
                row["event_state"],
                row["event_on"],
                row["currency"],
                row["unit"],
                row["amount_kind"],
            )
            groups[context].append((row["id"], row["amount"], origin))

    for group in groups.values():
        origins_by_amount = defaultdict(set)
        for _, amount, origin in group:
            if origin is not None:
                origins_by_amount[amount].add(origin)
        for claim_id, amount, _ in group:
            result[claim_id]["independent_origin_count"] = len(
                origins_by_amount[amount]
            )
            result[claim_id]["conflict_claim_revision_ids"] = sorted(
                other_id
                for other_id, other_amount, _ in group
                if other_amount != amount
            )
    return result
