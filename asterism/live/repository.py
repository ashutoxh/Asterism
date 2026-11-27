"""Investigation, approval, durable questions, follow-ups, and run transactions."""

from uuid import UUID, uuid4, uuid5

from psycopg.types.json import Jsonb

from ..events import record_event
from ..store import (
    DomainError,
    ProjectUnavailable,
    create_project,
    delete_investigation,
    require_project,
)
from .follow_ups import follow_up_plan
from .contracts import ApproveFollowUp, DismissFollowUp, Investigation, Scope, StartRun

ACTIVE_RUNS = ("queued", "running")
BASE_PHASES = ("discovery", "capture", "extraction", "verification")
PHASES = ("discovery", "capture", "extraction", "verification", "reassessment")


def catalog(conn, owner: str) -> dict:
    investigations = conn.execute(
        """select p.id, p.title, p.created_at, l.question, l.keywords,
                  'live' as mode
           from project p
           join live_investigation l on l.project_id = p.id
           left join saved_investigation s on s.project_id = p.id
           where p.owner = %s and s.deleted_at is null
           order by p.created_at desc, p.id desc""",
        (owner,),
    ).fetchall()
    return {
        "investigations": investigations,
        "default_id": investigations[0]["id"] if investigations else None,
        "live_available": True,
    }


def create(conn, owner: str, request: Investigation) -> dict:
    with conn.transaction():
        project_id = create_project(conn, owner, request.title)["project_id"]
        conn.execute(
            "insert into live_investigation (project_id, question, keywords) values (%s, %s, %s)",
            (project_id, request.question, request.keywords),
        )
    return {"id": project_id, "mode": "live", **request.model_dump()}


def require_investigation(conn, owner: str, project_id: UUID, *, write=False) -> dict:
    project = require_project(
        conn, owner, project_id, lock="write" if write else "read"
    )
    info = conn.execute(
        "select question, keywords from live_investigation where project_id = %s",
        (project_id,),
    ).fetchone()
    if info is None:
        raise ProjectUnavailable("Live investigation not found or access denied")
    return {**project, **info, "mode": "live"}


def enqueue(conn, project_id, run_id, kind, key, payload) -> UUID:
    row = conn.execute(
        """insert into live_task (id, project_id, run_id, kind, input_key, input)
           values (%s, %s, %s, %s, %s, %s)
           on conflict (run_id, kind, input_key) do nothing returning id""",
        (uuid4(), project_id, run_id, kind, key, Jsonb(payload)),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "select id from live_task where run_id = %s and kind = %s and input_key = %s",
            (run_id, kind, key),
        ).fetchone()
    return row["id"]


def record_preview_usage(
    conn, owner: str, project_id: UUID, provider: str, question: str, usage: dict
) -> None:
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        conn.execute(
            """insert into live_preview_usage (project_id, id, provider, question, usage)
               values (%s, %s, %s, %s, %s)""",
            (project_id, uuid4(), provider, question, Jsonb(usage or {})),
        )


def _insert_questions(
    conn, project_id: UUID, scope_id: UUID, questions: list[str]
) -> None:
    for position, prompt in enumerate(questions):
        question_id = uuid5(scope_id, f"question:{position}")
        conn.execute(
            """insert into live_question (project_id, scope_id, id, position, prompt)
               values (%s, %s, %s, %s, %s)""",
            (project_id, scope_id, question_id, position, prompt),
        )


