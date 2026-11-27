"""Validate private live-investigation history without performing research."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from re import fullmatch
from uuid import UUID, uuid5

from pydantic import ValidationError

from ..store import DomainError
from .capture import MAX_TEXT_BYTES, CaptureGap, _destination
from .connectors import (
    MAX_REGISTRY_BYTES,
    connector_for_url,
)
from .contracts import Claim, Investigation, LegacyClaim, Review, StartRun, Verdict
from .documents import range_covered
from .parser_worker import parse_source
from .pdf_worker import MAX_PDF_BYTES, MAX_PDF_PAGES
from .publication import anchor, claim_fingerprint
from .queue import phase_provider
from .repository import ACTIVE_RUNS, PHASES


# Restore parents before children. Project events, snapshots and evidence already exist.
LIVE_KEYS = {
    "live_investigation": ("project_id",),
    "live_scope": ("id",),
    "live_run": ("id",),
    "live_task": ("id",),
    "live_attempt": ("task_id", "number"),
    "live_capture": ("snapshot_id",),
    "live_candidate": ("id",),
    "live_review": ("candidate_id", "sequence"),
}
LIVE_DEEP_RESEARCH_KEYS = {
    "live_question": ("id",),
    "live_preview_usage": ("id",),
    "live_run_policy": ("run_id",),
    "live_follow_up_proposal": ("id",),
    "live_follow_up_decision": ("proposal_id",),
}
PDF_EVIDENCE_FIELDS = {
    "original_sha256",
    "original_bytes",
    "original_content_type",
    "pages_reviewed",
    "captured_pages",
    "pages_with_operator_name",
    "extractor",
    "text_scope",
}
REGISTRY_EVIDENCE_FIELDS = {
    "connector",
    "original_sha256",
    "original_bytes",
    "original_content_type",
    "extractor",
    "record_count",
}


def _invalid(message: str) -> None:
    raise DomainError(f"Invalid live investigation backup. {message}")


def _page_list(pages, last_page: int) -> bool:
    return (
        isinstance(pages, list)
        and all(type(page) is int and 1 <= page <= last_page for page in pages)
        and pages == sorted(set(pages))
    )


def pdf_originals(records: dict) -> dict[str, int]:
    """Collect source-authorized PDF attachments referenced by successful captures."""
    snapshots = {str(row["id"]) for row in records["source_snapshot"]}
    linked = {
        str(row["snapshot_id"])
        for row in records.get("live_capture", ())
        if row.get("content_type") == "text/plain"
    } & snapshots
    originals = {}
    for task in records.get("live_task", ()):
        result = task.get("result")
        if not isinstance(result, dict) or "pdf_evidence" not in result:
            continue
        snapshot = result.get("snapshot_id")
        if (
            task.get("kind") != "capture"
            or task.get("status") != "succeeded"
            or not isinstance(snapshot, str)
            or snapshot not in linked
        ):
            _invalid(
                "Original PDF does not reference a successful live source capture."
            )
        evidence = result["pdf_evidence"]
        if not isinstance(evidence, dict) or evidence.keys() != PDF_EVIDENCE_FIELDS:
            _invalid("Original PDF has invalid evidence metadata.")
        digest = evidence["original_sha256"]
        size = evidence["original_bytes"]
        reviewed = evidence["pages_reviewed"]
        if (
            not isinstance(digest, str)
            or not fullmatch(r"[0-9a-f]{64}", digest)
            or type(size) is not int
            or not 0 < size <= MAX_PDF_BYTES
            or evidence["original_content_type"] != "application/pdf"
            or type(reviewed) is not int
            or not 1 <= reviewed <= MAX_PDF_PAGES
            or not evidence["captured_pages"]
            or not _page_list(evidence["captured_pages"], reviewed)
            or not _page_list(evidence["pages_with_operator_name"], reviewed)
            or any(
                not isinstance(evidence[field], str) or not evidence[field].strip()
                for field in ("extractor", "text_scope")
            )
        ):
            _invalid("Original PDF has invalid evidence metadata.")
        if originals.setdefault(digest, size) != size:
            _invalid("Original PDF has conflicting recorded sizes.")
    return originals


def validate_pdf_originals(artifacts, originals: dict[str, int]) -> None:
    """Check actual original bytes without decoding or executing PDF content."""
    for digest, expected_size in originals.items():
        original = artifacts.read(digest)
        if len(original) != expected_size or not original.startswith(b"%PDF-"):
            _invalid("Original PDF does not match its recorded format or size.")


@dataclass(frozen=True)
class RegistryAttachment:
    digest: str
    size: int
    locator: str
    snapshot_digest: str
    title: str
    connector: str
    extractor: str
    record_count: int


def registry_originals(records: dict) -> list[RegistryAttachment]:
    """Retain each raw record's association with its normalized evidence."""
    snapshots = {str(row["id"]): row for row in records["source_snapshot"]}
    captures = {
        str(row["snapshot_id"]): row
        for row in records.get("live_capture", ())
        if row.get("content_type") == "text/plain"
    }
    attachments = []
    for task in records.get("live_task", ()):
        result = task.get("result")
        if not isinstance(result, dict) or "registry_evidence" not in result:
            continue
        snapshot = result.get("snapshot_id")
        if (
            task.get("kind") != "capture"
            or task.get("status") != "succeeded"
            or not isinstance(snapshot, str)
            or snapshot not in captures
            or snapshot not in snapshots
        ):
            _invalid(
                "Original registry payload does not reference a successful live capture."
            )
        evidence = result["registry_evidence"]
        if (
            not isinstance(evidence, dict)
            or evidence.keys() != REGISTRY_EVIDENCE_FIELDS
        ):
            _invalid("Original registry payload has invalid evidence metadata.")
        digest = evidence["original_sha256"]
        size = evidence["original_bytes"]
        locator = snapshots[snapshot]["locator"]
        if (
            not isinstance(evidence["connector"], str)
            or connector_for_url(locator) != evidence["connector"]
            or not isinstance(digest, str)
            or not fullmatch(r"[0-9a-f]{64}", digest)
            or type(size) is not int
            or not 0 < size <= MAX_REGISTRY_BYTES
            or evidence["original_content_type"]
            not in {"application/json", "application/vnd.api+json"}
            or not isinstance(evidence["extractor"], str)
            or not evidence["extractor"].strip()
            or type(evidence["record_count"]) is not int
            or evidence["record_count"] < 0
        ):
            _invalid("Original registry payload has invalid evidence metadata.")
        attachments.append(
            RegistryAttachment(
                digest,
                size,
                locator,
                snapshots[snapshot]["sha256"],
                captures[snapshot]["title"],
                evidence["connector"],
                evidence["extractor"],
                evidence["record_count"],
            )
        )
    return attachments


