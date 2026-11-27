"""Propose, approve and run one bounded follow-up at a time."""

from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid5

from ..evidence.capture import capture
from ..events import record_event
from ..findings import eligible_findings, inspect_evidence
from ..store import (
    DomainError,
    approved_scope,
    connect,
    require_local_database,
    require_project,
)
from ..workers.local import WorkerInputUnavailable, queue_capture, work_local
from ..workers.queue import batch_status
from .catalog import BRANCHES, SUBJECT, WORK
from .records import record_stop


STOP_DETAILS = {
    "depth_limit": "Reached the approved follow-up depth.",
    "budget_limit": "The remaining approved budget cannot fund another task.",
    "scope_changed": "The expansion's approved scope was superseded.",
    "scope_violation": "The fixture has no candidates for this approved question.",
    "diminishing_returns": "The completed follow-up found no new supported financing facts.",
    "exhausted": "The bundled fixture has no further branches for this question.",
    "anchor_unavailable": "The evidence behind the anchor finding is no longer eligible.",
    "source_unavailable": "The approved follow-up fixture is unavailable.",
    "attempts_exhausted": "The worker attempt limit was reached before all tasks completed.",
}


def _plan(conn, project_id, plan_id):
    row = conn.execute(
        "select * from expansion_plan where project_id = %s and id = %s",
        (project_id, plan_id),
    ).fetchone()
    if row is None:
        raise DomainError("Expansion plan not found or access denied")
    return row


def _step(conn, project_id, step_id):
    row = conn.execute(
        """select f.*, q.prompt from expansion_follow_up f
        join question q on (q.project_id, q.id) = (f.project_id, f.question_id)
        where f.project_id = %s and f.id = %s""",
        (project_id, step_id),
    ).fetchone()
    if row is None:
        raise DomainError("Follow-up question not found or access denied")
    return row


def _state(conn, plan):
    identity = (plan["project_id"], plan["id"])
    follow_ups = conn.execute(
        """select f.*, q.prompt from expansion_follow_up f
        join question q on (q.project_id, q.id) = (f.project_id, f.question_id)
        where f.project_id = %s and f.plan_id = %s order by f.depth""",
        identity,
    ).fetchall()
    usage = conn.execute(
        """with tick as materialized (select clock_timestamp() as at)
        select count(*) as used, count(*) filter (where a.status = 'leased' and a.expires_at > tick.at) as reserved
        from expansion_follow_up f join worker_attempt a
          on (a.project_id, a.batch_id) = (f.project_id, f.batch_id) cross join tick
        where f.project_id = %s and f.plan_id = %s""",
        identity,
    ).fetchone()
    stop = conn.execute(
        "select * from expansion_stop where project_id = %s and plan_id = %s", identity
    ).fetchone()
    return {
        **plan,
        "follow_ups": follow_ups,
        "stop": stop,
        "spent_units": usage["used"] - usage["reserved"],
        "reserved_units": usage["reserved"],
        "remaining_units": plan["budget_units"] - usage["used"],
    }


def expansion_status(conn, owner: str, project_id: UUID, plan_id: UUID) -> dict:
    require_project(conn, owner, project_id, lock="read")
    return _state(conn, _plan(conn, project_id, plan_id))


def _stop(conn, plan, reason, step=None):
    record_stop(
        conn,
        plan["project_id"],
        plan["id"],
        step["id"] if step else None,
        reason,
        STOP_DETAILS[reason],
    )
    return _state(conn, plan)