def approval(conn, owner: str, project_id: UUID, request: StartRun) -> dict:
    scope = request.scope.model_dump(mode="json")
    roles = request.roles.model_dump()
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        existing = conn.execute(
            """select r.*, s.scope, s.roles, s.question, s.keywords,
                      coalesce(pol.propose_follow_ups, false) as propose_follow_ups,
                      coalesce(pol.max_network_requests, 50) as max_network_requests
               from live_run r
               join live_scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
               left join live_run_policy pol on (pol.project_id, pol.run_id) = (r.project_id, r.id)
               where r.project_id = %s and r.request_id = %s""",
            (project_id, request.request_id),
        ).fetchone()
        if existing:
            fields = (
                "scope",
                "roles",
                "question",
                "keywords",
                "workers",
                "max_calls",
                "propose_follow_ups",
                "max_network_requests",
            )
            supplied = {**request.model_dump(), "scope": scope, "roles": roles}
            if any(existing[field] != supplied[field] for field in fields):
                raise DomainError("This request ID belongs to a different approval")
            return existing
        if conn.execute(
            "select 1 from live_run where project_id = %s and status = any(%s)",
            (project_id, list(ACTIVE_RUNS)),
        ).fetchone():
            raise DomainError("Wait for the current run to finish or cancel it")
        scope_id = uuid4()
        conn.execute(
            """insert into live_scope (project_id, id, question, keywords, scope, roles)
               values (%s, %s, %s, %s, %s, %s)""",
            (
                project_id,
                scope_id,
                request.question,
                request.keywords,
                Jsonb(scope),
                Jsonb(roles),
            ),
        )
        run = conn.execute(
            """insert into live_run (project_id, id, scope_id, request_id, workers, max_calls)
               values (%s, %s, %s, %s, %s, %s) returning *""",
            (
                project_id,
                uuid4(),
                scope_id,
                request.request_id,
                request.workers,
                request.max_calls,
            ),
        ).fetchone()
        _insert_questions(conn, project_id, scope_id, request.scope.questions)
        conn.execute(
            """insert into live_run_policy
                  (project_id, run_id, parent_run_id, propose_follow_ups, max_network_requests)
               values (%s, %s, null, %s, %s)""",
            (
                project_id,
                run["id"],
                request.propose_follow_ups,
                request.max_network_requests,
            ),
        )
        for query in request.scope.queries:
            enqueue(
                conn,
                project_id,
                run["id"],
                "discovery",
                query.casefold(),
                {"query": query},
            )
        record_event(conn, project_id, "workspace_changed")
        return run


def approve_follow_up(
    conn,
    owner: str,
    project_id: UUID,
    proposal_id: UUID,
    request: ApproveFollowUp,
    providers,
) -> dict:
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        proposal = conn.execute(
            """select p.*, q.prompt as question_prompt, s.scope as parent_scope,
                      s.roles as parent_roles, s.keywords as parent_keywords,
                      r.workers, r.max_calls as parent_calls, pol.max_network_requests
               from live_available_proposal p
               join live_question q on (q.project_id, q.id) = (p.project_id, p.question_id)
               join live_run r on (r.project_id, r.id) = (p.project_id, p.run_id)
               join live_scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
               left join live_run_policy pol on (pol.project_id, pol.run_id) = (r.project_id, r.id)
               where p.project_id = %s and p.id = %s""",
            (project_id, proposal_id),
        ).fetchone()
        if proposal is None:
            raise ProjectUnavailable("Follow-up proposal not found or access denied")
        plan = follow_up_plan(
            proposal,
            Scope.model_validate(
                proposal["parent_scope"], context={"direct_capture": True}
            ),
            {**proposal, "max_calls": proposal["parent_calls"]},
            request,
            roles=proposal["parent_roles"],
        )
        target, scope_model = plan["target"], plan["scope"]
        roles = dict(proposal["parent_roles"])
        scope_dump = scope_model.model_dump(mode="json")
        existing = conn.execute(
            """select r.*, s.scope, pol.max_network_requests, pol.propose_follow_ups,
                      d.proposal_id, d.reason as approval_reason
               from live_run r join live_scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
               left join live_run_policy pol on (pol.project_id, pol.run_id) = (r.project_id, r.id)
               left join live_follow_up_decision d on (d.project_id, d.child_run_id) = (r.project_id, r.id)
               where r.project_id = %s and r.request_id = %s""",
            (project_id, request.request_id),
        ).fetchone()
        if existing:
            if (
                existing["proposal_id"] != proposal_id
                or existing["scope"] != scope_dump
                or existing["approval_reason"] != request.reason
                or any(
                    existing[key] != plan[key]
                    for key in (
                        "workers",
                        "max_calls",
                        "max_network_requests",
                        "propose_follow_ups",
                    )
                )
            ):
                raise DomainError("This request ID belongs to a different approval")
            return {"proposal_id": proposal_id, "decision": "approve", "run": existing}
        decided = conn.execute(
            "select * from live_follow_up_decision where project_id = %s and proposal_id = %s",
            (project_id, proposal_id),
        ).fetchone()
        if decided is not None:
            raise DomainError("This follow-up proposal has already been decided")
        if conn.execute(
            "select 1 from live_run where project_id = %s and status = any(%s)",
            (project_id, list(ACTIVE_RUNS)),
        ).fetchone():
            raise DomainError("Wait for the current run to finish or cancel it")

        needed_roles = (
            roles
            if scope_model.queries
            else {
                role: provider
                for role, provider in roles.items()
                if role != "discovery"
            }
        )
        providers.validate(needed_roles, scope_model)
        scope_id = uuid4()
        conn.execute(
            """insert into live_scope (project_id, id, question, keywords, scope, roles)
               values (%s, %s, %s, %s, %s, %s)""",
            (
                project_id,
                scope_id,
                proposal["question_prompt"],
                proposal["parent_keywords"],
                Jsonb(scope_dump),
                Jsonb(roles),
            ),
        )
        _insert_questions(conn, project_id, scope_id, scope_model.questions)
        initial_phase = "discovery" if proposal["kind"] == "query" else "capture"
        child_run = conn.execute(
            """insert into live_run
                  (project_id, id, scope_id, request_id, workers, max_calls, phase)
               values (%s, %s, %s, %s, %s, %s, %s) returning *""",
            (
                project_id,
                uuid4(),
                scope_id,
                request.request_id,
                plan["workers"],
                plan["max_calls"],
                initial_phase,
            ),
        ).fetchone()
        conn.execute(
            """insert into live_run_policy
                  (project_id, run_id, parent_run_id, propose_follow_ups, max_network_requests)
               values (%s, %s, %s, %s, %s)""",
            (
                project_id,
                child_run["id"],
                proposal["run_id"],
                plan["propose_follow_ups"],
                plan["max_network_requests"],
            ),
        )
        if proposal["kind"] == "query":
            enqueue(
                conn,
                project_id,
                child_run["id"],
                "discovery",
                target.casefold(),
                {"query": target},
            )
        else:
            enqueue(
                conn,
                project_id,
                child_run["id"],
                "capture",
                target,
                {"url": target},
            )
        sequence = record_event(conn, project_id, "workspace_changed")
        conn.execute(
            """insert into live_follow_up_decision
                  (project_id, proposal_id, sequence, decision, child_run_id, reason)
               values (%s, %s, %s, 'approve', %s, %s)""",
            (project_id, proposal_id, sequence, child_run["id"], request.reason),
        )
        return {"proposal_id": proposal_id, "decision": "approve", "run": child_run}


