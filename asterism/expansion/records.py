"""Validate the recorded chain and work allocation for bounded expansions."""

from collections import defaultdict
from uuid import UUID, uuid5

from ..store import DomainError
from .catalog import BRANCHES, SUBJECT, WORK, Branch


def record_stop(
    conn,
    project_id: UUID,
    plan_id: UUID,
    step_id: UUID | None,
    reason: str,
    details: str,
) -> None:
    conn.execute(
        """insert into expansion_stop (project_id, id, plan_id, follow_up_id, reason, details)
        values (%s, %s, %s, %s, %s, %s) on conflict (project_id, plan_id) do nothing""",
        (project_id, uuid5(plan_id, "stop"), plan_id, step_id, reason, details),
    )


def _plan_rows(conn, project_id: UUID) -> list[dict]:
    return conn.execute(
        """select p.*, c.scope_id as anchor_scope_id, c.subject_id as anchor_subject_id,
                  c.work_id as anchor_work_id, pub.published_at as anchor_published_at,
                  subject.name as anchor_subject_name, work.name as anchor_work_name,
                  s.follow_up_id as stopped_at_follow_up, s.recorded_at as stopped_at
           from expansion_plan p
           join claim_revision c on (c.project_id, c.id) = (p.project_id, p.anchor_claim_id)
           join publication pub on (pub.project_id, pub.claim_revision_id) = (c.project_id, c.id)
           join entity subject on (subject.project_id, subject.id) = (c.project_id, c.subject_id)
           join entity work on (work.project_id, work.id) = (c.project_id, c.work_id)
           left join expansion_stop s on (s.project_id, s.plan_id) = (p.project_id, p.id)
           where p.project_id = %s""",
        (project_id,),
    ).fetchall()


def _follow_ups(conn, project_id: UUID) -> dict[UUID, list[dict]]:
    by_plan = defaultdict(list)
    for row in conn.execute(
        """select f.*, b.scope_id as batch_scope_id, b.budget_units as batch_budget,
                  b.max_workers as batch_workers, b.created_at as batch_created_at,
                  r.question_id as batch_question_id, q.prompt as question_prompt, tasks.*, attempts.*
           from expansion_follow_up f
           join question q on (q.project_id, q.scope_id, q.id) = (f.project_id, f.scope_id, f.question_id)
           left join worker_batch b on (b.project_id, b.id) = (f.project_id, f.batch_id)
           left join run r on (r.project_id, r.id) = (b.project_id, b.run_id)
           left join lateral (
               select count(*) as task_count, count(t.claim_revision_id) as completed_tasks,
                      jsonb_agg(distinct jsonb_build_array(
                          t.input ->> 'subject', t.input ->> 'work', t.input ->> 'predicate'
                      )) as task_scopes
               from worker_task t where (t.project_id, t.batch_id) = (b.project_id, b.id)
           ) tasks on true
           left join lateral (
               select count(*) as attempt_count,
                      count(*) filter (where a.status = 'leased') as leased_attempts,
                      max(a.finished_at) as last_finished_at
               from worker_attempt a where (a.project_id, a.batch_id) = (b.project_id, b.id)
           ) attempts on true
           where f.project_id = %s order by f.plan_id, f.depth""",
        (project_id,),
    ):
        by_plan[row["plan_id"]].append(row)
    return by_plan


def _validate_batch(plan: dict, step: dict, branch: Branch, spent: int) -> None:
    if (
        step["batch_scope_id"] != plan["scope_id"]
        or step["batch_question_id"] != step["question_id"]
        or step["batch_created_at"] < step["approved_at"]
        or step["task_scopes"] != [[SUBJECT, WORK, branch.predicate]]
    ):
        raise DomainError("Expansion worker batch does not match its approved question")
    if (
        spent + step["batch_budget"] > plan["budget_units"]
        or step["batch_workers"] > plan["max_workers"]
        or step["attempt_count"] > step["batch_budget"]
    ):
        raise DomainError("Expansion worker allocation exceeds plan limits")

    completed_at = step["completed_at"]
    if completed_at is not None and (
        step["task_count"] < 1
        or step["completed_tasks"] != step["task_count"]
        or step["leased_attempts"] != 0
        or step["last_finished_at"] is None
        or completed_at < max(step["batch_created_at"], step["last_finished_at"])
        or step["new_findings"] > step["completed_tasks"]
    ):
        raise DomainError(
            "Expansion follow-up completed before its worker results settled"
        )


def _validate_plan(plan: dict, steps: list[dict]) -> None:
    if (
        plan["anchor_scope_id"] != plan["scope_id"]
        or plan["anchor_subject_id"] != plan["subject_id"]
        or plan["anchor_work_id"] != plan["work_id"]
        or plan["anchor_subject_name"] != SUBJECT
        or plan["anchor_work_name"] != WORK
        or plan["anchor_published_at"] > plan["created_at"]
    ):
        raise DomainError("Expansion plan does not match its published anchor")
    if len(steps) > plan["max_depth"]:
        raise DomainError("Expansion chain exceeds its approved depth")

    previous = None
    last_activity = plan["created_at"]
    spent = 0
    question_ids = set()
    for depth, step in enumerate(steps, 1):
        branch = BRANCHES[depth - 1]
        if (
            step["depth"] != depth
            or step["branch_key"] != branch.key
            or step["question_prompt"] != branch.prompt
            or step["scope_id"] != plan["scope_id"]
            or step["question_id"] in question_ids
            or step["parent_id"] != (previous["id"] if previous else None)
            or (previous is not None and previous["completed_at"] is None)
            or step["created_at"] < last_activity
        ):
            raise DomainError(
                "Expansion follow-ups do not form an approved branch chain"
            )
        question_ids.add(step["question_id"])
        if step["batch_id"] is not None:
            _validate_batch(plan, step, branch, spent)
            spent += step["attempt_count"]
        last_activity = max(
            time
            for time in (
                step["created_at"],
                step["approved_at"],
                step["batch_created_at"],
                step["completed_at"],
            )
            if time is not None
        )
        previous = step

    if plan["stopped_at"] is not None and (
        plan["stopped_at_follow_up"] != (previous["id"] if previous else None)
        or plan["stopped_at"] < last_activity
    ):
        raise DomainError("Expansion stop does not terminate the latest recorded step")


def validate_expansion_history(conn, project_id: UUID) -> None:
    """Reject a private bundle whose expansion records contradict its work ledger."""
    steps = _follow_ups(conn, project_id)
    for plan in _plan_rows(conn, project_id):
        _validate_plan(plan, steps.get(plan["id"], []))
