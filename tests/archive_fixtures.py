"""Build historical live wire records from a controlled investigation for replay tests."""

import json
from pathlib import Path

from asterism.bundle import _canonical, _digest
from asterism.live.publication import claim_fingerprint


def historical_archive(path: Path, version: int) -> dict:
    archive = json.loads(path.read_bytes())
    records = archive["private_records"]
    later_tables = {
        7: ("live_identity_decision",),
        8: ("live_candidate_span",),
        9: (
            "live_question",
            "live_preview_usage",
            "live_run_policy",
            "live_follow_up_proposal",
            "live_follow_up_decision",
        ),
        10: ("live_candidate_question",),
    }
    for introduced, tables in later_tables.items():
        if introduced > version:
            for table in tables:
                records.pop(table, None)
    for row in records["live_attempt"]:
        row.pop("network_requests", None)
    for row in records["live_task"]:
        if result := row.get("result"):
            result.pop("capture_task_ids", None)
            result.pop("source_snapshot_ids", None)
    if version == 9:
        for task in records["live_task"]:
            if original := (task.get("result") or {}).get("registry_evidence"):
                original["extractor"] = "asterism-registry-json-v1"
    if version == 8:
        snapshot_by_evidence = {
            e["id"]: e["snapshot_id"] for e in records["evidence_item"]
        }
        for row in records["live_candidate"]:
            claim = row["claim"]
            if not claim.get("spans"):
                continue
            del (
                claim["subject"]["identifiers"],
                claim["object"]["identifiers"],
                claim["underlying_origin"],
            )
            if claim["financial"]:
                for field in (
                    "record_type",
                    "owner_or_recipient",
                    "valuation_basis",
                    "period_basis",
                ):
                    del claim["financial"][field]
            row["fingerprint"] = claim_fingerprint(
                snapshot_by_evidence[row["evidence_id"]], claim, multi_span=True
            )
    archive["manifest"].update(version=version, records_sha256=_digest(records))
    path.write_bytes(_canonical(archive) + b"\n")
    return archive
