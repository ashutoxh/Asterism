"""Record reversible identity decisions without rewriting claims or entities."""

from datetime import datetime
from uuid import UUID, uuid4

from ..store import DomainError, require_project


def identity_history(conn, project_id: UUID) -> list[dict]:
    return conn.execute(
        """select * from identity_decision where project_id = %s
        order by recorded_at, id""",
        (project_id,),
    ).fetchall()


def _terminal_target(target: UUID, active: dict[UUID, dict]) -> UUID:
    while target in active:
        target = active[target]["target_entity_id"]
    return target


def assert_can_merge(source: UUID, target: UUID, active: dict[UUID, dict]) -> None:
    if source == target:
        raise DomainError("An entity cannot merge into itself")
    if source in active:
        raise DomainError("Source entity already has an active merge")
    if _terminal_target(target, active) == source:
        raise DomainError("Identity merge would create a cycle")


def replay_decisions(rows) -> dict[UUID, dict]:
    """Resolve merges and reversals in recorded order."""
    active = {}
    for row in rows:
        source = row["source_entity_id"]
        target = row["target_entity_id"]
        source_kind, target_kind = row["source_kind"], row["target_kind"]
        if source_kind is None or target_kind is None:
            raise DomainError("Entity not found or access denied")
        if source_kind != target_kind:
            raise DomainError("Identity merge requires entities of the same kind")
        if row["reverses_id"] is None:
            assert_can_merge(source, target, active)
            active[source] = row
        else:
            merge = active.get(source)
            if (
                merge is None
                or merge["id"] != row["reverses_id"]
                or merge["target_entity_id"] != target
            ):
                raise DomainError("Identity reversal does not match an active merge")
            del active[source]
    return active


def canonical_targets(active: dict[UUID, dict]) -> dict[UUID, UUID]:
    return {entity_id: _terminal_target(entity_id, active) for entity_id in active}


def _replay_identity(conn, project_id: UUID, known_at=None) -> dict[UUID, dict]:
    rows = conn.execute(
        """select d.*, source.kind as source_kind, target.kind as target_kind
        from identity_decision d
        join entity source on (source.project_id, source.id) = (d.project_id, d.source_entity_id)
        join entity target on (target.project_id, target.id) = (d.project_id, d.target_entity_id)
        where d.project_id = %(project)s
          and (%(known_at)s::timestamptz is null or d.recorded_at <= %(known_at)s::timestamptz)
        order by d.recorded_at, d.id""",
        {"project": project_id, "known_at": known_at},
    )
    return replay_decisions(rows)


def validate_identity_history(conn, project_id: UUID) -> None:
    """Replay every recorded decision and reject inconsistent intermediate states."""
    _replay_identity(conn, project_id)


def canonical_entities(
    conn, project_id: UUID, known_at: datetime | None = None
) -> dict[UUID, UUID]:
    return canonical_targets(_replay_identity(conn, project_id, known_at))


def _record_decision(
    conn, project_id: UUID, source: UUID, target: UUID, reason: str, reverses=None
) -> dict:
    reason = reason.strip()
    if not reason or "\x00" in reason:
        raise DomainError("An identity decision requires a reason")
    # The project write lock orders decisions even if the clock repeats a timestamp.
    return conn.execute(
        """insert into identity_decision (
            project_id, id, source_entity_id, target_entity_id, reverses_id, reason, recorded_at
        ) values (
            %(project)s, %(id)s, %(source)s, %(target)s, %(reverses)s, %(reason)s,
            greatest(statement_timestamp(), (
                select max(recorded_at) + interval '1 microsecond'
                from identity_decision where project_id = %(project)s
            ))
        ) returning *""",
        {
            "project": project_id,
            "id": uuid4(),
            "source": source,
            "target": target,
            "reverses": reverses,
            "reason": reason,
        },
    ).fetchone()


def merge_entities(
    conn, owner: str, project_id: UUID, source_id: UUID, target_id: UUID, reason: str
) -> dict:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="write")
        active = _replay_identity(conn, project_id)
        assert_can_merge(source_id, target_id, active)
        kinds = {
            entity["id"]: entity["kind"]
            for entity in conn.execute(
                "select id, kind from entity where project_id = %s and id in (%s, %s)",
                (project_id, source_id, target_id),
            )
        }
        if len(kinds) != 2:
            raise DomainError("Entity not found or access denied")
        if kinds[source_id] != kinds[target_id]:
            raise DomainError("Identity merge requires entities of the same kind")
        return _record_decision(conn, project_id, source_id, target_id, reason)


def undo_merge(
    conn, owner: str, project_id: UUID, decision_id: UUID, reason: str
) -> dict:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="write")
        active = _replay_identity(conn, project_id)
        merge = next((row for row in active.values() if row["id"] == decision_id), None)
        if merge is None:
            raise DomainError("Active identity merge not found")
        return _record_decision(
            conn,
            project_id,
            merge["source_entity_id"],
            merge["target_entity_id"],
            reason,
            reverses=decision_id,
        )
