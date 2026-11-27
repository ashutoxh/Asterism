"""The shared release boundary for live map edges, multi-span excerpts, and exports."""

from collections import defaultdict
from decimal import Decimal
import json
import re
from hashlib import sha256
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from ..events import record_event
from ..store import DomainError, ProjectUnavailable
from . import identity
from .contracts import MAX_EVIDENCE_SPANS, BatchReview, Claim, EvidenceSpan, Review
from .documents import range_covered, surrounding_context
from .financial import check_financial_consistency, normalize_financial
from .repository import require_investigation


def anchor(text: str, excerpt: str) -> tuple[int, int] | None:
    start = text.find(excerpt)
    if start < 0 or text.find(excerpt, start + 1) >= 0:
        return None
    return start, start + len(excerpt)


def _find_unique_in_ranges(
    text: str, quotation: str, examined_ranges: tuple[tuple[int, int], ...]
) -> tuple[int, int] | None:
    found: set[tuple[int, int]] = set()
    for r_start, r_end in examined_ranges:
        cursor = r_start
        while True:
            pos = text.find(quotation, cursor, r_end)
            if pos < 0:
                break
            found.add((pos, pos + len(quotation)))
            if len(found) > 1:
                return None
            cursor = pos + 1
    if len(found) != 1:
        return None
    return next(iter(found))


def resolve_claim_spans(
    text: str,
    claim: Claim,
    *,
    examined_ranges: tuple[tuple[int, int], ...] | None = None,
) -> list[dict] | None:
    """Resolve and validate every cited span against the immutable snapshot and examined windows."""
    ranges = examined_ranges if examined_ranges is not None else ((0, len(text)),)
    is_extended = bool(
        claim.spans
        or claim.financial is not None
        or claim.underlying_origin is not None
        or claim.subject.identifiers
        or claim.object.identifiers
    )
    if not is_extended:
        offsets = anchor(text, claim.excerpt)
        if offsets is None or not range_covered(*offsets, ranges):
            return None
        return [
            {
                "role": "primary",
                "quotation": claim.excerpt,
                "start_offset": offsets[0],
                "end_offset": offsets[1],
            }
        ]

    raw_spans = list(claim.spans)
    primaries = [span for span in raw_spans if span.role == "primary"]
    if len(primaries) > 1:
        return None
    if not primaries:
        if len(raw_spans) >= MAX_EVIDENCE_SPANS:
            return None
        raw_spans.insert(0, EvidenceSpan(role="primary", quotation=claim.excerpt))
    else:
        primary = primaries[0]
        if primary.quotation != claim.excerpt:
            return None
        raw_spans = [primary, *(span for span in raw_spans if span is not primary)]

    resolved: list[dict] = []
    seen_positions: set[tuple[str, int, int]] = set()
    for span in raw_spans:
        if span.start_offset is not None and span.end_offset is not None:
            start, end = span.start_offset, span.end_offset
            if (
                start < 0
                or end > len(text)
                or end <= start
                or text[start:end] != span.quotation
                or not range_covered(start, end, ranges)
            ):
                return None
        else:
            offsets = _find_unique_in_ranges(text, span.quotation, ranges)
            if offsets is None:
                return None
            start, end = offsets
        key = (span.role, start, end)
        if key in seen_positions:
            return None
        seen_positions.add(key)
        resolved.append(
            {
                "role": span.role,
                "quotation": span.quotation,
                "start_offset": start,
                "end_offset": end,
            }
        )
    return resolved