def validate_registry_originals(
    artifacts, attachments: list[RegistryAttachment]
) -> None:
    for attachment in attachments:
        original = artifacts.read(attachment.digest)
        if len(original) != attachment.size:
            _invalid("Original registry payload does not match its recorded size.")
        try:
            parsed = parse_source(
                original,
                "registry",
                attachment.locator,
                connector=attachment.connector,
                version=attachment.extractor,
            )
        except (ValueError, RecursionError) as exc:
            raise DomainError(
                "Invalid live investigation backup. Original registry record could not be replayed."
            ) from exc
        if (
            parsed.record_count != attachment.record_count
            or parsed.title != attachment.title
            or artifacts.read(attachment.snapshot_digest) != parsed.text.encode()
        ):
            _invalid(
                "The captured registry evidence does not match its original JSON record."
            )


def _scopes(conn, project_id) -> dict:
    investigation = conn.execute(
        """select p.title, i.question, i.keywords from live_investigation i
           join project p on p.id = i.project_id where p.id = %s""",
        (project_id,),
    ).fetchone()
    if investigation is None:
        _invalid("The investigation does not exist.")
    Investigation.model_validate(investigation)
    runs = conn.execute(
        """select r.*, s.scope, s.roles, s.question, s.keywords,
                  coalesce(pol.propose_follow_ups, false) as propose_follow_ups,
                  pol.max_network_requests,
                  exists (
                      select 1 from live_follow_up_decision d
                      join live_follow_up_proposal p
                        on (p.project_id, p.id) = (d.project_id, d.proposal_id)
                      where d.project_id = r.project_id and d.child_run_id = r.id
                        and d.decision = 'approve' and p.kind in ('url', 'registry')
                  ) as direct_capture
           from live_run r join live_scope s on (s.project_id, s.id) = (r.project_id, r.scope_id)
           left join live_run_policy pol on (pol.project_id, pol.run_id) = (r.project_id, r.id)
           where r.project_id = %s""",
        (project_id,),
    ).fetchall()
    active = 0
    approvals = {}
    for row in runs:
        fields = {key: row[key] for key in StartRun.model_fields}
        if fields["max_network_requests"] is None:
            del fields["max_network_requests"]
        approval = StartRun.model_validate(
            fields, context={"direct_capture": row["direct_capture"]}
        )
        if (
            approval.scope.model_dump(mode="json") != row["scope"]
            or approval.roles.model_dump() != row["roles"]
            or (row["status"] in ACTIVE_RUNS) != (row["finished_at"] is None)
        ):
            _invalid("Run state or its approval is inconsistent.")
        active += row["status"] in ACTIVE_RUNS
        approvals[row["id"]] = (row, approval)
    if active > 1:
        _invalid("Multiple active runs share an investigation.")
    return approvals


