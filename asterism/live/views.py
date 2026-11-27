"""Read models used by the browser, including historical publication views."""

import csv
import json
from io import StringIO

from ..board.reports import _csv_cell, _literal_excerpt, _markdown
from ..serialization import json_scalar
from ..store import DomainError
from . import identity, publication
from .contracts import REVIEW_BATCH_LIMIT, Scope
from .follow_ups import follow_up_plan
from .questions import question_coverage
from .repository import require_investigation


def workspace(conn, artifacts, owner, project_id, revision=None):
    with conn.transaction():
        investigation = require_investigation(conn, owner, project_id)
        cutoff = publication.cutoff_at(conn, project_id, revision)
        scopes = conn.execute(
            """select * from live_scope where project_id = %s
               and (cast(%s as timestamptz) is null or created_at <= %s)
               order by created_at desc, id desc""",
            (project_id, cutoff, cutoff),
        ).fetchall()
        runs = conn.execute(
            """select r.*, pol.parent_run_id,
                      coalesce(pol.propose_follow_ups, false) as propose_follow_ups,
                      pol.max_network_requests,
                      pol.stop_code,
                      (r.status in ('queued', 'running') and h.run_id is not null
                       and h.approved_at is null) as restore_approval_required
               from live_run r
               left join live_restore_approval h on h.run_id = r.id
               left join live_run_policy pol
                 on (pol.project_id, pol.run_id) = (r.project_id, r.id)
               where r.project_id = %s order by r.created_at desc, r.id desc""",
            (project_id,),
        ).fetchall()
        if revision is not None:
            runs = [
                run
                for run in runs
                if run["finished_at"] and run["finished_at"] <= cutoff
            ]
        tasks = (
            []
            if revision is not None
            else conn.execute(
                """select t.id, t.run_id, t.kind, t.status, t.attempts, t.error,
                  case when t.kind = 'discovery' then t.input->>'query' end as query,
                  s.id as snapshot_id, s.locator as source_url,
                  case when t.kind in ('capture','extraction') and s.id is null then null
                       when t.kind = 'reassessment' and ra.id is null then null
                       else t.result end as result,
                  coalesce((
                     select jsonb_agg(jsonb_build_object(
                         'id', a.lease, 'status', a.status, 'provider', a.provider,
                         'usage', a.usage, 'network_requests', a.network_requests, 'started_at', a.started_at, 'finished_at', a.finished_at,
                         'error', a.error
                      ) order by a.number)
                      from live_attempt a where a.task_id = t.id
                  ), '[]'::jsonb) as assignments
               from live_task t left join live_available_source s on s.project_id = t.project_id
                 and s.id::text = coalesce(t.result->>'snapshot_id', t.input->>'snapshot_id')
               left join live_available_reassessment ra on ra.id = t.id
               where t.project_id = %s order by t.kind, t.input_key, t.id""",
                (project_id,),
            ).fetchall()
        )
        for run in runs:
            run["tasks"] = [task for task in tasks if task["run_id"] == run["id"]]
            run["worker_count"] = run["workers"]
        reviews = [
            publication.review_item(artifacts, row)
            for row in publication.candidate_rows(conn, project_id)
            if revision is None
        ]
        revisions = conn.execute(
            """select e.sequence as revision, e.recorded_at, e.type,
                      case when d.id is null then 'Investigation update'
                           when d.reverses_id is null then 'Entity merge'
                           else 'Entity merge undone' end as title
               from project_event e
               left join live_identity_decision d using (project_id, sequence)
               where e.project_id = %s order by e.sequence desc""",
            (project_id,),
        ).fetchall()
        findings = publication.published(conn, artifacts, project_id, revision=revision)
        follow_ups = (
            []
            if revision is not None
            else conn.execute(
                """select p.*, q.prompt as question_prompt,
                          s.locator as source_url, wc.title as source_title,
                          fd.decision, fd.child_run_id, fd.reason as decision_reason,
                          fd.recorded_at as decided_at
                   from live_available_proposal p
                   join live_question q on (q.project_id, q.id) = (p.project_id, p.question_id)
                   left join source_snapshot s
                     on (s.project_id, s.id) = (p.project_id, p.source_snapshot_id)
                   left join live_capture wc
                     on (wc.project_id, wc.snapshot_id) = (s.project_id, s.id)
                   left join live_follow_up_decision fd
                     on (fd.project_id, fd.proposal_id) = (p.project_id, p.id)
                   where p.project_id = %s
                   order by p.created_at desc, p.id desc""",
                (project_id,),
            ).fetchall()
        )
        preview_usage = (
            []
            if revision is not None
            else conn.execute(
                """select id, provider, question, usage, recorded_at
                   from live_preview_usage where project_id = %s
                   order by recorded_at desc, id desc""",
                (project_id,),
            ).fetchall()
        )
        scopes_by_id = {s["id"]: s for s in scopes}
        runs_by_id = {r["id"]: r for r in runs}
        for proposal in follow_ups:
            parent_run = runs_by_id[proposal["run_id"]]
            saved = scopes_by_id[parent_run["scope_id"]]
            try:
                parent = Scope.model_validate(saved["scope"], context={"direct_capture": True})
                proposal["plan"] = {
                    **follow_up_plan(proposal, parent, parent_run, roles=saved["roles"]),
                    "roles": saved["roles"],
                }
            except DomainError as exc:
                proposal["plan_error"] = str(exc)
        questions = question_coverage(
            conn, project_id, scopes, runs, findings, reviews, follow_ups
        )
        suggested_merges = (
            identity.suggest_merges(findings) if revision is None else []
        )
        question = {
            "text": scopes[0]["question"] if scopes else investigation["question"],
            "approved": bool(scopes),
            "scope_id": scopes[0]["id"] if scopes else None,
        }
        board = {
            "project": {"id": project_id, "title": investigation["title"]},
            "question": question,
            "run": runs[0] if runs else None,
            "findings": findings,
            "overview": {
                "published_count": len(findings),
                "rejected_count": sum(
                    r["status"] in ("rejected", "unsupported") for r in reviews
                ),
                "held_count": sum(
                    r["status"] in ("pending", "uncertain_identity", "out_of_scope")
                    for r in reviews
                ),
            },
        }
        return {
            "investigation": investigation,
            "scopes": scopes,
            "runs": runs,
            "questions": questions,
            "follow_ups": follow_ups,
            "preview_usage": preview_usage,
            "suggested_merges": suggested_merges,
            "review": reviews,
            "review_batch_limit": REVIEW_BATCH_LIMIT,
            "board": board,
            "revisions": revisions,
            "cursor": revisions[0]["revision"] if revisions else 0,
        }


