"""Append and read resumable project change notifications without evidence payloads."""

from uuid import UUID

from .store import DomainError, require_project


def record_event(
    conn, project_id: UUID, event_type: str, batch_id: UUID | None = None
) -> int | None:
    """Append a change notification in the caller's transaction."""
    result = conn.execute(
        "select asterism.append_project_event(%s, %s, %s) as sequence",
        (project_id, event_type, batch_id),
    ).fetchone()
    return result["sequence"]


def read_events(
    conn, owner: str, project_id: UUID, after: int, limit: int = 100
) -> dict:
    if type(after) is not int or after < 0:
        raise DomainError("Event cursor must be a nonnegative integer")
    if type(limit) is not int or limit < 1:
        raise DomainError("Event page size must be a positive integer")

    with conn.transaction():
        require_project(conn, owner, project_id, lock="read")
        head = conn.execute(
            """select coalesce(max(sequence), 0) as sequence
               from project_event where project_id = %s""",
            (project_id,),
        ).fetchone()["sequence"]
        if after > head:
            return {"events": [], "cursor": head, "reset": True}
        events = conn.execute(
            """select sequence, type, batch_id, recorded_at from project_event
               where project_id = %s and sequence > %s order by sequence limit %s""",
            (project_id, after, min(limit, head - after)),
        ).fetchall()
    return {
        "events": events,
        "cursor": events[-1]["sequence"] if events else after,
        "reset": False,
    }


def validate_event_history(conn, project_id: UUID) -> None:
    """Verify that private bundle cursors form a complete, ordered stream."""
    rows = conn.execute(
        """select sequence, recorded_at from project_event
           where project_id = %s order by sequence""",
        (project_id,),
    )
    previous_time = None
    for expected, row in enumerate(rows, 1):
        if row["sequence"] != expected or (
            previous_time is not None and row["recorded_at"] < previous_time
        ):
            raise DomainError("Project event history has a gap or reversed timestamp")
        previous_time = row["recorded_at"]