def _check_source(capture: dict, scope) -> None:
    published = capture["source_published_on"]
    if (
        _destination(capture["locator"], scope).url != capture["locator"]
        or (
            (scope.date_from or scope.date_to)
            and scope.strict_dates
            and published is None
        )
        or (published is not None and scope.date_from and published < scope.date_from)
        or (published is not None and scope.date_to and published > scope.date_to)
    ):
        _invalid("A captured source falls outside its approved scope.")


def _check_task_input(task, scope, captures, candidates) -> None:
    phase, payload = task["kind"], task["input"]
    field = {
        "discovery": "query",
        "capture": "url",
        "extraction": "snapshot_id",
        "verification": "candidate_id",
        "reassessment": "run_id",
    }[phase]
    if not isinstance(payload, dict) or payload.keys() != {field}:
        _invalid("A task input is malformed.")
    value = payload[field]
    if not isinstance(value, str) or not value:
        _invalid("A task input is malformed.")
    key = value.casefold() if phase == "discovery" else value
    if task["input_key"] != key:
        _invalid("A task key does not match its input.")
    if phase == "discovery" and value not in scope.queries:
        _invalid("A discovery task falls outside its approved queries.")
    if phase == "capture" and len(value) > 2400:
        _invalid("A capture task has an invalid source lead.")
    if (
        phase == "capture"
        and scope.direct_url is not None
        and value != scope.direct_url
    ):
        _invalid("A direct capture task differs from its approved URL.")
    if phase == "reassessment" and value != str(task["run_id"]):
        _invalid("A reassessment task does not reference its own run.")
    if phase in {"extraction", "verification"}:
        try:
            target = UUID(value)
        except ValueError as exc:
            raise DomainError("Invalid live backup task identifier.") from exc
        if str(target) != value:
            _invalid("A task input has a noncanonical identifier.")
        if phase == "verification":
            candidate = candidates.get(target)
            if candidate is None or candidate["run_id"] != task["run_id"]:
                _invalid("A verification task lacks a candidate from its own run.")
            target = candidate["snapshot_id"]
        if target not in captures:
            _invalid("An evidence task has no live capture.")
        _check_source(captures[target], scope)