def claim_fingerprint(snapshot_id: UUID, data: dict, *, multi_span: bool) -> str:
    if not multi_span:
        payload = [str(snapshot_id), data]
    else:
        span_key = [
            [
                span["role"],
                span["start_offset"],
                span["end_offset"],
                span["quotation"],
            ]
            for span in data["spans"]
        ]
        payload = [str(snapshot_id), span_key, data]
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def save_candidate(
    conn,
    task: dict,
    snapshot_id: UUID,
    text: str,
    claim: Claim,
    *,
    examined_ranges: tuple[tuple[int, int], ...] | None = None,
) -> UUID | None:
    resolved = resolve_claim_spans(text, claim, examined_ranges=examined_ranges)
    if resolved is None:
        return None
    multi_span = bool(
        claim.spans
        or claim.financial is not None
        or claim.underlying_origin is not None
        or claim.subject.identifiers
        or claim.object.identifiers
    )
    if multi_span:
        data = claim.model_dump(mode="json")
        data["spans"] = resolved
    else:
        data = claim.legacy_dump()
    fingerprint = claim_fingerprint(snapshot_id, data, multi_span=multi_span)
    existing = conn.execute(
        "select id from live_candidate where run_id = %s and fingerprint = %s",
        (task["run_id"], fingerprint),
    ).fetchone()
    if existing:
        return existing["id"]

    primary = resolved[0]
    primary_evidence_id, candidate_id = uuid4(), uuid4()
    conn.execute(
        """insert into evidence_item
              (project_id, id, snapshot_id, start_offset, end_offset, quotation)
           values (%s, %s, %s, %s, %s, %s)""",
        (
            task["project_id"],
            primary_evidence_id,
            snapshot_id,
            primary["start_offset"],
            primary["end_offset"],
            primary["quotation"],
        ),
    )
    conn.execute(
        """insert into live_candidate (project_id, id, run_id, evidence_id, fingerprint, claim)
           values (%s, %s, %s, %s, %s, %s)""",
        (
            task["project_id"],
            candidate_id,
            task["run_id"],
            primary_evidence_id,
            fingerprint,
            Jsonb(data),
        ),
    )
    if multi_span:
        conn.execute(
            """insert into live_candidate_span
                  (project_id, candidate_id, position, evidence_id, role)
               values (%s, %s, %s, %s, %s)""",
            (task["project_id"], candidate_id, 0, primary_evidence_id, "primary"),
        )
        for position, span in enumerate(resolved[1:], 1):
            span_evidence_id = uuid4()
            conn.execute(
                """insert into evidence_item
                      (project_id, id, snapshot_id, start_offset, end_offset, quotation)
                   values (%s, %s, %s, %s, %s, %s)""",
                (
                    task["project_id"],
                    span_evidence_id,
                    snapshot_id,
                    span["start_offset"],
                    span["end_offset"],
                    span["quotation"],
                ),
            )
            conn.execute(
                """insert into live_candidate_span
                      (project_id, candidate_id, position, evidence_id, role)
                   values (%s, %s, %s, %s, %s)""",
                (
                    task["project_id"],
                    candidate_id,
                    position,
                    span_evidence_id,
                    span["role"],
                ),
            )
    return candidate_id


def _examined_ranges_by_run_snapshot(
    conn, project_id
) -> dict[tuple[UUID, UUID], tuple[tuple[int, int], ...]]:
    rows = conn.execute(
        """select run_id, input_key, result from live_task
           where project_id = %s and kind = 'extraction' and status = 'succeeded'
             and result is not null""",
        (project_id,),
    ).fetchall()
    ranges: dict[tuple[UUID, UUID], tuple[tuple[int, int], ...]] = {}
    for row in rows:
        raw_ranges = row["result"].get("examined_ranges")
        if not isinstance(raw_ranges, list) or not raw_ranges:
            continue
        try:
            snapshot_id = UUID(row["input_key"])
            parsed = tuple(
                (int(item[0]), int(item[1]))
                for item in raw_ranges
                if isinstance(item, list)
                and len(item) == 2
                and type(item[0]) is int
                and type(item[1]) is int
                and 0 <= item[0] < item[1]
            )
        except (ValueError, TypeError):
            continue
        if len(parsed) == len(raw_ranges):
            ranges[(row["run_id"], snapshot_id)] = parsed
    return ranges


