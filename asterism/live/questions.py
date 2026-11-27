"""Project each approved question from the work assigned to it and its eligible evidence."""

from collections import defaultdict
from uuid import uuid5


def _task_coverage(scope, question, tasks):
    links = scope.get("query_questions", [])
    mapped = {link["query"] for link in links}
    assigned = {link["query"] for link in links if question in link["questions"]}
    single = len(scope["questions"]) == 1
    queries = [
        t
        for t in tasks
        if t["kind"] == "discovery"
        and (single or t["query"] in assigned or t["query"] not in mapped)
    ]
    captures = {
        task_id
        for query in queries
        for task_id in (query["result"] or {}).get("capture_task_ids", [])
    }
    sources = [
        t
        for t in tasks
        if t["kind"] == "capture" and (single or str(t["id"]) in captures)
    ]
    snapshots = {t["snapshot_id"] for t in sources if t["snapshot_id"]}
    extractions = [
        t for t in tasks if t["kind"] == "extraction" and t["snapshot_id"] in snapshots
    ]
    gaps = [
        t["id"]
        for t in [*queries, *sources, *extractions]
        if t["status"] in {"failed", "uncertain", "cancelled"}
        or (t["result"] or {}).get("coverage_gap")
    ]
    return (
        [t["query"] for t in queries],
        [t["source_url"] for t in sources if t["source_url"]],
        gaps,
    )


def question_coverage(conn, project, scopes, runs, findings, reviews, proposals):
    question_ids = {
        (q["scope_id"], q["position"]): q["id"]
        for q in conn.execute(
            "select scope_id, position, id from live_question where project_id = %s",
            (project,),
        )
    }
    supported = {f["claim_revision_id"]: f for f in findings}
    pending = {r["id"]: r for r in reviews if r.get("status") == "pending"}
    candidates_by_q = defaultdict(set)
    for row in conn.execute(
        "select question_id, candidate_id from live_candidate_question where project_id = %s",
        (project,),
    ):
        candidates_by_q[row["question_id"]].add(row["candidate_id"])
    by_scope = {r["scope_id"]: r for r in runs}
    run_ids = {r["id"] for r in runs}
    # Follow structural child-run lineage from approved decisions so revoking a
    # parent snapshot or opening a historical view does not split child questions.
    origins = {
        row["child_run_id"]: row["question_id"]
        for row in conn.execute(
            """select d.child_run_id, p.question_id
               from live_follow_up_decision d
               join live_follow_up_proposal p
                 on (p.project_id, p.id) = (d.project_id, d.proposal_id)
               where d.project_id = %s and d.decision = 'approve'
                 and d.child_run_id is not null""",
            (project,),
        )
        if row["child_run_id"] in run_ids
    }
    root_question = {}
    groups = {}
    for saved in reversed(scopes):
        scope_id, scope = saved["id"], saved["scope"]
        run = by_scope.get(scope_id, {})
        for position, prompt in enumerate(scope["questions"]):
            question_id = question_ids.get((scope_id, position)) or uuid5(
                scope_id, f"question:{position}"
            )
            parent = origins.get(run.get("id"))
            root = root_question.get(parent, question_id)
            root_question[question_id] = root
            group = groups.setdefault(
                root,
                {
                    "id": root,
                    "scope_id": scope_id,
                    "position": position,
                    "prompt": prompt,
                    "candidates": set(),
                    "queries": [],
                    "source_urls": [],
                    "gap_task_ids": [],
                    "proposal_ids": [],
                },
            )
            group["candidates"].update(candidates_by_q[question_id])
            queries, sources, gaps = _task_coverage(scope, prompt, run.get("tasks", []))
            group["queries"].extend(queries)
            group["source_urls"].extend(sources)
            group["gap_task_ids"].extend(gaps)
    for proposal in proposals:
        root = root_question.get(proposal["question_id"])
        if root in groups:
            groups[root]["proposal_ids"].append(proposal["id"])
    for item in groups.values():
        candidates = item.pop("candidates")
        found = item["finding_ids"] = sorted(candidates.intersection(supported))
        awaiting = item["pending_candidate_ids"] = sorted(
            candidates.intersection(pending)
        )
        item["queries"] = list(dict.fromkeys(item["queries"]))
        item["source_urls"].extend(supported[c]["source_url"] for c in found)
        item["source_urls"].extend(pending[c]["source_url"] for c in awaiting)
        item["source_urls"] = list(dict.fromkeys(item["source_urls"]))
        if any(supported[f]["conflict_claim_revision_ids"] for f in found):
            status, reason = (
                "disputed",
                "Published evidence for this question contains conflicting figures.",
            )
        elif found:
            status, reason = (
                "answered",
                f"{len(found)} published finding(s) answer this question.",
            )
        elif awaiting:
            status, reason = (
                "partial",
                f"{len(awaiting)} supported candidate(s) awaiting review.",
            )
        elif item["gap_task_ids"]:
            status, reason = (
                "partial",
                "Work assigned to this question reported a coverage gap.",
            )
        else:
            status, reason = (
                "unresolved",
                "No reviewed finding has been linked to this question.",
            )
        item.update(status=status, reason=reason)
    return list(groups.values())