def _queue(conn, project_id, approvals: dict, captures: dict, candidates: dict) -> None:
    attempts_by_task = defaultdict(list)
    for row in conn.execute(
        "select * from live_attempt where project_id = %s order by task_id, number",
        (project_id,),
    ):
        attempts_by_task[row["task_id"]].append(row)

    charged = Counter()
    network_used = Counter()
    running = Counter()
    for task in conn.execute(
        "select * from live_task where project_id = %s", (project_id,)
    ):
        run, approval = approvals[task["run_id"]]
        phase, status = task["kind"], task["status"]
        if phase == "reassessment" and not approval.propose_follow_ups:
            _invalid("A reassessment task has no approval to propose follow-ups.")
        if phase == "capture" and status == "succeeded":
            result = task["result"]
            try:
                snapshot = UUID(result["snapshot_id"])
            except (KeyError, TypeError, ValueError, AttributeError):
                _invalid("A successful capture does not identify its saved snapshot.")
            if snapshot not in captures or str(snapshot) != result["snapshot_id"]:
                _invalid("A successful capture references an unknown snapshot.")
            _check_source(captures[snapshot], approval.scope)
        _check_task_input(task, approval.scope, captures, candidates)
        attempts = attempts_by_task[task["id"]]
        if task["attempts"] != len(attempts):
            _invalid("A task's recorded attempt count does not match its ledger.")
        provider = phase_provider(run["roles"], phase)
        for number, attempt in enumerate(attempts, 1):
            still_running = attempt["status"] == "running"
            if (
                attempt["number"] != number
                or attempt["provider"] != provider
                or still_running != (attempt["finished_at"] is None)
                or still_running != (attempt["lease"] == task["lease"])
                or (still_running and number != len(attempts))
            ):
                _invalid("An attempt does not match its approved task or lease.")
            charged[run["id"]] += provider is not None
            if phase == "capture":
                requests = attempt["network_requests"]
                network_used[run["id"]] += 1 if requests is None else requests
            elif attempt["network_requests"] is not None:
                _invalid("A provider attempt contains capture requests.")
        if status == "running":
            if (
                not attempts
                or attempts[-1]["lease"] != task["lease"]
                or run["status"] not in ACTIVE_RUNS
                or phase != run["phase"]
            ):
                _invalid("A running task has no active run or attempt.")
            running[run["id"]] += 1
        if status in {"running", "queued"} and (
            run["status"] not in ACTIVE_RUNS
            or PHASES.index(phase) < PHASES.index(run["phase"])
        ):
            _invalid("A pending task falls outside its running phase.")
    for run, approval in approvals.values():
        if (
            running[run["id"]] > approval.workers
            or (
                approval.max_calls is not None
                and charged[run["id"]] > approval.max_calls
            )
            or (
                run["max_network_requests"] is not None
                and network_used[run["id"]] > run["max_network_requests"]
            )
        ):
            _invalid("The run exceeded its worker, network, or provider call limit.")


def _captures(conn, artifacts, project_id) -> dict:
    captures = {}
    for row in conn.execute(
        """select c.*, s.locator, s.sha256, s.source_published_on from live_capture c
           join source_snapshot s on (s.project_id, s.id) = (c.project_id, c.snapshot_id)
           where c.project_id = %s""",
        (project_id,),
    ):
        payload = artifacts.read(row["sha256"])
        if (
            not row["title"].strip()
            or len(row["title"]) > 240
            or row["content_type"] not in {"text/plain", "text/html"}
            or not payload
            or len(payload) > MAX_TEXT_BYTES
        ):
            _invalid("A live capture has invalid evidence metadata or length.")
        captures[row["snapshot_id"]] = {
            **row,
            "text_length": len(payload.decode("utf-8")),
        }
    return captures


