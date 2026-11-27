"""Review and locally authorize active work recovered from a private backup."""

import json
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field

from ..events import record_event
from ..store import DomainError, connect
from .contracts import Contract, Scope
from .repository import ACTIVE_RUNS, PHASES, require_investigation
from .settings_web import lock_settings


class ResumeApproval(Contract):
    review_token: str = Field(pattern=r"^[0-9a-f]{64}$")


def _review_plan(conn, run):
    run_id = run["run_id"]
    tasks = conn.execute(
        """select t.kind as phase, t.status,
                  case when t.kind in ('extraction','verification') and s.id is null
                       then '{}'::jsonb else t.input end as input,
                  case when t.kind in ('extraction','verification') then
                       coalesce(case when s.id is not null then c.claim->>'statement' end,
                                s.locator, 'Evidence unavailable')
                       else coalesce(t.input->>'query', t.input->>'url', t.input_key) end as label
           from live_task t
           left join live_candidate c on t.kind = 'verification'
             and c.project_id = t.project_id and c.id::text = t.input_key
           left join evidence_item e on (e.project_id, e.id) = (c.project_id, c.evidence_id)
           left join live_available_source s on s.project_id = t.project_id and
             ((t.kind = 'extraction' and s.id::text = t.input_key) or s.id = e.snapshot_id)
           where t.run_id = %s and t.status in ('queued', 'running')
           order by t.kind, t.input_key, t.id""",
        (run_id,),
    ).fetchall()
    usage = conn.execute(
        """select count(a.provider) as used_calls,
                  coalesce(sum(coalesce(a.network_requests, 1)) filter
                    (where t.kind = 'capture'), 0)::bigint as used_network_requests
           from live_task t join live_attempt a on a.task_id = t.id where t.run_id = %s""",
        (run_id,),
    ).fetchone()
    plan = {
        "run_id": str(run_id),
        "phase": run["phase"],
        "scope": run["scope"],
        "providers": run["roles"],
        "workers": run["workers"],
        "propose_follow_ups": run["propose_follow_ups"],
        "tasks": tasks,
        "budget": {
            "max_calls": run["max_calls"],
            "max_network_requests": run["max_network_requests"],
            **usage,
        },
    }
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    return {
        **plan,
        "review_token": sha256(run["review_id"].bytes + encoded).hexdigest(),
    }


def _pending(conn, project_id):
    return conn.execute(
        """select h.review_id, r.id as run_id, r.phase, r.workers, r.max_calls, s.scope, s.roles,
                  p.max_network_requests, coalesce(p.propose_follow_ups, false) as propose_follow_ups
           from live_restore_approval h join live_run r on r.id = h.run_id
           join live_scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
           left join live_run_policy p on p.run_id = r.id
           where h.project_id = %s and h.approved_at is null and r.status = any(%s)
           order by r.created_at, r.id""",
        (project_id, list(ACTIVE_RUNS)),
    ).fetchall()


def pending(conn, owner, project_id):
    with conn.transaction():
        require_investigation(conn, owner, project_id)
        return {"runs": [_review_plan(conn, run) for run in _pending(conn, project_id)]}


def approve(conn, owner, project_id, run_id, token, providers):
    with conn.transaction():
        lock_settings(conn)
        require_investigation(conn, owner, project_id, write=True)
        previous = conn.execute(
            "select approved_token from live_restore_approval where project_id = %s and run_id = %s",
            (project_id, run_id),
        ).fetchone()
        result = {"run_id": str(run_id), "approved": True}
        if (
            previous
            and previous["approved_token"]
            and previous["approved_token"] == token
        ):
            return result
        run = next(
            (r for r in _pending(conn, project_id) if r["run_id"] == run_id), None
        )
        if run is None or _review_plan(conn, run)["review_token"] != token:
            raise DomainError("Reopen the pending run and review its current plan")
        scope = Scope.model_validate(run["scope"], context={"direct_capture": True})
        remaining = PHASES[PHASES.index(run["phase"]) :]
        roles = {
            role: provider
            for role, provider in run["roles"].items()
            if (role in remaining and (role != "discovery" or scope.queries))
            or (role == "planning" and run["propose_follow_ups"])
        }
        if roles:
            providers.validate(roles, scope)
        # A source worker's lease must never authorize a callback on the destination.
        # Normal lease recovery then records uncertain calls and bounds capture retries.
        conn.execute(
            """update live_task set lease_until = least(lease_until, clock_timestamp())
               where run_id = %s and status = 'running'""",
            (run_id,),
        )
        conn.execute(
            """update live_restore_approval set approved_token = %s, approved_at = clock_timestamp()
               where project_id = %s and run_id = %s""",
            (token, project_id, run_id),
        )
        record_event(conn, project_id, "workspace_changed")
        return result


def routes(dsn, owner, providers):
    router = APIRouter(prefix="/api/live/{project}/restored-runs")

    @router.get("")
    def review_restored_runs(project: UUID):
        with connect(dsn) as conn:
            return pending(conn, owner, project)

    @router.post("/{run_id}/approve")
    def resume_restored_run(project: UUID, run_id: UUID, request: ResumeApproval):
        with connect(dsn) as conn:
            return approve(
                conn, owner, project, run_id, request.review_token, providers
            )

    return router