def candidate_rows(conn, project_id, *, candidate_ids=None, revision=None) -> list[dict]:
    rows = conn.execute(
        """select c.*, e.quotation, e.start_offset, e.end_offset, e.snapshot_id,
                  s.locator, s.sha256, s.source_published_on, s.captured_at, wc.title,
                  a.allowed, sc.recorded_at as corrected_at, d.decision, d.reason as review_reason,
                  d.recorded_at as reviewed_at, d.sequence as review_sequence
           from live_candidate c
           join evidence_item e on (e.project_id, e.id) = (c.project_id, c.evidence_id)
           join source_snapshot s on (s.project_id, s.id) = (e.project_id, e.snapshot_id)
           join live_capture wc on (wc.project_id, wc.snapshot_id) = (s.project_id, s.id)
           join source_access a on (a.project_id, a.snapshot_id) = (s.project_id, s.id)
           left join source_correction sc
             on (sc.project_id, sc.snapshot_id) = (s.project_id, s.id)
           left join lateral (
             select * from live_review r where r.project_id = c.project_id and r.candidate_id = c.id
                and (cast(%s as bigint) is null or r.sequence <= %s)
             order by r.sequence desc limit 1
           ) d on true
           where c.project_id = %s and (cast(%s as uuid[]) is null or c.id = any(%s))
           order by d.sequence nulls last, c.id""",
        (revision, revision, project_id, candidate_ids, candidate_ids),
    ).fetchall()
    if not rows:
        return rows

    span_rows = conn.execute(
        """select sp.candidate_id, sp.position, sp.role, sp.evidence_id,
                  e.snapshot_id, e.start_offset, e.end_offset, e.quotation
           from live_candidate_span sp
           join evidence_item e
             on (e.project_id, e.id) = (sp.project_id, sp.evidence_id)
           where sp.project_id = %s
             and (cast(%s as uuid[]) is null or sp.candidate_id = any(%s))
           order by sp.candidate_id, sp.position""",
        (project_id, candidate_ids, candidate_ids),
    ).fetchall()
    spans_by_candidate: dict[UUID, list[dict]] = defaultdict(list)
    for span in span_rows:
        spans_by_candidate[span["candidate_id"]].append(span)

    examined = _examined_ranges_by_run_snapshot(conn, project_id)
    for row in rows:
        persisted = spans_by_candidate.get(row["id"])
        row["has_span_records"] = bool(persisted)
        row["examined_ranges"] = examined.get((row["run_id"], row["snapshot_id"]))
        if persisted:
            row["spans"] = persisted
        else:
            row["spans"] = [
                {
                    "candidate_id": row["id"],
                    "position": 0,
                    "role": "primary",
                    "evidence_id": row["evidence_id"],
                    "snapshot_id": row["snapshot_id"],
                    "start_offset": row["start_offset"],
                    "end_offset": row["end_offset"],
                    "quotation": row["quotation"],
                }
            ]
    return rows


def _authorized_text(artifacts, row, *, cutoff=None) -> str | None:
    if not row["allowed"] or (
        row["corrected_at"] is not None
        and (cutoff is None or row["corrected_at"] <= cutoff)
    ):
        return None
    try:
        text = artifacts.read(row["sha256"]).decode("utf-8")
    except (DomainError, UnicodeError):
        return None

    if not row.get("has_span_records"):
        offsets = (row["start_offset"], row["end_offset"])
        if (
            anchor(text, row["quotation"]) == offsets
            and row["claim"].get("excerpt") == row["quotation"]
        ):
            return text
        return None

    spans = row.get("spans") or []
    claim_spans = row["claim"].get("spans")
    if (
        not spans
        or not isinstance(claim_spans, list)
        or len(spans) != len(claim_spans)
        or spans[0]["role"] != "primary"
        or spans[0]["evidence_id"] != row["evidence_id"]
        or spans[0]["quotation"] != row["claim"].get("excerpt")
    ):
        return None

    examined = row.get("examined_ranges")
    for expected_position, (persisted, recorded) in enumerate(zip(spans, claim_spans)):
        if (
            persisted["position"] != expected_position
            or persisted["snapshot_id"] != row["snapshot_id"]
            or not isinstance(recorded, dict)
            or recorded.get("role") != persisted["role"]
            or recorded.get("quotation") != persisted["quotation"]
            or recorded.get("start_offset") != persisted["start_offset"]
            or recorded.get("end_offset") != persisted["end_offset"]
        ):
            return None
        start, end = persisted["start_offset"], persisted["end_offset"]
        if (
            start < 0
            or end > len(text)
            or end <= start
            or text[start:end] != persisted["quotation"]
        ):
            return None
        if examined is not None and not range_covered(start, end, examined):
            return None
    return text


def authorized_excerpt(artifacts, row, *, cutoff=None) -> bool:
    return _authorized_text(artifacts, row, cutoff=cutoff) is not None


def _spans_with_context(row, text: str | None) -> list[dict]:
    if text is None:
        return row["spans"]
    enriched = []
    for span in row["spans"]:
        before, after = surrounding_context(
            text, span["start_offset"], span["end_offset"]
        )
        enriched.append({**span, "context_before": before, "context_after": after})
    return enriched


def support_error(row, *, text: str | None = None):
    if row["verdict"] != "supported":
        return row["verdict_reason"] or "This claim requires a supported verification."
    return check_financial_consistency(row["claim"], _spans_with_context(row, text))