def _examined_ranges(
    conn, project_id, captures: dict
) -> dict[tuple[UUID, UUID], tuple[tuple[int, int], ...]]:
    ranges: dict[tuple[UUID, UUID], tuple[tuple[int, int], ...]] = {}
    for row in conn.execute(
        """select run_id, input_key, result from live_task
           where project_id = %s and kind = 'extraction' and status = 'succeeded'
             and result is not null""",
        (project_id,),
    ):
        raw = row["result"].get("examined_ranges")
        if raw is None:
            continue
        snapshot_id = UUID(row["input_key"])
        item = captures.get(snapshot_id)
        if item is None or not isinstance(raw, list) or not raw:
            _invalid("An extraction task has invalid examined window ranges.")
        text_len = item["text_length"]
        parsed = []
        for pair in raw:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or type(pair[0]) is not int
                or type(pair[1]) is not int
                or not (0 <= pair[0] < pair[1] <= text_len)
            ):
                _invalid("An extraction task has out-of-bounds examined window ranges.")
            parsed.append((pair[0], pair[1]))
        ranges[(row["run_id"], snapshot_id)] = tuple(parsed)
    return ranges


# Fields introduced after the original v8 multi-span schema. Fingerprints bind
# the stored wire shape, so upgrading claim JSON during restore would break it.
_POST_V8_CLAIM_FIELDS = {
    "subject": {"identifiers"},
    "object": {"identifiers"},
    "underlying_origin": True,
    "financial": {
        "record_type",
        "owner_or_recipient",
        "valuation_basis",
        "period_basis",
    },
}


def _candidates(
    conn,
    artifacts,
    project_id,
    approvals: dict,
    captures: dict,
    *,
    version: int | None = None,
) -> dict:
    # Large projects retain only the snapshots currently needed for span checks.
    @lru_cache(maxsize=4)
    def source_text(digest):
        return artifacts.read(digest).decode("utf-8")

    span_rows = conn.execute(
        """select sp.candidate_id, sp.position, sp.role, sp.evidence_id,
                  e.snapshot_id, e.start_offset, e.end_offset, e.quotation
           from live_candidate_span sp
           join evidence_item e
             on (e.project_id, e.id) = (sp.project_id, sp.evidence_id)
           where sp.project_id = %s
           order by sp.candidate_id, sp.position""",
        (project_id,),
    ).fetchall()
    if version is not None and version < 8 and span_rows:
        _invalid("Legacy bundle version cannot contain multi-span evidence records.")

    spans_by_candidate: dict[UUID, list[dict]] = defaultdict(list)
    for span in span_rows:
        spans_by_candidate[span["candidate_id"]].append(span)
    examined = _examined_ranges(conn, project_id, captures)

    candidates = {}
    for row in conn.execute(
        """select c.id, c.claim, c.fingerprint, c.verdict, c.verdict_reason, c.run_id,
                  c.evidence_id, e.snapshot_id, e.quotation, e.start_offset, e.end_offset
           from live_candidate c join evidence_item e
             on (e.project_id, e.id) = (c.project_id, c.evidence_id)
           where c.project_id = %s""",
        (project_id,),
    ):
        capture = captures.get(row["snapshot_id"])
        if capture is None:
            _invalid("A candidate has no live source capture.")
        text = source_text(capture["sha256"])
        _check_source(capture, approvals[row["run_id"]][1].scope)
        persisted_spans = spans_by_candidate.get(row["id"])
        ranges = examined.get((row["run_id"], row["snapshot_id"]))

        if persisted_spans:
            claim = Claim.model_validate(row["claim"])
            if (
                (
                    claim.model_dump(mode="json") != row["claim"]
                    and claim.model_dump(mode="json", exclude=_POST_V8_CLAIM_FIELDS)
                    != row["claim"]
                )
                or len(persisted_spans) != len(claim.spans)
                or persisted_spans[0]["role"] != "primary"
                or persisted_spans[0]["evidence_id"] != row["evidence_id"]
                or row["quotation"] != claim.excerpt
                or not fullmatch(r"[0-9a-f]{64}", row["fingerprint"])
                or row["fingerprint"]
                != claim_fingerprint(row["snapshot_id"], row["claim"], multi_span=True)
                or (row["verdict"] is None) != (row["verdict_reason"] is None)
            ):
                _invalid(
                    "A multi-span candidate has inconsistent evidence or fingerprint metadata."
                )
            for position, (persisted, declared) in enumerate(
                zip(persisted_spans, claim.spans)
            ):
                start, end = persisted["start_offset"], persisted["end_offset"]
                if (
                    persisted["position"] != position
                    or persisted["snapshot_id"] != row["snapshot_id"]
                    or declared.role != persisted["role"]
                    or declared.quotation != persisted["quotation"]
                    or declared.start_offset != start
                    or declared.end_offset != end
                    or not (0 <= start < end <= len(text))
                    or text[start:end] != persisted["quotation"]
                    or (ranges is not None and not range_covered(start, end, ranges))
                ):
                    _invalid(
                        "A multi-span candidate does not match its anchored source positions."
                    )
        else:
            # Explicit legacy v6/v7 row validation and conversion.
            legacy = LegacyClaim.model_validate(row["claim"])
            if (
                row["quotation"] != legacy.excerpt
                or legacy.model_dump(mode="json") != row["claim"]
                or not fullmatch(r"[0-9a-f]{64}", row["fingerprint"])
                or row["fingerprint"]
                != claim_fingerprint(row["snapshot_id"], row["claim"], multi_span=False)
                or anchor(text, legacy.excerpt)
                != (row["start_offset"], row["end_offset"])
                or (
                    ranges is not None
                    and not range_covered(
                        row["start_offset"], row["end_offset"], ranges
                    )
                )
                or (row["verdict"] is None) != (row["verdict_reason"] is None)
            ):
                _invalid(
                    "A candidate is missing valid anchored evidence or review metadata."
                )

        if row["verdict"] is not None:
            Verdict.model_validate(
                {"status": row["verdict"], "reason": row["verdict_reason"]}
            )
        candidates[row["id"]] = row
    for row in conn.execute(
        """select r.decision, r.reason, e.type as event_type, c.verdict
           from live_review r
           join project_event e on (e.project_id, e.sequence) = (r.project_id, r.sequence)
           join live_candidate c on (c.project_id, c.id) = (r.project_id, r.candidate_id)
           where r.project_id = %s""",
        (project_id,),
    ):
        Review.model_validate({"decision": row["decision"], "reason": row["reason"]})
        if row["event_type"] != "workspace_changed" or (
            row["decision"] == "approve" and row["verdict"] != "supported"
        ):
            _invalid("A review does not match its candidate and recorded event.")
    return candidates


