"""Lease fencing, provider and network reservations, and state transitions for live research."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from ..events import record_event
from ..store import DomainError, ProjectUnavailable
from .repository import ACTIVE_RUNS, BASE_PHASES, PHASES, enqueue, require_investigation

LEASE_SECONDS = 240
MAX_CAPTURE_ATTEMPTS = 2
NETWORK_LIMIT = "Network request limit reached"


class NetworkLimit(DomainError):
    """The approved HTTP request budget has been exhausted."""


class LeaseLost(Exception):
    """The task has stopped owning the right to commit results."""


def open_run(conn, owner, run_id) -> dict | None:
    return conn.execute(
        """select r.*, s.scope, s.roles,
                  coalesce(pol.propose_follow_ups, false) as propose_follow_ups,
                  pol.max_network_requests,
                  pol.parent_run_id, pol.stop_code
           from live_dispatchable_run r
           join live_scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
           join project p on p.id = r.project_id
           left join saved_investigation i on i.project_id = p.id
           left join live_run_policy pol on (pol.project_id, pol.run_id) = (r.project_id, r.id)
           where r.id = %s and p.owner = %s and i.deleted_at is null""",
        (run_id, owner),
    ).fetchone()


def locked_run(conn, owner, run):
    try:
        require_investigation(conn, owner, run["project_id"], write=True)
    except ProjectUnavailable:
        return None
    current = open_run(conn, owner, run["id"])
    return current if current and current["status"] in ACTIVE_RUNS else None


def phase_provider(roles: dict, phase: str) -> str | None:
    if phase == "reassessment":
        return roles.get("planning")
    return roles.get(phase)


def claim(conn, owner, run, phase) -> list[dict]:
    with conn.transaction():
        current = locked_run(conn, owner, run)
        if current is None or current["phase"] != phase:
            return []
        project_id = run["project_id"]
        expired = conn.execute(
            """select id, lease, kind, attempts from live_task where run_id = %s
               and status = 'running' and lease_until <= clock_timestamp()""",
            (run["id"],),
        ).fetchall()
        for task in expired:
            capture = task["kind"] == "capture"
            status = (
                "queued"
                if capture and task["attempts"] < MAX_CAPTURE_ATTEMPTS
                else ("failed" if capture else "uncertain")
            )
            error = (
                "Lease expired during capture"
                if capture
                else "Provider outcome and charge unknown"
            )
            conn.execute(
                """update live_attempt set status = %s, error = %s, finished_at = clock_timestamp()
                   where lease = %s""",
                ("expired" if capture else "uncertain", error, task["lease"]),
            )
            conn.execute(
                """update live_task set status = %s, error = %s, lease = null, lease_until = null
                   where id = %s""",
                (status, error, task["id"]),
            )
        if current["status"] == "queued":
            conn.execute(
                "update live_run set status = 'running' where id = %s", (run["id"],)
            )
        running = conn.execute(
            "select count(*) as count from live_task where run_id = %s and status = 'running'",
            (run["id"],),
        ).fetchone()["count"]
        available = max(0, current["workers"] - running)
        waiting = conn.execute(
            """select * from live_task where run_id = %s and kind = %s and status = 'queued'
               order by input_key, id limit %s""",
            (run["id"], phase, available),
        ).fetchall()
        provider = phase_provider(current["roles"], phase)
        budget_rejected = False
        if provider and current["max_calls"] is not None:
            used = conn.execute(
                """select count(*) as count from live_attempt a join live_task t on t.id = a.task_id
                   where t.run_id = %s and a.provider is not null""",
                (run["id"],),
            ).fetchone()["count"]
            remaining = max(0, current["max_calls"] - used)
            if remaining == 0:
                cancelled = conn.execute(
                    """update live_task set status = 'cancelled', error = 'Provider call limit reached'
                       where run_id = %s and kind = %s and status = 'queued'""",
                    (run["id"], phase),
                )
                budget_rejected = cancelled.rowcount > 0
            waiting = waiting[:remaining]
        claimed = []
        for task in waiting:
            lease = uuid4()
            leased = conn.execute(
                """update live_task set status = 'running', attempts = attempts + 1, error = null,
                       lease = %s, lease_until = clock_timestamp() + make_interval(secs => %s)
                   where id = %s returning *""",
                (lease, LEASE_SECONDS, task["id"]),
            ).fetchone()
            conn.execute(
                """insert into live_attempt (project_id, task_id, lease, number, status, provider, network_requests)
                   values (%s, %s, %s, %s, 'running', %s, %s)""",
                (
                    project_id,
                    task["id"],
                    lease,
                    leased["attempts"],
                    provider,
                    0 if phase == "capture" else None,
                ),
            )
            claimed.append(leased)
        if expired or waiting or current["status"] == "queued" or budget_rejected:
            record_event(conn, project_id, "workspace_changed")
        return claimed


def owns_lease(conn, owner, run, task) -> bool:
    return (
        locked_run(conn, owner, run) is not None
        and conn.execute(
            """select 1 from live_task where id = %s and status = 'running' and lease = %s
           and lease_until > clock_timestamp()""",
            (task["id"], task["lease"]),
        ).fetchone()
        is not None
    )


def reserve_request(conn, owner, run, task) -> None:
    """Debit the current attempt under the same project lock used to cancel runs."""
    with conn.transaction():
        if not owns_lease(conn, owner, run, task):
            raise LeaseLost
        if run["max_network_requests"] is not None:
            used = conn.execute(
                """select coalesce(sum(coalesce(a.network_requests, 1)), 0) as used
                   from live_attempt a join live_task t on t.id = a.task_id
                   where t.run_id = %s and t.kind = 'capture'""",
                (run["id"],),
            ).fetchone()["used"]
            if used >= run["max_network_requests"]:
                raise NetworkLimit(NETWORK_LIMIT)
        conn.execute(
            """update live_attempt set network_requests = coalesce(network_requests, 0) + 1
               where lease = %s""",
            (task["lease"],),
        )


def finish(conn, task, *, status, result=None, error=None, usage=None):
    updated = conn.execute(
        """update live_task set status = %s, result = %s, error = %s,
               lease = null, lease_until = null
           where id = %s and status = 'running' and lease = %s
                 and lease_until > clock_timestamp()""",
        (
            status,
            Jsonb(result) if result is not None else None,
            error,
            task["id"],
            task["lease"],
        ),
    )
    if updated.rowcount != 1:
        raise LeaseLost
    conn.execute(
        """update live_attempt set status = %s, error = %s, usage = %s,
               finished_at = clock_timestamp() where lease = %s""",
        (status, error, Jsonb(usage) if usage is not None else None, task["lease"]),
    )
    record_event(conn, task["project_id"], "workspace_changed")


def advance(conn, owner, run, phase) -> dict:
    with conn.transaction():
        current = locked_run(conn, owner, run)
        if current is None or current["phase"] != phase:
            return {"progressed": False}
        if conn.execute(
            """select 1 from live_task where run_id = %s and kind = %s
               and status in ('running', 'queued') limit 1""",
            (run["id"], phase),
        ).fetchone():
            return {"progressed": False}
        active_phases = PHASES if current["propose_follow_ups"] else BASE_PHASES
        if phase != active_phases[-1]:
            next_phase = active_phases[active_phases.index(phase) + 1]
            conn.execute(
                "update live_run set phase = %s where id = %s",
                (next_phase, run["id"]),
            )
            if next_phase == "reassessment":
                enqueue(
                    conn,
                    run["project_id"],
                    run["id"],
                    "reassessment",
                    str(run["id"]),
                    {"run_id": str(run["id"])},
                )
        else:
            gaps = conn.execute(
                """select count(*) as count from live_task where run_id = %s and (
                       status in ('failed', 'uncertain', 'cancelled')
                       or result @> '{"coverage_gap":true}')""",
                (run["id"],),
            ).fetchone()["count"]
            proposals = conn.execute(
                """select count(*) as count from live_follow_up_proposal
                   where project_id = %s and run_id = %s""",
                (run["project_id"], run["id"]),
            ).fetchone()["count"]
            call_capped = conn.execute(
                """select 1 from live_task where run_id = %s and status = 'cancelled'
                   and error = 'Provider call limit reached' limit 1""",
                (run["id"],),
            ).fetchone()
            net_capped = conn.execute(
                """select 1 from live_task where run_id = %s and status = 'cancelled'
                   and error = 'Network request limit reached' limit 1""",
                (run["id"],),
            ).fetchone()
            status = "partial" if gaps else "completed"
            if proposals:
                stop_code = "follow_up_proposed"
                reason = (
                    f"Proposed {proposals} follow-up "
                    f"{'search' if proposals == 1 else 'searches'} awaiting approval"
                    + (f" ({gaps} coverage gaps)" if gaps else "")
                )
            elif call_capped:
                stop_code = "provider_call_limit"
                reason = f"Stopped at provider call limit with {gaps} coverage gaps"
            elif net_capped:
                stop_code = "network_request_limit"
                reason = f"Stopped at network request limit with {gaps} coverage gaps"
            elif gaps:
                stop_code = "coverage_gaps"
                reason = f"Approved queries finished with {gaps} coverage gaps"
            else:
                stop_code = "completed"
                reason = "Approved queries finished"
            conn.execute(
                """update live_run_policy set stop_code = %s
                   where project_id = %s and run_id = %s""",
                (stop_code, run["project_id"], run["id"]),
            )
            conn.execute(
                """update live_run set status = %s, reason = %s,
                       finished_at = clock_timestamp() where id = %s""",
                (status, reason, run["id"]),
            )
        record_event(conn, run["project_id"], "workspace_changed")
        return {"progressed": True}