def _propose(conn, plan, depth, parent_id=None):
    branch = BRANCHES[depth - 1]
    step_id = uuid5(plan["id"], branch.key)
    question_id = uuid5(step_id, "question")
    conn.execute(
        "insert into question (project_id, id, scope_id, prompt) values (%s, %s, %s, %s)",
        (plan["project_id"], question_id, plan["scope_id"], branch.prompt),
    )
    conn.execute(
        """insert into expansion_follow_up (project_id, id, plan_id, scope_id, parent_id, question_id, depth, branch_key)
        values (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            plan["project_id"],
            step_id,
            plan["id"],
            plan["scope_id"],
            parent_id,
            question_id,
            depth,
            branch.key,
        ),
    )
    record_event(conn, plan["project_id"], "workspace_changed")


def start_expansion(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    anchor_id: UUID,
    depth: int,
    budget: int,
    workers: int,
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    if (
        not 0 <= depth <= len(BRANCHES)
        or not 0 <= budget <= 32767
        or not 1 <= workers <= 3
    ):
        raise DomainError(
            "Expansion requires depth 0–3, budget 0–32767, and one to three workers"
        )
    scope_id = approved_scope(conn, project_id)
    inspect_evidence(conn, artifacts, owner, project_id, anchor_id)
    anchor = conn.execute(
        """select c.subject_id, c.work_id from claim_revision c
        join entity s on (s.project_id, s.id) = (c.project_id, c.subject_id)
        join entity w on (w.project_id, w.id) = (c.project_id, c.work_id)
        where c.project_id = %s and c.scope_id = %s and c.id = %s and s.name = %s and w.name = %s""",
        (project_id, scope_id, anchor_id, SUBJECT, WORK),
    ).fetchone()
    if anchor is None:
        raise DomainError(
            "No offline expansion branch is available for that finding's subject and work"
        )
    plan_id = uuid5(scope_id, f"fixture-expansion-v1:{anchor_id}")
    plan = conn.execute(
        """insert into expansion_plan (project_id, id, scope_id, anchor_claim_id, subject_id, work_id,
                                      max_depth, budget_units, max_workers)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (project_id, id) do nothing returning *""",
        (
            project_id,
            plan_id,
            scope_id,
            anchor_id,
            anchor["subject_id"],
            anchor["work_id"],
            depth,
            budget,
            workers,
        ),
    ).fetchone()
    if plan is None:
        plan = _plan(conn, project_id, plan_id)
        if (depth, budget, workers) != (
            plan["max_depth"],
            plan["budget_units"],
            plan["max_workers"],
        ):
            raise DomainError(
                "This anchor already has an expansion plan with different limits"
            )
        return _state(conn, plan)
    if depth == 0:
        return _stop(conn, plan, "depth_limit")
    if budget == 0:
        return _stop(conn, plan, "budget_limit")
    _propose(conn, plan, 1)
    return _state(conn, plan)


def _guard(conn, artifacts, owner, plan, step, state):
    if state["stop"] is not None or step["completed_at"] is not None:
        return state
    project_id = plan["project_id"]
    if approved_scope(conn, project_id) != plan["scope_id"]:
        return _stop(conn, plan, "scope_changed", step)
    try:
        inspect_evidence(conn, artifacts, owner, project_id, plan["anchor_claim_id"])
    except DomainError:
        return _stop(conn, plan, "anchor_unavailable", step)
    return None


def approve_follow_up(
    conn, artifacts, owner: str, project_id: UUID, step_id: UUID
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    step = _step(conn, project_id, step_id)
    plan = _plan(conn, project_id, step["plan_id"])
    stopped = _guard(conn, artifacts, owner, plan, step, _state(conn, plan))
    if stopped is not None:
        return stopped
    changed = conn.execute(
        """update expansion_follow_up set approved_at = statement_timestamp()
        where project_id = %s and id = %s and approved_at is null returning id""",
        (project_id, step_id),
    ).fetchone()
    if changed is not None:
        record_event(conn, project_id, "workspace_changed")
    return _state(conn, plan)


def _prepare_run(conn, artifacts, owner, plan, step):
    state = _state(conn, plan)
    stopped = _guard(conn, artifacts, owner, plan, step, state)
    if stopped is not None:
        return stopped, None
    if step["approved_at"] is None:
        raise DomainError("Approve this follow-up question before running it")

    branch = BRANCHES[step["depth"] - 1]
    if (
        step["scope_id"] != plan["scope_id"]
        or step["branch_key"] != branch.key
        or step["prompt"] != branch.prompt
    ):
        return _stop(conn, plan, "scope_violation", step), None
    if step["batch_id"] is not None:
        return state, step["batch_id"]
    try:
        source = capture(branch.manifest)
    except (OSError, DomainError):
        return _stop(conn, plan, "source_unavailable", step), None
    candidates = tuple(
        candidate
        for candidate in source.candidates
        if (candidate.subject, candidate.work, candidate.predicate)
        == (SUBJECT, WORK, branch.predicate)
    )
    if not candidates:
        return _stop(conn, plan, "scope_violation", step), None
    if state["remaining_units"] < len(candidates):
        return _stop(conn, plan, "budget_limit", step), None
    try:
        with conn.transaction():
            batch = queue_capture(
                conn,
                artifacts,
                owner,
                plan["project_id"],
                replace(source, candidates=candidates),
                plan["max_workers"],
                state["remaining_units"],
                question_id=step["question_id"],
                question_prompt=step["prompt"],
            )
            conn.execute(
                "update expansion_follow_up set batch_id = %s where project_id = %s and id = %s",
                (batch["id"], plan["project_id"], step["id"]),
            )
    except (OSError, DomainError):
        return _stop(conn, plan, "source_unavailable", step), None
    return state, batch["id"]


def _fact_key(finding):
    return tuple(
        finding[field]
        for field in (
            "canonical_subject_id",
            "canonical_work_id",
            "predicate",
            "event_state",
            "event_on",
            "currency",
            "unit",
            "amount_kind",
            "amount",
        )
    )


def _novel_findings(conn, artifacts, owner, project_id, batch):
    previous = {
        _fact_key(finding)
        for finding in eligible_findings(
            conn,
            artifacts,
            owner,
            project_id,
            known_at=batch["created_at"],
        )
    }
    result_ids = {
        row["claim_revision_id"]
        for row in conn.execute(
            "select claim_revision_id from worker_task where project_id = %s and batch_id = %s",
            (project_id, batch["id"]),
        )
    }
    current = {
        _fact_key(finding)
        for finding in eligible_findings(conn, artifacts, owner, project_id)
        if finding["claim_revision_id"] in result_ids
    }
    return len(current - previous)


def _finish_run(conn, artifacts, owner, plan, step, input_unavailable):
    state = _state(conn, plan)
    stopped = _guard(conn, artifacts, owner, plan, step, state)
    if stopped is not None:
        return stopped
    if input_unavailable:
        return _stop(conn, plan, "source_unavailable", step)
    project_id = plan["project_id"]
    batch = batch_status(conn, project_id, step["batch_id"])
    if batch["active_tasks"]:
        return state
    if batch["completed_tasks"] != batch["task_count"]:
        if batch["pending_tasks"] and state["remaining_units"] == 0:
            return _stop(conn, plan, "budget_limit", step)
        if batch["failed_tasks"]:
            return _stop(conn, plan, "attempts_exhausted", step)
        return state

    new_count = _novel_findings(conn, artifacts, owner, project_id, batch)
    conn.execute(
        """update expansion_follow_up set completed_at = statement_timestamp(), new_findings = %s
        where project_id = %s and id = %s""",
        (new_count, project_id, step["id"]),
    )
    if new_count == 0:
        return _stop(conn, plan, "diminishing_returns", step)
    if step["depth"] == len(BRANCHES):
        return _stop(conn, plan, "exhausted", step)
    if step["depth"] == plan["max_depth"]:
        return _stop(conn, plan, "depth_limit", step)
    if state["remaining_units"] == 0:
        return _stop(conn, plan, "budget_limit", step)
    _propose(conn, plan, step["depth"] + 1, step["id"])
    return _state(conn, plan)


def run_follow_up(
    dsn: str,
    artifacts,
    owner: str,
    project_id: UUID,
    step_id: UUID,
    *,
    adapter: str = "native",
    mock_responses: Path | None = None,
) -> dict:
    require_local_database(dsn)
    with connect(dsn) as conn:
        with conn.transaction():
            require_project(conn, owner, project_id, lock="write")
            step = _step(conn, project_id, step_id)
            plan = _plan(conn, project_id, step["plan_id"])
            state, batch_id = _prepare_run(conn, artifacts, owner, plan, step)
        if batch_id is None:
            return state

        unavailable = False
        try:
            work_local(
                dsn,
                artifacts,
                owner,
                project_id,
                batch_id,
                follow_up_id=step_id,
                recover=True,
                adapter=adapter,
                mock_responses=mock_responses,
            )
        except WorkerInputUnavailable:
            unavailable = True

        with conn.transaction():
            require_project(conn, owner, project_id, lock="write")
            step = _step(conn, project_id, step_id)
            return _finish_run(conn, artifacts, owner, plan, step, unavailable)