def _validate_deep_research(
    conn, project_id, approvals: dict, version: int | None
) -> None:
    for q in conn.execute(
        """select q.*, s.scope->'questions'->>q.position::int as approved_prompt
           from live_question q join live_scope s on (s.project_id, s.id) = (q.project_id, q.scope_id)
           where q.project_id = %s""",
        (project_id,),
    ):
        if q["prompt"] != q["approved_prompt"] or q["id"] != uuid5(
            q["scope_id"], f"question:{q['position']}"
        ):
            _invalid(
                "A question does not match the position and wording in its approved scope."
            )
    if conn.execute(
        """select 1 from live_candidate_question cq
           join live_candidate c on (c.project_id, c.id) = (cq.project_id, cq.candidate_id)
           join live_run r on (r.project_id, r.id) = (c.project_id, c.run_id)
           join live_question q on (q.project_id, q.id) = (cq.project_id, cq.question_id)
           where cq.project_id = %s and
                 (r.scope_id <> q.scope_id or c.verdict is distinct from 'supported') limit 1""",
        (project_id,),
    ).fetchone():
        _invalid(
            "Question coverage must use a supported candidate from its own approved scope."
        )
    _validate_task_links(conn, project_id)
    decisions = conn.execute(
        """select d.*, p.run_id as parent_run_id, e.type as event_type,
                  pol.parent_run_id as child_parent_run_id
           from live_follow_up_decision d
           join live_follow_up_proposal p
             on (p.project_id, p.id) = (d.project_id, d.proposal_id)
           join project_event e
             on (e.project_id, e.sequence) = (d.project_id, d.sequence)
           left join live_run_policy pol
             on (pol.project_id, pol.run_id) = (d.project_id, d.child_run_id)
           where d.project_id = %s""",
        (project_id,),
    ).fetchall()
    if version is not None and version < 9 and decisions:
        _invalid("Legacy bundle version cannot contain follow-up decisions.")
    for row in decisions:
        if row["event_type"] != "workspace_changed":
            _invalid("Follow-up decision does not reference a workspace event.")
        if row["decision"] == "approve" and (
            row["child_run_id"] not in approvals
            or row["child_parent_run_id"] != row["parent_run_id"]
        ):
            _invalid(
                "Approved follow-up child run does not link back to its parent run."
            )