def report(conn, artifacts, owner, project_id, revision=None):
    with conn.transaction():
        investigation = require_investigation(conn, owner, project_id)
        findings = publication.published(conn, artifacts, project_id, revision=revision, citations=True)
        for finding in findings:
            finding["evidence_url"] = finding["evidence_path"]
        return {
            "project": {"id": project_id, "title": investigation["title"]},
            "question": {"text": investigation["question"]},
            "revision": revision,
            "findings": findings,
        }


_SPAN_LABELS = {
    "primary": "Primary passage",
    "entity": "Entity",
    "period": "Period",
    "units": "Units",
    "qualification": "Qualification / footnote",
}


def _supporting_spans(finding: dict) -> list[dict]:
    spans = finding.get("citation", {}).get("spans") or finding.get("spans") or []
    return [span for span in spans if span.get("role") != "primary"]


def export_report(value, format):
    if format == "json":
        return "application/json", json.dumps(
            value, default=json_scalar, ensure_ascii=False, indent=2
        )
    if format == "csv":
        result = StringIO()
        writer = csv.writer(result)
        writer.writerow(
            [
                "Statement",
                "Subject",
                "Relationship",
                "Object",
                "Period",
                "Units",
                "Status",
                "Qualification",
                "Source",
                "Exact passage",
                "Supporting passages",
                "Evidence",
            ]
        )
        for finding in value["findings"]:
            citation = finding["citation"]
            supporting = " | ".join(
                f"{_SPAN_LABELS.get(span['role'], span['role'])}: {span['quotation']}"
                for span in _supporting_spans(finding)
            )
            fields = [
                finding["statement"],
                finding["subject"]["name"],
                finding["relationship"],
                finding["object"]["name"],
                finding.get("period") or finding.get("event_on") or "",
                finding.get("unit_label") or "",
                finding.get("event_state") or "",
                finding.get("qualification") or "",
                citation["locator"],
                citation["quotation"],
                supporting,
                finding["evidence_url"],
            ]
            writer.writerow([_csv_cell(field) for field in fields])
        return "text/csv", result.getvalue()
    if format == "markdown":
        lines = [
            f"# {_markdown(value['project']['title'])}",
            "",
            _markdown(value["question"]["text"]),
            "",
        ]
        for finding in value["findings"]:
            citation = finding["citation"]
            summary_parts = [
                part
                for part in (
                    f"Period: {finding['period']}" if finding.get("period") else "",
                    f"Units: {finding['unit_label']}" if finding.get("unit_label") else "",
                    f"Status: {finding['event_state']}" if finding.get("event_state") else "",
                    f"Qualification: {finding['qualification']}"
                    if finding.get("qualification")
                    else "",
                )
                if part
            ]
            lines.extend(
                [
                    f"- {_markdown(finding['statement'])}",
                    *(
                        [f"  {_markdown(' · '.join(summary_parts))}"]
                        if summary_parts
                        else []
                    ),
                    f"  [Open evidence]({finding['evidence_url']})",
                    f"  <{citation['locator']}>",
                    "",
                    *[
                        f"  {line}"
                        for line in _literal_excerpt(
                            citation["quotation"]
                        ).splitlines()
                    ],
                    "",
                ]
            )
            for span in _supporting_spans(finding):
                label = _SPAN_LABELS.get(span["role"], span["role"])
                offsets = f"{span['start_offset']}–{span['end_offset']}"
                lines.append(f"  **{_markdown(label)}** (offsets {offsets}):")
                lines.extend(
                    f"  {line}"
                    for line in _literal_excerpt(span["quotation"]).splitlines()
                )
                lines.append("")
        return "text/markdown", "\n".join(lines)
    raise DomainError("Choose json, csv or markdown")