def dismiss_follow_up(
    conn, owner: str, project_id: UUID, proposal_id: UUID, request: DismissFollowUp
) -> dict:
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        proposal = conn.execute(
            "select id from live_available_proposal where project_id = %s and id = %s",
            (project_id, proposal_id),
        ).fetchone()
        if proposal is None:
            raise ProjectUnavailable("Follow-up proposal not found or access denied")
        decided = conn.execute(
            "select * from live_follow_up_decision where project_id = %s and proposal_id = %s",
            (project_id, proposal_id),
        ).fetchone()
        if decided is not None:
            raise DomainError("This follow-up proposal has already been decided")
        sequence = record_event(conn, project_id, "workspace_changed")
        conn.execute(
            """insert into live_follow_up_decision
                  (project_id, proposal_id, sequence, decision, child_run_id, reason)
               values (%s, %s, %s, 'dismiss', null, %s)""",
            (project_id, proposal_id, sequence, request.reason),
        )
        return {"proposal_id": proposal_id, "decision": "dismiss"}


def cancel(conn, owner: str, project_id: UUID, run_id: UUID) -> dict:
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        run = conn.execute(
            "select * from live_run where project_id = %s and id = %s",
            (project_id, run_id),
        ).fetchone()
        if run is None:
            raise ProjectUnavailable("Run not found or access denied")
        if run["status"] not in ACTIVE_RUNS:
            return run
        conn.execute(
            """update live_attempt a set status = case when a.provider is null
                       then 'cancelled' else 'uncertain' end, finished_at = clock_timestamp(),
                       error = 'Run cancelled during the attempt'
               from live_task t where t.run_id = %s and t.lease = a.lease and a.status = 'running'""",
            (run_id,),
        )
        conn.execute(
            """update live_task set status = 'cancelled', lease = null, lease_until = null
               where run_id = %s and status in ('queued', 'running')""",
            (run_id,),
        )
        conn.execute(
            """update live_run_policy set stop_code = 'cancelled'
               where project_id = %s and run_id = %s""",
            (project_id, run_id),
        )
        run = conn.execute(
            """update live_run set status = 'cancelled', reason = 'Cancelled by the investigation owner',
                   finished_at = clock_timestamp() where id = %s returning *""",
            (run_id,),
        ).fetchone()
        record_event(conn, project_id, "workspace_changed")
        return run


def delete(conn, owner: str, project_id: UUID) -> dict:
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        active = conn.execute(
            "select id from live_run where project_id = %s and status = any(%s)",
            (project_id, list(ACTIVE_RUNS)),
        ).fetchall()
        for run in active:
            cancel(conn, owner, project_id, run["id"])
        return delete_investigation(conn, owner, project_id)
