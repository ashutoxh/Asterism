"""Coordinate a fixed batch of offline review tasks and publish fenced results."""

from concurrent.futures import (
    FIRST_COMPLETED,
    BrokenExecutor,
    ProcessPoolExecutor,
    wait,
)
from math import isfinite
from multiprocessing import get_context
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid5

from ..evidence.capture import Capture, capture, parse_candidate, source_capture
from ..evidence.pipeline import (
    LOCAL_FINANCING_QUESTION,
    prepare_candidate,
    stage_local_source,
    store_prepared_candidate,
)
from ..findings import inspect_evidence
from ..expansion.records import record_stop
from ..store import (
    DomainError,
    approved_scope,
    connect,
    require_local_database,
    require_project,
)
from .adapters.contract import authorize_submission, make_request
from .adapters.mock import call_mock, load_mock_responses
from .adapters.providers import ADAPTERS, decode_reply
from .queue import (
    LeaseLost,
    batch_status,
    cancel_batch,
    claim_task,
    create_batch,
    finish_attempt,
    verify_lease,
)


class WorkerInputUnavailable(DomainError):
    """An approved batch no longer has accessible, current evidence inputs."""


def queue_local(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    manifest: Path,
    workers: int,
    budget: int,
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    approved_scope(conn, project_id)
    return queue_capture(
        conn, artifacts, owner, project_id, capture(manifest), workers, budget
    )


def queue_capture(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    source: Capture,
    workers: int,
    budget: int,
    *,
    question_id: UUID | None = None,
    question_prompt: str = LOCAL_FINANCING_QUESTION,
) -> dict:
    if not 0 <= budget <= 32767 or not 1 <= workers <= 3:
        raise DomainError(
            "A fixture batch requires one to three workers and a budget of 0–32767 units"
        )
    scope = stage_local_source(
        conn,
        artifacts,
        owner,
        project_id,
        source,
        question_id=question_id,
        question_prompt=question_prompt,
    )
    batch_id = uuid5(scope["run_id"], "local-worker-batch-v1")
    tasks = [
        (uuid5(batch_id, candidate.case_id), candidate.to_input())
        for candidate in source.candidates
    ]
    create_batch(
        conn,
        project_id,
        batch_id,
        scope["scope_id"],
        scope["run_id"],
        scope["snapshot_id"],
        budget,
        workers,
        tasks,
    )
    return batch_status(conn, project_id, batch_id)


def worker_status(conn, owner: str, project_id: UUID, batch_id: UUID) -> dict:
    require_project(conn, owner, project_id, lock="read")
    return batch_status(conn, project_id, batch_id)


def cancel_local(
    conn, owner: str, project_id: UUID, batch_id: UUID, reason: str
) -> dict:
    require_project(conn, owner, project_id, lock="write")
    cancellation = cancel_batch(conn, project_id, batch_id, reason)
    step = conn.execute(
        "select id, plan_id from expansion_follow_up where project_id = %s and batch_id = %s",
        (project_id, batch_id),
    ).fetchone()
    if step is not None:
        record_stop(
            conn,
            project_id,
            step["plan_id"],
            step["id"],
            "cancelled",
            cancellation["reason"],
        )
    return batch_status(conn, project_id, batch_id)


def _authorized_source(conn, artifacts, owner, project_id, batch):
    if approved_scope(conn, project_id) != batch["scope_id"]:
        raise WorkerInputUnavailable(
            "The worker batch is outside the current approved scope"
        )
    if batch.get("expansion_anchor") is not None:
        if conn.execute(
            """select 1 from expansion_follow_up f join expansion_stop s
              on (s.project_id, s.plan_id) = (f.project_id, f.plan_id)
            where f.project_id = %s and f.batch_id = %s""",
            (project_id, batch["id"]),
        ).fetchone():
            raise WorkerInputUnavailable("The expansion plan has stopped")
        try:
            inspect_evidence(
                conn, artifacts, owner, project_id, batch["expansion_anchor"]
            )
        except DomainError as exc:
            raise WorkerInputUnavailable(
                "The expansion anchor is no longer eligible"
            ) from exc
    source = conn.execute(
        """select s.sha256, s.source_published_on from source_snapshot s
        join source_access a on (a.project_id, a.snapshot_id) = (s.project_id, s.id)
        where s.project_id = %s and s.id = %s and a.allowed
          and s.source_published_on is not null and s.locator = 'fixture://local-announcement/' || s.sha256
          and not exists (
            select 1 from source_correction c where (c.project_id, c.snapshot_id) = (s.project_id, s.id)
        )""",
        (project_id, batch["snapshot_id"]),
    ).fetchone()
    if source is None:
        raise WorkerInputUnavailable(
            "The worker batch source was corrected or is unavailable"
        )
    return source


def _reserve(conn, artifacts, owner, project_id, batch, lease_seconds, deadline):
    with conn.transaction():
        require_project(conn, owner, project_id, lock="write")
        _authorized_source(conn, artifacts, owner, project_id, batch)
        if deadline is not None and monotonic() >= deadline:
            return None
        return claim_task(conn, project_id, batch["id"], lease_seconds)


def _settle(conn, artifacts, owner, project_id, batch, lease, prepared):
    with conn.transaction():
        require_project(conn, owner, project_id, lock="write")
        verify_lease(conn, project_id, batch["id"], lease)
        _authorized_source(conn, artifacts, owner, project_id, batch)
        claim_id = None
        if prepared is not None:
            finding = store_prepared_candidate(
                conn,
                artifacts,
                project_id,
                batch["scope_id"],
                batch["run_id"],
                batch["snapshot_id"],
                prepared,
            )
            claim_id = finding["claim_revision_id"]
        finish_attempt(conn, project_id, batch["id"], lease, claim_id)


def _complete(
    conn, artifacts, owner, project_id, batch, source, lease, future, adapter, request
):
    try:
        result = future.result()
        if request is None:
            prepared = result
        else:
            # The coordinator treats the reply as data and owns the evidence verdict.
            candidate = authorize_submission(request, decode_reply(adapter, result))
            prepared = prepare_candidate(source, candidate)
    except (DomainError, OSError):
        prepared = None
    try:
        _settle(conn, artifacts, owner, project_id, batch, lease, prepared)
    except LeaseLost:
        # All persistence in this transaction rolls back if the lease expired.
        return


def _await_recovery(conn, owner, project_id, batch_id, deadline):
    with conn.transaction():
        status = worker_status(conn, owner, project_id, batch_id)
    if status["active_tasks"]:
        remaining = None if deadline is None else deadline - monotonic()
        if remaining is not None and remaining <= 0:
            return False
        sleep(0.2 if remaining is None else min(remaining, 0.2))
        return True
    return (
        status["pending_tasks"] > 0
        and status["spent_units"] < status["budget_units"]
        and (deadline is None or monotonic() < deadline)
    )


def _drain(
    conn,
    artifacts,
    owner,
    project_id,
    batch,
    source,
    lease_seconds,
    deadline,
    recover,
    adapter,
    replies,
):
    limit = batch["max_workers"]
    with ProcessPoolExecutor(
        max_workers=limit, mp_context=get_context("spawn")
    ) as pool:
        pending = {}
        while True:
            while len(pending) < limit and (deadline is None or monotonic() < deadline):
                lease = _reserve(
                    conn, artifacts, owner, project_id, batch, lease_seconds, deadline
                )
                if lease is None:
                    break
                try:
                    candidate = parse_candidate(lease.task_input)
                except DomainError:
                    _settle(conn, artifacts, owner, project_id, batch, lease, None)
                    continue
                request = None
                if adapter == "native":
                    future = pool.submit(prepare_candidate, source, candidate)
                else:
                    request = make_request(
                        lease.task_id,
                        batch["scope_id"],
                        batch["snapshot_id"],
                        source.digest,
                        candidate,
                    )
                    future = pool.submit(
                        call_mock,
                        adapter,
                        request,
                        replay=replies is not None,
                        reply=replies.get(candidate.case_id)
                        if replies is not None
                        else None,
                    )
                pending[future] = (lease, request)
            if not pending:
                if recover and _await_recovery(
                    conn, owner, project_id, batch["id"], deadline
                ):
                    continue
                return
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                lease, request = pending.pop(future)
                _complete(
                    conn,
                    artifacts,
                    owner,
                    project_id,
                    batch,
                    source,
                    lease,
                    future,
                    adapter,
                    request,
                )


def _execution_stop(status, deadline):
    if status["cancellation"] is not None:
        return "cancelled"
    if status["completed_tasks"] == status["task_count"]:
        return "completed"
    if status["active_tasks"]:
        return "leases_active"
    if status["pending_tasks"] and status["spent_units"] >= status["budget_units"]:
        return "budget_exhausted"
    if status["pending_tasks"] and deadline is not None and monotonic() >= deadline:
        return "time_limit"
    if status["failed_tasks"]:
        return "attempts_exhausted"
    return "leases_expired"


def work_local(
    dsn: str,
    artifacts,
    owner: str,
    project_id: UUID,
    batch_id: UUID,
    *,
    lease_seconds: float = 10,
    time_limit: float | None = None,
    follow_up_id: UUID | None = None,
    recover: bool = False,
    adapter: str = "native",
    mock_responses: Path | None = None,
) -> dict:
    require_local_database(dsn)
    if adapter not in ("native", *ADAPTERS):
        raise DomainError("Unknown worker adapter")
    if adapter == "native" and mock_responses is not None:
        raise DomainError("Mock responses require a provider adapter")
    if not isfinite(lease_seconds) or not 0 < lease_seconds <= 3600:
        raise DomainError(
            "Lease duration must be greater than zero and no more than 3600 seconds"
        )
    if time_limit is not None and (not isfinite(time_limit) or time_limit <= 0):
        raise DomainError(
            "The dispatch time limit must be a positive, finite number of seconds"
        )
    start = monotonic()
    deadline = None if time_limit is None else start + time_limit
    # Each reservation commits before CPU work starts. No transaction spans worker execution.
    with connect(dsn) as conn:
        with conn.transaction():
            batch = worker_status(conn, owner, project_id, batch_id)
            follow_up = conn.execute(
                """select f.id, p.anchor_claim_id from expansion_follow_up f
                join expansion_plan p on (p.project_id, p.id) = (f.project_id, f.plan_id)
                where f.project_id = %s and f.batch_id = %s""",
                (project_id, batch_id),
            ).fetchone()
            if follow_up_id != (follow_up["id"] if follow_up is not None else None):
                raise DomainError("Use run-follow-up for a follow-up worker batch")
            if batch["cancellation"] is not None:
                return {
                    **batch,
                    "adapter": adapter,
                    "elapsed_seconds": monotonic() - start,
                    "execution_stop": "cancelled",
                }
            if follow_up is not None:
                batch["expansion_anchor"] = follow_up["anchor_claim_id"]
            pinned = _authorized_source(conn, artifacts, owner, project_id, batch)
        try:
            source = source_capture(
                artifacts.read(pinned["sha256"]), pinned["source_published_on"]
            )
        except DomainError as exc:
            raise WorkerInputUnavailable(
                "The pinned worker fixture is unavailable"
            ) from exc
        replies = (
            load_mock_responses(mock_responses) if mock_responses is not None else None
        )
        try:
            _drain(
                conn,
                artifacts,
                owner,
                project_id,
                batch,
                source,
                lease_seconds,
                deadline,
                recover,
                adapter,
                replies,
            )
        except BrokenExecutor as exc:
            raise DomainError(
                "A local worker stopped. Restart after outstanding leases expire."
            ) from exc
        with conn.transaction():
            status = worker_status(conn, owner, project_id, batch_id)
    return {
        **status,
        "adapter": adapter,
        "elapsed_seconds": monotonic() - start,
        "execution_stop": _execution_stop(status, deadline),
    }