def _validate_task_links(conn, project_id):
    captures = defaultdict(set)
    captured_sources = defaultdict(set)
    available_sources = defaultdict(set)
    for row in conn.execute(
        """select t.id, t.run_id, t.result->>'snapshot_id' as snapshot,
                  s.id is not null as available
           from live_task t left join live_available_source s
             on s.project_id = t.project_id and s.id::text = t.result->>'snapshot_id'
           where t.project_id = %s and t.kind = 'capture'""",
        (project_id,),
    ):
        run = row["run_id"]
        captures[run].add(str(row["id"]))
        if row["snapshot"] is not None:
            captured_sources[run].add(row["snapshot"])
            if row["available"]:
                available_sources[run].add(row["snapshot"])
    reassessed_sources = {}
    for row in conn.execute(
        """select kind, run_id, result from live_task where project_id = %s
           and status = 'succeeded' and kind in ('discovery', 'reassessment')""",
        (project_id,),
    ):
        run, result = row["run_id"], row["result"] or {}
        discovery = row["kind"] == "discovery"
        field = "capture_task_ids" if discovery else "source_snapshot_ids"
        if field not in result:
            continue  # These lists were introduced after v9.
        links = result[field]
        known = captures[run] if discovery else captured_sources[run]
        if (
            not isinstance(links, list)
            or not all(isinstance(link, str) and link in known for link in links)
            or len(set(links)) != len(links)
        ):
            _invalid("A discovery or reassessment result has invalid capture links.")
        if discovery and result.get("queued") != len(links):
            _invalid("A discovery result differs from its linked capture count.")
        if not discovery:
            if not available_sources[run].issubset(links):
                _invalid(
                    "A reassessment result omits an available source from its run."
                )
            reassessed_sources[run] = set(links)
    for proposal in conn.execute(
        """select p.run_id, p.source_snapshot_id, r.scope_id, q.scope_id as question_scope_id
           from live_follow_up_proposal p
           join live_run r on (r.project_id, r.id) = (p.project_id, p.run_id)
           join live_question q on (q.project_id, q.id) = (p.project_id, p.question_id)
           where p.project_id = %s""",
        (project_id,),
    ):
        run = proposal["run_id"]
        source = proposal["source_snapshot_id"]
        known = reassessed_sources.get(run, captured_sources[run])
        if proposal["scope_id"] != proposal["question_scope_id"] or (
            source is not None and str(source) not in known
        ):
            _invalid(
                "A follow-up proposal refers to a question or source outside its run."
            )


def hold_imported_runs(conn, project_id):
    conn.execute(
        """insert into live_restore_approval (project_id, run_id)
           select project_id, id from live_run where project_id = %s and status = any(%s)""",
        (project_id, list(ACTIVE_RUNS)),
    )


def validate_live_history(
    conn, artifacts, project_id, *, version: int | None = None
) -> None:
    """Validate replayed live records under the canonical project lock."""
    try:
        approvals = _scopes(conn, project_id)
        captures = _captures(conn, artifacts, project_id)
        candidates = _candidates(
            conn, artifacts, project_id, approvals, captures, version=version
        )
        _queue(conn, project_id, approvals, captures, candidates)
        _validate_deep_research(conn, project_id, approvals, version)
    except (CaptureGap, ValidationError, UnicodeError) as exc:
        raise DomainError(
            "Live investigation backup contains invalid records."
        ) from exc