def eligible(artifacts, row, *, cutoff=None) -> bool:
    if row["decision"] != "approve":
        return False
    text = _authorized_text(artifacts, row, cutoff=cutoff)
    return text is not None and support_error(row, text=text) is None


def _require_supported(artifacts, row):
    text = _authorized_text(artifacts, row)
    if text is None or support_error(row, text=text) is not None:
        raise DomainError("Publication requires a supported claim and accessible exact evidence")


def _record_review(conn, project_id, candidate_id, request):
    sequence = record_event(conn, project_id, "workspace_changed")
    conn.execute(
        """insert into live_review (project_id, candidate_id, sequence, decision, reason)
           values (%s, %s, %s, %s, %s)""",
        (project_id, candidate_id, sequence, request.decision, request.reason),
    )


def decide(
    conn, artifacts, owner: str, project_id: UUID, candidate_id: UUID, request: Review
) -> dict:
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        rows = candidate_rows(conn, project_id, candidate_ids=[candidate_id])
        if not rows:
            raise ProjectUnavailable("Candidate not found or access denied")
        row = rows[0]
        if request.decision == "approve":
            _require_supported(artifacts, row)
        if (
            row["decision"] != request.decision
            or row["review_reason"] != request.reason
        ):
            _record_review(conn, project_id, candidate_id, request)
        return {
            "id": candidate_id,
            "status": "approved" if request.decision == "approve" else "rejected",
        }


def decide_batch(
    conn, artifacts, owner: str, project_id: UUID, request: BatchReview
) -> dict:
    """Apply one explicit operator publication decision across a validated set of candidates."""
    unique_ids = list(dict.fromkeys(request.candidate_ids))
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        by_id = {row["id"]: row for row in candidate_rows(conn, project_id, candidate_ids=unique_ids)}
        for candidate_id in unique_ids:
            row = by_id.get(candidate_id)
            if row is None:
                raise ProjectUnavailable("Candidate not found or access denied")
            if row["decision"] is not None:
                raise DomainError("A claim was already reviewed. Check the remaining pending claims.")
            if request.decision == "approve":
                _require_supported(artifacts, row)
        for candidate_id in unique_ids:
            _record_review(conn, project_id, candidate_id, request)
        return {
            "ids": unique_ids,
            "status": "approved" if request.decision == "approve" else "rejected",
        }


def cutoff_at(conn, project_id, revision):
    if revision is None:
        return None
    event = conn.execute(
        "select recorded_at from project_event where project_id = %s and sequence = %s",
        (project_id, revision),
    ).fetchone()
    if not event:
        raise ProjectUnavailable("Revision not found or access denied")
    return event["recorded_at"]


def _span_views(row) -> list[dict]:
    return [
        {
            "role": span["role"],
            "quotation": span["quotation"],
            "start_offset": span["start_offset"],
            "end_offset": span["end_offset"],
            "snapshot_digest": row["sha256"],
            "evidence_id": span["evidence_id"],
        }
        for span in row["spans"]
    ]


def _financial_summary(claim: dict) -> dict | None:
    financial = claim.get("financial")
    if not financial:
        return None
    try:
        normalized = normalize_financial(financial)
    except ValueError:
        normalized = {
            "currency": financial.get("currency"),
            "scale": financial.get("scale"),
            "normalized_min": None,
            "normalized_max": None,
        }
    return {**financial, **normalized}


def review_item(artifacts, row) -> dict:
    text = _authorized_text(artifacts, row)
    status = {
        "approve": "approved",
        "reject": "rejected",
        None: "pending"
        if row["verdict"] == "supported"
        else row["verdict"] or "verifying",
    }[row["decision"]]
    if text is None:
        return {
            "id": row["id"],
            "run_id": row["run_id"],
            "status": "source_unavailable",
            "reason": "The source is no longer available for review",
        }
    material_error = (
        support_error(row, text=text) if row["verdict"] == "supported" else None
    )
    if material_error and row["decision"] != "reject":
        status = "unsupported"
    financial = _financial_summary(row["claim"])
    return {
        **row["claim"],
        "id": row["id"],
        "run_id": row["run_id"],
        "status": status,
        "reason": material_error or row["review_reason"] or row["verdict_reason"],
        "verification": (
            {
                "status": row["verdict"],
                "reason": row["verdict_reason"],
            }
            if row["verdict"] is not None
            else None
        ),
        "publication_review": (
            {"decision": row["decision"], "reason": row["review_reason"]}
            if row["decision"] is not None
            else None
        ),
        "source_url": row["locator"],
        "source_title": row["title"],
        "spans": _span_views(row),
        **({"financial": financial} if financial is not None else {}),
    }


