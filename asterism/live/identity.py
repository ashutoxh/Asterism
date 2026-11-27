"""Reversible, project-scoped identity decisions for live claim endpoints."""

from collections import defaultdict
from uuid import uuid4, uuid5

from ..events import record_event
from ..provenance.identity import assert_can_merge, canonical_targets, replay_decisions
from ..store import DomainError


def entity_view(project_id, entity):
    name = "\n".join(entity[field].casefold() for field in ("kind", "name", "context"))
    return {**entity, "id": uuid5(project_id, name)}


def entity_catalog(findings):
    entities = {}
    for finding in findings:
        for key in ("subject", "object"):
            entity = finding[key]
            saved = entities.setdefault(entity["id"], dict(entity))
            if entity.get("identifiers"):
                identifiers = {
                    (i["namespace"], _normalize_identifier(i["namespace"], i["value"])): i
                    for i in saved.get("identifiers", [])
                }
                identifiers.update(
                    {
                        (i["namespace"], _normalize_identifier(i["namespace"], i["value"])): i
                        for i in entity["identifiers"]
                    }
                )
                saved["identifiers"] = list(identifiers.values())
    return entities


def history(conn, project_id, revision=None):
    return conn.execute(
        """select d.*, e.recorded_at, e.type as event_type from live_identity_decision d
           join project_event e using (project_id, sequence)
           where d.project_id = %s and (cast(%s as bigint) is null or d.sequence <= %s)
           order by d.sequence""",
        (project_id, revision, revision),
    ).fetchall()


def _active_decisions(conn, project_id, revision=None):
    rows = history(conn, project_id, revision)
    if not rows:
        return {}
    endpoints = conn.execute(
        """select claim->'subject' as subject, claim->'object' as object
           from live_candidate where project_id = %s""",
        (project_id,),
    )
    kinds = {
        entity_view(project_id, claim[key])["id"]: claim[key]["kind"]
        for claim in endpoints
        for key in ("subject", "object")
    }
    for row in rows:
        if row["event_type"] != "workspace_changed":
            raise DomainError("Invalid event type for an identity decision")
        row["source_kind"] = kinds.get(row["source_entity_id"])
        row["target_kind"] = kinds.get(row["target_entity_id"])
    return replay_decisions(rows)


def validate_identity_history(conn, project_id):
    _active_decisions(conn, project_id)


def canonical_entities(conn, project_id, revision=None):
    return canonical_targets(_active_decisions(conn, project_id, revision))


def project_findings(conn, project_id, findings, revision=None):
    canonical = canonical_entities(conn, project_id, revision)
    if not canonical:
        return findings
    observed = entity_catalog(findings)
    labels = {}
    names = defaultdict(set)
    identifiers_by_target: dict = defaultdict(dict)
    for entity_id, entity in observed.items():
        target = canonical.get(entity_id, entity_id)
        # A representative is only displayed while an eligible claim names it.
        labels.setdefault(target, {**observed.get(target, entity), "id": target})
        names[target].add(entity["name"])
        for ident in entity.get("identifiers") or ():
            if ident.get("namespace") and ident.get("value"):
                identifiers_by_target[target][
                    (ident["namespace"], _normalize_identifier(ident["namespace"], ident["value"]))
                ] = ident
    for target, label in labels.items():
        aliases = names[target] - {label["name"]}
        if aliases:
            label["aliases"] = sorted(aliases, key=lambda name: (name.casefold(), name))
        if identifiers_by_target[target]:
            label["identifiers"] = [
                identifiers_by_target[target][k]
                for k in sorted(identifiers_by_target[target])
            ]
    for finding in findings:
        for key in ("subject", "object"):
            entity_id = finding[key]["id"]
            finding[key] = labels[canonical.get(entity_id, entity_id)]
        finding["work"] = finding["object"]
    return findings


def _record(conn, project_id, source, target, reason, reverses=None):
    reason = reason.strip()
    if not reason or len(reason) > 4000 or "\x00" in reason:
        raise DomainError(
            "An identity decision requires a reason of up to 4000 characters"
        )
    sequence = record_event(conn, project_id, "workspace_changed")
    return conn.execute(
        """insert into live_identity_decision
           (project_id, sequence, id, source_entity_id, target_entity_id, reverses_id, reason)
           values (%s, %s, %s, %s, %s, %s, %s) returning *""",
        (project_id, sequence, uuid4(), source, target, reverses, reason),
    ).fetchone()


def _normalize_identifier(namespace: str, value: str) -> str:
    cleaned = "".join(value.split()).upper()
    if namespace == "SEC_CIK":
        digits = cleaned[3:] if cleaned.startswith("CIK") else cleaned
        if digits.isdigit():
            return digits.zfill(10)
    return cleaned


def suggest_merges(findings) -> list[dict]:
    """Suggest same-kind merges strictly when two canonical entities share an evidenced identifier."""
    by_identifier: dict[tuple[str, str, str], dict] = defaultdict(dict)
    for finding in findings:
        for role in ("subject", "object"):
            entity = finding[role]
            for ident in entity.get("identifiers") or ():
                ns = ident.get("namespace")
                val = ident.get("value")
                if not ns or not val:
                    continue
                key = (entity["kind"], ns, _normalize_identifier(ns, val))
                by_identifier[key][entity["id"]] = entity

    suggestions: list[dict] = []
    seen_pairs: set[tuple] = set()
    for (kind, namespace, norm_value), entities in sorted(by_identifier.items()):
        ordered = sorted(
            entities.values(),
            key=lambda item: (item["name"].casefold(), str(item["id"])),
        )
        if len(ordered) < 2:
            continue
        target = ordered[0]
        for source in ordered[1:]:
            pair = (source["id"], target["id"])
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            suggestions.append(
                {
                    "source": {
                        "id": source["id"],
                        "name": source["name"],
                        "kind": kind,
                        "context": source["context"],
                    },
                    "target": {
                        "id": target["id"],
                        "name": target["name"],
                        "kind": kind,
                        "context": target["context"],
                    },
                    "namespace": namespace,
                    "identifier": norm_value,
                    "reason": f"Both {kind} records carry evidenced {namespace} identifier {norm_value}.",
                }
            )
    return suggestions


def merge(conn, project_id, entities, source_id, target_id, reason):
    if source_id not in entities or target_id not in entities:
        raise DomainError("Entity not found or access denied")
    if entities[source_id]["kind"] != entities[target_id]["kind"]:
        raise DomainError("Identity merge requires entities of the same kind")
    assert_can_merge(source_id, target_id, _active_decisions(conn, project_id))
    return _record(conn, project_id, source_id, target_id, reason)


def undo(conn, project_id, decision_id, reason):
    active = _active_decisions(conn, project_id)
    decision = next((row for row in active.values() if row["id"] == decision_id), None)
    if decision is None:
        raise DomainError("Active identity merge not found")
    return _record(
        conn,
        project_id,
        decision["source_entity_id"],
        decision["target_entity_id"],
        reason,
        reverses=decision_id,
    )
