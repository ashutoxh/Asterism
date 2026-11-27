"""Allocate and settle durable offline worker leases in caller-owned transactions."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from math import isfinite
from uuid import UUID, uuid4, uuid5

from psycopg.types.json import Jsonb

from ..evidence.capture import parse_candidate
from ..store import DomainError


MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Lease:
    task_id: UUID
    attempt_id: UUID
    task_input: dict
    expires_at: datetime
    attempt_no: int


class LeaseLost(DomainError):
    """The attempt no longer owns the right to commit a result."""


def _lock_project(conn, project_id: UUID) -> None:
    # Event triggers follow the same project-then-batch lock order as callers.
    conn.execute(
        "select id from project where id = %s for update", (project_id,)
    ).fetchone()


def _lock_batch(conn, project_id: UUID, batch_id: UUID) -> dict:
    _lock_project(conn, project_id)
    batch = conn.execute(
        "select * from worker_batch where project_id = %s and id = %s for update",
        (project_id, batch_id),
    ).fetchone()
    if batch is None:
        raise DomainError("Worker batch not found")
    return batch


def _scope_is_current(conn, batch: dict) -> bool:
    scope = conn.execute(
        "select id from scope where project_id = %s order by version desc limit 1",
        (batch["project_id"],),
    ).fetchone()
    return scope is not None and scope["id"] == batch["scope_id"]


def create_batch(
    conn,
    project_id: UUID,
    batch_id: UUID,
    scope_id: UUID,
    run_id: UUID,
    snapshot_id: UUID,
    budget_units: int,
    max_workers: int,
    tasks: list[tuple[UUID, dict]],
) -> dict:
    if type(budget_units) is not int or not 0 <= budget_units <= 32767:
        raise DomainError("Worker budget must be between 0 and 32767 units")
    if type(max_workers) is not int or not 1 <= max_workers <= 3:
        raise DomainError("Worker concurrency must be between 1 and 3")
    if not tasks:
        raise DomainError("A worker batch requires at least one task")
    task_ids = [task_id for task_id, _ in tasks]
    if len(set(task_ids)) != len(tasks):
        raise DomainError("Worker task IDs must be unique within the batch")

    _lock_project(conn, project_id)
    batch_input = {
        "project_id": project_id,
        "id": batch_id,
        "scope_id": scope_id,
        "run_id": run_id,
        "snapshot_id": snapshot_id,
        "budget_units": budget_units,
        "max_workers": max_workers,
    }
    batch = conn.execute(
        """insert into worker_batch
            (project_id, id, scope_id, run_id, snapshot_id, budget_units, max_workers)
        values (%(project_id)s, %(id)s, %(scope_id)s, %(run_id)s, %(snapshot_id)s,
                %(budget_units)s, %(max_workers)s)
        on conflict (project_id, id) do nothing returning *""",
        batch_input,
    ).fetchone()
    if batch is not None:
        with conn.cursor() as cursor:
            cursor.executemany(
                """insert into worker_task (project_id, batch_id, id, position, input)
                values (%s, %s, %s, %s, %s)""",
                [
                    (project_id, batch_id, task_id, position, Jsonb(task_input))
                    for position, (task_id, task_input) in enumerate(tasks)
                ],
            )
        return batch

    batch = _lock_batch(conn, project_id, batch_id)
    same_tasks = conn.execute(
        """select coalesce(array_agg(id order by position), array[]::uuid[]) = %s::uuid[]
               and coalesce(jsonb_agg(input order by position), '[]'::jsonb) = %s as matches
           from worker_task where project_id = %s and batch_id = %s""",
        (task_ids, Jsonb([value for _, value in tasks]), project_id, batch_id),
    ).fetchone()["matches"]
    if any(batch[key] != value for key, value in batch_input.items()) or not same_tasks:
        raise DomainError(
            "Worker batch already exists with different settings or tasks"
        )
    return batch


def _expire_leases(conn, project_id: UUID, batch_id: UUID) -> None:
    conn.execute(
        """with tick as materialized (select clock_timestamp() as observed_at)
        update worker_attempt a set status = 'expired', finished_at = tick.observed_at from tick
        where a.project_id = %s and a.batch_id = %s
            and a.status = 'leased' and a.expires_at <= tick.observed_at""",
        (project_id, batch_id),
    )


def claim_task(
    conn, project_id: UUID, batch_id: UUID, lease_seconds: int | float
) -> Lease | None:
    if (
        type(lease_seconds) not in (int, float)
        or not 0.000001 <= lease_seconds
        or not isfinite(lease_seconds)
    ):
        raise DomainError(
            "Worker lease must have a positive duration at database precision"
        )
    batch = _lock_batch(conn, project_id, batch_id)
    if _cancellation(conn, project_id, batch_id) is not None:
        return None
    _expire_leases(conn, project_id, batch_id)
    if not _scope_is_current(conn, batch):
        return None

    ledger = conn.execute(
        """select count(*) as used, count(*) filter (where a.status = 'leased') as reserved
        from worker_attempt a where a.project_id = %s and a.batch_id = %s""",
        (project_id, batch_id),
    ).fetchone()
    if (
        ledger["used"] >= batch["budget_units"]
        or ledger["reserved"] >= batch["max_workers"]
    ):
        return None

    task = conn.execute(
        """select t.id, t.input, count(a.id) + 1 as attempt_no
        from worker_task t left join worker_attempt a
            on (a.project_id, a.batch_id, a.task_id) = (t.project_id, t.batch_id, t.id)
        where t.project_id = %s and t.batch_id = %s and t.claim_revision_id is null
        group by t.id, t.input, t.position
        having count(a.id) < %s and count(*) filter (where a.status = 'leased') = 0
        order by t.position limit 1""",
        (project_id, batch_id, MAX_ATTEMPTS),
    ).fetchone()
    if task is None:
        return None
    attempt_id = uuid4()
    timing = conn.execute(
        """with tick as materialized (select clock_timestamp() as observed_at)
        insert into worker_attempt
            (project_id, batch_id, task_id, id, attempt_no, leased_at, expires_at, status)
        select %s, %s, %s, %s, %s, observed_at, observed_at + %s * interval '1 second', 'leased'
        from tick
        returning expires_at""",
        (
            project_id,
            batch_id,
            task["id"],
            attempt_id,
            task["attempt_no"],
            lease_seconds,
        ),
    ).fetchone()
    return Lease(
        task["id"], attempt_id, task["input"], timing["expires_at"], task["attempt_no"]
    )


def verify_lease(conn, project_id: UUID, batch_id: UUID, lease: Lease) -> dict:
    batch = _lock_batch(conn, project_id, batch_id)
    attempt = conn.execute(
        """select a.expires_at, a.attempt_no
        from worker_attempt a join worker_task t
            on (t.project_id, t.batch_id, t.id) = (a.project_id, a.batch_id, a.task_id)
        where a.project_id = %s and a.batch_id = %s and a.task_id = %s and a.id = %s
            and a.status = 'leased' and a.expires_at > clock_timestamp()
            and t.claim_revision_id is null and t.input = %s""",
        (
            project_id,
            batch_id,
            lease.task_id,
            lease.attempt_id,
            Jsonb(lease.task_input),
        ),
    ).fetchone()
    if (
        attempt is None
        or attempt["attempt_no"] != lease.attempt_no
        or attempt["expires_at"] != lease.expires_at
    ):
        raise LeaseLost(
            "Worker lease is expired, settled, or no longer matches the task"
        )
    if not _scope_is_current(conn, batch):
        raise LeaseLost("The scope for this worker lease was superseded")
    return batch


def finish_attempt(
    conn, project_id: UUID, batch_id: UUID, lease: Lease, claim_revision_id: UUID | None
) -> None:
    batch = verify_lease(conn, project_id, batch_id, lease)
    if (
        claim_revision_id is not None
        and not conn.execute(
            """select 1 from claim_revision
        where project_id = %s and run_id = %s and id = %s""",
            (project_id, batch["run_id"], claim_revision_id),
        ).fetchone()
    ):
        raise DomainError("Worker result does not belong to this run")

    settled = conn.execute(
        """with tick as materialized (select clock_timestamp() as observed_at)
        update worker_attempt a set status = %s, finished_at = tick.observed_at from tick
        where a.project_id = %s and a.batch_id = %s and a.task_id = %s and a.id = %s
          and a.status = 'leased' and a.expires_at > tick.observed_at returning a.id""",
        (
            "succeeded" if claim_revision_id is not None else "failed",
            project_id,
            batch_id,
            lease.task_id,
            lease.attempt_id,
        ),
    ).fetchone()
    if settled is None:
        raise LeaseLost("Worker lease expired before settlement")
    if claim_revision_id is not None:
        conn.execute(
            """update worker_task set claim_revision_id = %s
            where project_id = %s and batch_id = %s and id = %s""",
            (claim_revision_id, project_id, batch_id, lease.task_id),
        )


def _cancellation(conn, project_id: UUID, batch_id: UUID) -> dict | None:
    return conn.execute(
        "select * from worker_cancellation where project_id = %s and batch_id = %s",
        (project_id, batch_id),
    ).fetchone()


def cancel_batch(conn, project_id: UUID, batch_id: UUID, reason: str) -> dict:
    _lock_batch(conn, project_id, batch_id)
    reason = reason.strip()
    if not reason or len(reason) > 512 or "\x00" in reason:
        raise DomainError("Give a cancellation reason of 1–512 characters")
    previous = _cancellation(conn, project_id, batch_id)
    if previous is not None:
        return previous
    incomplete = conn.execute(
        """select 1 from worker_task where project_id = %s and batch_id = %s
           and claim_revision_id is null limit 1""",
        (project_id, batch_id),
    ).fetchone()
    if incomplete is None:
        raise DomainError("This worker batch has already completed")
    conn.execute(
        """with tick as materialized (select clock_timestamp() as observed_at)
        update worker_attempt a set finished_at = tick.observed_at,
            status = case when a.expires_at <= tick.observed_at then 'expired' else 'cancelled' end
        from tick where a.project_id = %s and a.batch_id = %s and a.status = 'leased'""",
        (project_id, batch_id),
    )
    return conn.execute(
        "insert into worker_cancellation (project_id, batch_id, reason) values (%s, %s, %s) returning *",
        (project_id, batch_id, reason),
    ).fetchone()


def batch_status(conn, project_id: UUID, batch_id: UUID) -> dict:
    rows = _batch_rows(conn, project_id, batch_id)
    if not rows:
        raise DomainError("Worker batch not found")
    counts = Counter()
    cancellation = _cancellation(conn, project_id, batch_id)
    attempts = []
    for task_id, task_rows in groupby(rows, key=lambda row: row["task_id"]):
        if task_id is None:
            continue
        task = list(task_rows)
        task_attempts = [row for row in task if row["attempt_id"] is not None]
        attempts.extend(_attempt_record(row) for row in task_attempts)
        if task[0]["claim_revision_id"] is not None:
            counts["completed"] += 1
        elif cancellation is not None:
            counts["cancelled"] += 1
        elif any(row["effective_status"] == "leased" for row in task_attempts):
            counts["active"] += 1
        elif len(task_attempts) < MAX_ATTEMPTS:
            counts["pending"] += 1
        else:
            counts["failed"] += 1

    reserved = sum(attempt["effective_status"] == "leased" for attempt in attempts)
    return {
        **{field: rows[0][field] for field in _BATCH_FIELDS},
        "task_count": counts.total(),
        "completed_tasks": counts["completed"],
        "active_tasks": counts["active"],
        "pending_tasks": counts["pending"],
        "failed_tasks": counts["failed"],
        "cancelled_tasks": counts["cancelled"],
        "cancellation": cancellation,
        "reserved_units": reserved,
        "spent_units": len(attempts) - reserved,
        "attempts": attempts,
    }


_BATCH_FIELDS = (
    "project_id",
    "id",
    "scope_id",
    "run_id",
    "snapshot_id",
    "budget_units",
    "max_workers",
    "created_at",
)


def _batch_rows(conn, project_id: UUID, batch_id: UUID) -> list[dict]:
    # Report elapsed leases even before another dispatch persists their expiry.
    return conn.execute(
        """with tick as materialized (select clock_timestamp() as observed_at)
        select b.*, t.id as task_id, t.position, t.input as task_input,
            t.claim_revision_id, c.run_id as claim_run_id,
            a.id as attempt_id, a.attempt_no, a.leased_at, a.expires_at, a.status, a.finished_at,
            case when a.status = 'leased' and a.expires_at <= tick.observed_at then 'expired'
                 else a.status end as effective_status
        from worker_batch b cross join tick
        left join worker_task t on (t.project_id, t.batch_id) = (b.project_id, b.id)
        left join worker_attempt a
            on (a.project_id, a.batch_id, a.task_id) = (t.project_id, t.batch_id, t.id)
        left join claim_revision c on (c.project_id, c.id) = (t.project_id, t.claim_revision_id)
        where b.project_id = %s and b.id = %s order by t.position, a.attempt_no""",
        (project_id, batch_id),
    ).fetchall()


def _attempt_record(row: dict) -> dict:
    return {
        "project_id": row["project_id"],
        "batch_id": row["id"],
        "id": row["attempt_id"],
        **{
            field: row[field]
            for field in (
                "task_id",
                "attempt_no",
                "leased_at",
                "expires_at",
                "status",
                "finished_at",
                "effective_status",
            )
        },
    }


def _validate_task_history(task: list[dict], expected_claim_id: UUID) -> None:
    recorded_attempts = [row for row in task if row["attempt_id"] is not None]
    previous = None
    for expected_no, row in enumerate(recorded_attempts, start=1):
        if (
            row["attempt_no"] != expected_no
            or row["leased_at"] < row["created_at"]
            or previous is not None
            and (
                previous["status"] not in ("failed", "expired")
                or previous["finished_at"] > row["leased_at"]
            )
        ):
            raise DomainError("Invalid worker attempt sequence")
        previous = row

    completed = task[0]["claim_revision_id"] is not None
    succeeded = previous is not None and previous["status"] == "succeeded"
    if (
        completed != succeeded
        or completed
        and (
            task[0]["claim_run_id"] != task[0]["run_id"]
            or task[0]["claim_revision_id"] != expected_claim_id
        )
    ):
        raise DomainError(
            "Worker task completion does not match its run or attempt history"
        )


def _validate_batch_history(rows: list[dict], cancellation: dict | None) -> None:
    attempts = [row for row in rows if row["attempt_id"] is not None]
    batch = rows[0]
    if cancellation is None:
        if any(row["status"] == "cancelled" for row in attempts):
            raise DomainError(
                "Cancelled worker attempt is missing its batch cancellation"
            )
    elif (
        cancellation["recorded_at"] < batch["created_at"]
        or all(row["claim_revision_id"] is not None for row in rows)
        or any(
            row["finished_at"] is None
            or row["finished_at"] > cancellation["recorded_at"]
            for row in attempts
        )
    ):
        raise DomainError("Worker cancellation does not match settled batch history")
    if (
        len(attempts) > batch["budget_units"]
        or sum(row["status"] == "leased" for row in attempts) > batch["max_workers"]
    ):
        raise DomainError(
            "Worker attempt history exceeds approved budget or concurrency"
        )

    intervals = []
    for row in attempts:
        start = row["leased_at"]
        end = (
            row["finished_at"]
            if row["status"] in ("succeeded", "failed", "cancelled")
            else row["expires_at"]
        )
        if start < end:
            intervals.extend(((start, 1), (end, -1)))
    active = 0
    for _, delta in sorted(intervals):
        active += delta
        if active > batch["max_workers"]:
            raise DomainError("Worker attempt history exceeds approved concurrency")

    case_ids = set()
    for position, (task_id, task_rows) in enumerate(
        groupby(rows, key=lambda row: row["task_id"])
    ):
        if task_id is None:
            raise DomainError("A worker batch requires at least one task")
        task = list(task_rows)
        if task[0]["position"] != position:
            raise DomainError("Worker task positions are not contiguous")
        candidate = parse_candidate(task[0]["task_input"])
        if candidate.case_id in case_ids or task_id != uuid5(
            batch["id"], candidate.case_id
        ):
            raise DomainError("Worker task ID does not match a unique candidate case")
        case_ids.add(candidate.case_id)
        _validate_task_history(task, uuid5(batch["run_id"], candidate.identity()))


def validate_queue_history(conn, project_id: UUID) -> None:
    """Validate the replayable queue and cost ledger for a private research bundle."""
    batches = conn.execute(
        "select id from worker_batch where project_id = %s", (project_id,)
    ).fetchall()
    for batch in batches:
        _validate_batch_history(
            _batch_rows(conn, project_id, batch["id"]),
            _cancellation(conn, project_id, batch["id"]),
        )