def finding(project_id, row) -> dict:
    data = dict(row["claim"])
    data.pop("excerpt", None)
    data.pop("spans", None)
    origin = data.pop("underlying_origin", None)
    passages = [" ".join(span["quotation"].casefold().split()) for span in row["spans"]]

    def cited(value):
        value = " ".join(value.casefold().split())
        return any(re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text) for text in passages)

    for key in ("subject", "object"):
        data[key] = identity.entity_view(project_id, data[key])
        if "identifiers" in data[key]:
            data[key]["identifiers"] = [i for i in data[key]["identifiers"] if cited(i["value"])]
    data["work"] = data["object"]
    financial = _financial_summary(row["claim"])
    extra = {}
    if financial is not None:
        extra.update(
            {
                "financial": financial,
                "event_state": financial["event_state"],
                "amount_kind": financial["amount_kind"],
                "money_original": financial.get("amount_original"),
                "currency": financial.get("currency"),
                "scale": financial.get("scale"),
                "normalized_min": financial.get("normalized_min"),
                "normalized_max": financial.get("normalized_max"),
                "period": financial.get("period"),
                "unit_label": financial.get("unit_label"),
                "qualification": financial.get("qualification"),
                "record_type": financial.get("record_type"),
                "owner_or_recipient": financial.get("owner_or_recipient"),
                "valuation_basis": financial.get("valuation_basis"),
                "period_basis": financial.get("period_basis"),
            }
        )
    if origin and cited(origin):
        extra["underlying_origin"] = origin
    if row.get("has_span_records"):
        extra["spans"] = _span_views(row)
    return {
        **data,
        "claim_revision_id": row["id"],
        "source_url": row["locator"],
        "evidence_id": row["evidence_id"],
        "predicate": data["relationship"],
        "event_state": extra.pop("event_state", ""),
        "event_on": None,
        "evidence_path": f"/api/live/{project_id}/evidence/{row['id']}",
        **extra,
    }


def _origin_key(finding_item: dict) -> str | None:
    origin = finding_item.get("underlying_origin")
    if isinstance(origin, str) and origin.strip():
        return " ".join(origin.split()).casefold()
    return None


def _amounts_disagree(left, right):
    for lower, upper in ((left, right), (right, left)):
        low, high = lower.get("normalized_min"), upper.get("normalized_max")
        if low is not None and high is not None and Decimal(low) > Decimal(high):
            return True
    return False


def attach_provenance(findings: list[dict]) -> list[dict]:
    """Compute documented-origin counts and comparable financial conflicts across published findings."""
    financial_groups: dict[tuple, list[dict]] = defaultdict(list)
    claim_groups: dict[tuple, list[dict]] = defaultdict(list)
    for item in findings:
        item["independent_origin_count"] = 0
        item["origin_report_count"] = 0
        item["conflict_claim_revision_ids"] = []
        currency = item.get("currency")
        period = item.get("period") or item.get("event_on")
        if item.get("financial") is not None and currency and period:
            subject_names = {
                name.strip().casefold()
                for name in (
                    item["subject"].get("name"),
                    *(item["subject"].get("aliases") or ()),
                )
                if isinstance(name, str) and name.strip()
            }
            raw_owner = (item.get("owner_or_recipient") or "").strip().casefold()
            owner_or_recipient = (
                "" if not raw_owner or raw_owner in subject_names else raw_owner
            )
            context = (
                item["subject"]["id"],
                item["object"]["id"],
                item.get("record_type") or item["predicate"],
                item.get("event_state") or "",
                str(period).casefold(),
                currency.upper(),
                item.get("period_basis"),
                (item.get("valuation_basis") or "").strip().casefold(),
                owner_or_recipient,
                item.get("amount_kind") or "",
            )
            financial_groups[context].append(item)
        else:
            key = (
                item["subject"]["id"],
                item["object"]["id"],
                item["predicate"],
                item.get("event_state") or "",
            )
            claim_groups[key].append(item)

    for group in claim_groups.values():
        origins = {origin for item in group if (origin := _origin_key(item))}
        reports = {
            item["source_url"] for item in group if _origin_key(item) is not None
        }
        for item in group:
            if _origin_key(item) is not None:
                item["independent_origin_count"] = len(origins)
                item["origin_report_count"] = len(reports)

    for group in financial_groups.values():
        origins_by_value: dict[tuple, set[str]] = defaultdict(set)
        reports_by_value: dict[tuple, set[str]] = defaultdict(set)
        for item in group:
            value = (item.get("normalized_min"), item.get("normalized_max"))
            origin = _origin_key(item)
            if origin is not None:
                origins_by_value[value].add(origin)
                reports_by_value[value].add(item["source_url"])
        for item in group:
            value = (item.get("normalized_min"), item.get("normalized_max"))
            origin = _origin_key(item)
            if origin is not None:
                item["independent_origin_count"] = len(origins_by_value[value])
                item["origin_report_count"] = len(reports_by_value[value])
            else:
                # Undocumented origins never count as independent corroboration.
                item["independent_origin_count"] = 0
                item["origin_report_count"] = 0
            if value != (None, None):
                item["conflict_claim_revision_ids"] = sorted(
                    other["claim_revision_id"]
                    for other in group
                    if _amounts_disagree(item, other)
                )
    return findings


