"""Build reports and downloads from the board's eligible findings and evidence."""

import csv
import json
import re
import unicodedata
from datetime import date
from html import escape
from io import StringIO
from urllib.parse import urlencode
from uuid import UUID

from ..serialization import json_scalar
from ..store import DomainError
from .workspace import get_workspace


_FINDING_FIELDS = {
    "claim_revision_id",
    "statement",
    "subject",
    "work",
    "predicate",
    "event_state",
    "attribution",
    "amount_kind",
    "money_original",
    "amount",
    "currency",
    "unit",
    "event_on",
    "published_at",
    "canonical_subject_id",
    "canonical_work_id",
    "origin_key",
    "independent_origin_count",
    "conflict_claim_revision_ids",
}
_CITATION_FIELDS = (
    "evidence_id",
    "snapshot_id",
    "locator",
    "source_published_on",
    "captured_at",
    "sha256",
    "quotation",
    "start_offset",
    "end_offset",
)
_CSV_FINDING_FIELDS = (
    "claim_revision_id",
    "statement",
    "predicate",
    "event_state",
    "attribution",
    "amount_kind",
    "money_original",
    "amount",
    "currency",
    "unit",
    "event_on",
    "published_at",
)
_MARKDOWN_PUNCTUATION = re.compile(r"[\\`*_{}\[\]()#+\-.!|~:@]")


def _evidence_url(
    claim_id: UUID | str, revision: dict | None, project_id: UUID | None
) -> str:
    path = f"/api/evidence/{UUID(str(claim_id))}"
    query = {}
    if project_id is not None:
        query["project"] = project_id
    if revision is not None:
        query["revision"] = UUID(str(revision["id"]))
    return f"{path}?{urlencode(query)}" if query else path


def get_report(
    conn,
    artifacts,
    owner: str,
    project_id: UUID,
    revision_id: UUID | None = None,
    *,
    scoped_links: bool = False,
) -> dict:
    workspace = get_workspace(
        conn, artifacts, owner, project_id, revision_id, include_evidence=True
    )
    revision = workspace.get("revision")
    findings = []
    for finding in workspace["findings"]:
        evidence = finding["evidence"]
        findings.append(
            {
                **{
                    key: value
                    for key, value in finding.items()
                    if key in _FINDING_FIELDS
                },
                "evidence_url": _evidence_url(
                    finding["claim_revision_id"],
                    revision,
                    project_id if scoped_links else None,
                ),
                "citation": {key: evidence[key] for key in _CITATION_FIELDS},
            }
        )
    return {
        "project": workspace["project"],
        "question": workspace["question"],
        "run": workspace["run"],
        "revision": revision,
        "overview": workspace["overview"],
        "findings": findings,
    }


def _csv_cell(value) -> str:
    if value is None:
        return ""
    text = value.isoformat() if isinstance(value, date) else str(value)
    # Test the effective first character without trimming the value written to disk.
    for character in text:
        if character in "\t\r\n":
            return "'" + text
        if not (character.isspace() or unicodedata.category(character) in ("Cc", "Cf")):
            first = unicodedata.normalize("NFKC", character)[:1]
            return "'" + text if first and first in "=+-@" else text
    return text


def _csv_report(report: dict) -> bytes:
    output = StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(
        (
            "project_id",
            "project_title",
            "question",
            "scope_id",
            "run_id",
            "revision_id",
            "known_at",
            "subject",
            "work",
            *_CSV_FINDING_FIELDS,
            *_CITATION_FIELDS,
            "evidence_url",
        )
    )
    project = report["project"]
    question = report["question"]
    revision = report["revision"] or {}
    run = report["run"] or {}
    metadata = (
        project["id"],
        project["title"],
        question["text"],
        question["scope_id"],
        run.get("id"),
        revision.get("id"),
        revision.get("known_at"),
    )
    for finding in report["findings"]:
        row = (
            *metadata,
            finding["subject"]["name"],
            finding["work"]["name"],
            *(finding[field] for field in _CSV_FINDING_FIELDS),
            *(finding["citation"][field] for field in _CITATION_FIELDS),
            finding["evidence_url"],
        )
        writer.writerow(_csv_cell(value) for value in row)
    return output.getvalue().encode("utf-8")


def _markdown(value) -> str:
    if value is None:
        return "Unknown"
    if isinstance(value, UUID):
        return f"`{value}`"
    text = (
        value.isoformat()
        if isinstance(value, date)
        else " ".join(str(value).splitlines())
    )
    return _MARKDOWN_PUNCTUATION.sub(
        lambda match: "\\" + match[0], escape(text, quote=False)
    )


def _literal_excerpt(quotation: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", quotation)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{quotation}\n{fence}"


def _markdown_report(report: dict) -> bytes:
    project, question, revision = (
        report["project"],
        report["question"],
        report["revision"],
    )
    lines = [
        f"# {_markdown(project['title'])}",
        "",
        f"Project ID · {_markdown(project['id'])}",
        "",
        "## Question",
        "",
        _markdown(question["text"]),
        "",
        (
            f"Approved scope · {_markdown(question['scope_id'])}"
            if question["approved"]
            else "Scope · Awaiting approval"
        ),
    ]
    if report["run"] is not None:
        lines.append(f"\nRun ID · {_markdown(report['run']['id'])}")
    if revision is not None:
        lines.append(
            f"\nRevision · {_markdown(revision['id'])} · {_markdown(revision['known_at'])}"
        )
    if report["overview"] is not None:
        overview = report["overview"]
        lines.append(
            f"\nPublished · {_markdown(overview['published_count'])} · "
            f"Held · {_markdown(overview['held_count'])} · "
            f"Rejected · {_markdown(overview['rejected_count'])}"
        )
    lines.extend(("", "## Evidence-backed findings", ""))
    if not report["findings"]:
        lines.append("No eligible findings in this view.")
    for finding in report["findings"]:
        citation = finding["citation"]
        claim_id = finding["claim_revision_id"]
        lines.extend(
            (
                f"### {_markdown(finding['statement'])}",
                "",
                f"- Claim revision · {_markdown(claim_id)}",
                f"- Event date · {_markdown(finding['event_on'])}",
                f"- Source snapshot · {_markdown(citation['snapshot_id'])}",
                f"- Evidence item · {_markdown(citation['evidence_id'])}",
                f"- Source locator · {_markdown(citation['locator'])}",
                f"- Source published · {_markdown(citation['source_published_on'])}",
                f"- Captured · {_markdown(citation['captured_at'])}",
                f"- SHA-256 · {_markdown(citation['sha256'])}",
                f"- Source characters · {_markdown(citation['start_offset'])}–{_markdown(citation['end_offset'])}",
                f"- [Inspect evidence]({finding['evidence_url']})",
                "",
                _literal_excerpt(citation["quotation"]),
                "",
            )
        )
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def _json_report(report: dict) -> bytes:
    payload = json.dumps(
        report, default=json_scalar, ensure_ascii=False, indent=2, allow_nan=False
    )
    return (payload + "\n").encode("utf-8")


REPORT_FORMATS = {
    "json": ("application/json", _json_report),
    "csv": ("text/csv", _csv_report),
    "md": ("text/markdown", _markdown_report),
}


def export_report(report: dict, format: str) -> tuple[str, str, bytes]:
    """Render a cited report for download without private backup records."""
    if format not in REPORT_FORMATS:
        raise DomainError("Unsupported report export format")
    media_type, render = REPORT_FORMATS[format]
    return f"{media_type}; charset=utf-8", f"asterism-report.{format}", render(report)