def published(
    conn, artifacts, project_id, *, revision=None, canonical=True, citations=False
) -> list[dict]:
    cutoff = cutoff_at(conn, project_id, revision)
    findings = []
    seen = set()
    for row in candidate_rows(conn, project_id, revision=revision):
        key = (row["locator"], row["sha256"], row["fingerprint"])
        if key not in seen and eligible(artifacts, row, cutoff=cutoff):
            seen.add(key)
            item = finding(project_id, row)
            if citations:
                item["citation"] = _citation(row)
            if revision is not None:
                item["evidence_path"] += f"?revision={revision}"
            findings.append(item)
    if canonical:
        findings = identity.project_findings(conn, project_id, findings, revision)
    return attach_provenance(findings)


def list_entities(conn, artifacts, owner, project_id, known_at=None):
    with conn.transaction():
        require_investigation(conn, owner, project_id)
        revision = None
        if known_at is not None:
            revision = conn.execute(
                """select max(sequence) as revision from project_event
                   where project_id = %s and recorded_at <= %s""",
                (project_id, known_at),
            ).fetchone()["revision"]
            if revision is None:
                return []
        entities = identity.entity_catalog(
            published(conn, artifacts, project_id, revision=revision, canonical=False)
        )
        canonical = identity.canonical_entities(conn, project_id, revision)
        return [
            {**entity, "canonical_id": canonical.get(entity["id"], entity["id"])}
            for entity in entities.values()
        ]


def merge_entities(conn, artifacts, owner, project_id, source_id, target_id, reason):
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        entities = identity.entity_catalog(
            published(conn, artifacts, project_id, canonical=False)
        )
        return identity.merge(conn, project_id, entities, source_id, target_id, reason)


def undo_merge(conn, owner, project_id, decision_id, reason):
    with conn.transaction():
        require_investigation(conn, owner, project_id, write=True)
        return identity.undo(conn, project_id, decision_id, reason)


def identity_history(conn, owner, project_id):
    require_investigation(conn, owner, project_id)
    return identity.history(conn, project_id)


def _citation(row):
    return {
        "locator": row["locator"],
        "source_url": row["locator"],
        "title": row["title"],
        "quotation": row["quotation"],
        "spans": _span_views(row),
        "snapshot_id": row["snapshot_id"],
        "source_published_on": row["source_published_on"],
        "captured_at": row["captured_at"],
        "sha256": row["sha256"],
        "start_offset": row["start_offset"],
        "end_offset": row["end_offset"],
        "review": {"reason": row["review_reason"], "recorded_at": row["reviewed_at"]},
    }


def evidence(
    conn, artifacts, owner, project_id, candidate_id, *, revision=None
) -> dict:
    with conn.transaction():
        require_investigation(conn, owner, project_id)
        findings = published(
            conn, artifacts, project_id, revision=revision, citations=True
        )
        for item in findings:
            if item["claim_revision_id"] == candidate_id:
                citation = item.pop("citation")
                return {
                    **item,
                    **citation,
                    "evidence": {
                        "id": item["evidence_id"],
                        **{
                            key: citation[key]
                            for key in ("quotation", "start_offset", "end_offset")
                        },
                    },
                    "excerpt": citation["quotation"],
                    "published_on": citation["source_published_on"],
                }
        raise ProjectUnavailable("Evidence not found or access denied")
