"""Private, checksummed transfer of investigation records and their source artifacts."""

import base64
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from psycopg import DataError, IntegrityError, errors, sql
from psycopg.types.json import Jsonb

from .bundle_transport import MAGIC, PackedArtifacts, atomic_output
from .events import validate_event_history
from .expansion.records import validate_expansion_history
from .findings import eligible_findings, validate_publications, verify_source_excerpt
from .live.backup import (
    LIVE_DEEP_RESEARCH_KEYS,
    LIVE_KEYS,
    RegistryAttachment,
    hold_imported_runs,
    pdf_originals,
    registry_originals,
    validate_live_history,
    validate_pdf_originals,
    validate_registry_originals,
)
from .live.identity import validate_identity_history as validate_live_identity_history
from .live.publication import published as published_live
from .provenance.identity import validate_identity_history
from .provenance.lineage import validate_lineage_history
from .store import DomainError, require_project
from .workers.queue import validate_queue_history


FORMAT = "asterism-private-research-bundle"
LEGACY_VERSION = 1
PROVENANCE_VERSION = 2
QUEUE_VERSION = 3
EXPANSION_VERSION = 4
RECOVERY_VERSION = 5
LIVE_VERSION = 6
LIVE_IDENTITY_VERSION = 7
LIVE_SPANS_VERSION = 8
LIVE_DEEP_RESEARCH_VERSION = 9
LIVE_COVERAGE_VERSION = 10
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_PDF_BUNDLE_BYTES = 48 * 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")

# Dependency order for import. The same keys determine deterministic row order.
RECORD_KEYS = {
    "project": ("id",),
    "scope": ("id",),
    "question": ("id",),
    "run": ("id",),
    "entity": ("id",),
    "source_snapshot": ("id",),
    "source_access": ("snapshot_id",),
    "evidence_item": ("id",),
    "claim_revision": ("id",),
    "evidence_link": ("claim_revision_id",),
    "review_decision": ("id",),
    "publication": ("claim_revision_id",),
    "audit_event": ("id",),
}
PROVENANCE_KEYS = {
    "identity_decision": ("id",),
    "evidence_origin": ("id",),
    "source_correction": ("id",),
}
QUEUE_KEYS = {
    "worker_batch": ("id",),
    "worker_task": ("batch_id", "id"),
    "worker_attempt": ("batch_id", "task_id", "id"),
}
EXPANSION_KEYS = {
    "expansion_plan": ("id",),
    "expansion_follow_up": ("plan_id", "depth", "id"),
    "expansion_stop": ("id",),
}
RECOVERY_KEYS = {
    "worker_cancellation": ("batch_id",),
    "project_event": ("sequence",),
}
VERSIONED_RECORD_KEYS = {
    LEGACY_VERSION: RECORD_KEYS,
    PROVENANCE_VERSION: RECORD_KEYS | PROVENANCE_KEYS,
    QUEUE_VERSION: RECORD_KEYS | PROVENANCE_KEYS | QUEUE_KEYS,
    EXPANSION_VERSION: RECORD_KEYS | PROVENANCE_KEYS | QUEUE_KEYS | EXPANSION_KEYS,
    RECOVERY_VERSION: RECORD_KEYS
    | PROVENANCE_KEYS
    | QUEUE_KEYS
    | EXPANSION_KEYS
    | RECOVERY_KEYS,
}
VERSIONED_RECORD_KEYS[LIVE_VERSION] = (
    VERSIONED_RECORD_KEYS[RECOVERY_VERSION] | LIVE_KEYS
)
VERSIONED_RECORD_KEYS[LIVE_IDENTITY_VERSION] = VERSIONED_RECORD_KEYS[LIVE_VERSION] | {
    "live_identity_decision": ("sequence",),
}
VERSIONED_RECORD_KEYS[LIVE_SPANS_VERSION] = VERSIONED_RECORD_KEYS[
    LIVE_IDENTITY_VERSION
] | {
    "live_candidate_span": ("candidate_id", "position"),
}
VERSIONED_RECORD_KEYS[LIVE_DEEP_RESEARCH_VERSION] = (
    VERSIONED_RECORD_KEYS[LIVE_SPANS_VERSION] | LIVE_DEEP_RESEARCH_KEYS
)
VERSIONED_RECORD_KEYS[LIVE_COVERAGE_VERSION] = VERSIONED_RECORD_KEYS[
    LIVE_DEEP_RESEARCH_VERSION
] | {
    "live_candidate_question": ("candidate_id", "question_id"),
}


def _json_scalar(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Unsupported bundle value: {type(value).__name__}")


def _canonical(value) -> bytes:
    return json.dumps(
        value,
        default=_json_scalar,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _digest(value) -> str:
    return sha256(_canonical(value)).hexdigest()


def _without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _read_bundle(handle) -> tuple[dict, int, bool]:
    packed = handle.read(len(MAGIC)) == MAGIC
    if packed:
        size = int.from_bytes(handle.read(4), "big")
        if not 0 < size <= MAX_PDF_BUNDLE_BYTES:
            raise DomainError("Bundle header exceeds the size limit.")
        raw = handle.read(size)
        if len(raw) != size:
            raise DomainError("Bundle header is incomplete.")
    else:
        handle.seek(0)
        raw = handle.read(MAX_PDF_BUNDLE_BYTES + 1)
        if len(raw) > MAX_PDF_BUNDLE_BYTES:
            raise DomainError("Bundle exceeds the size limit.")
    try:
        bundle = json.loads(raw.decode("utf-8"), object_pairs_hook=_without_duplicates)
    except (ValueError, RecursionError) as error:
        raise DomainError("Bundle is not valid UTF-8 JSON.") from error
    return bundle, len(raw), packed


def _write_bundle(path, metadata, artifacts, sizes, inline_limit):
    # Canonical JSON sorts the artifact map before the three metadata fields.
    suffix = b"}," + _canonical(metadata)[1:] + b"\n"
    prefix = b'{"artifacts":{'
    inline_size = len(prefix) + len(suffix) + max(0, len(sizes) - 1)
    for digest, size in sizes.items():
        inline_size += len(digest) + 5 + 4 * ((size + 2) // 3)

    with atomic_output(path) as handle:
        if inline_size <= inline_limit:
            handle.write(prefix)
            for i, digest in enumerate(sizes):
                if i:
                    handle.write(b",")
                handle.write(b'"' + digest.encode() + b'":"')
                handle.write(base64.b64encode(artifacts.read(digest)))
                handle.write(b'"')
            handle.write(suffix)
        else:
            header = _canonical({**metadata, "artifacts": sizes})
            if len(header) > MAX_PDF_BUNDLE_BYTES:
                raise DomainError("Bundle header exceeds the size limit.")
            handle.write(MAGIC + len(header).to_bytes(4, "big") + header)
            for digest in sizes:
                handle.write(artifacts.read(digest))


def _read_records(conn, project_id: UUID, keys: dict) -> dict:
    records = {}
    for table, columns in keys.items():
        project_column = "id" if table == "project" else "project_id"
        query = sql.SQL("select * from {} where {} = %s order by {}").format(
            sql.Identifier(table),
            sql.Identifier(project_column),
            sql.SQL(", ").join(map(sql.Identifier, columns)),
        )
        records[table] = conn.execute(query, (project_id,)).fetchall()
    return records


def _version_records(records: dict, version: int) -> dict:
    wire = {table: records[table] for table in VERSIONED_RECORD_KEYS[version]}
    if LIVE_VERSION <= version < LIVE_COVERAGE_VERSION:
        # This column did not exist in historical ledgers. Leave those bytes unchanged.
        wire["live_attempt"] = [
            {key: value for key, value in row.items() if key != "network_requests"}
            for row in wire["live_attempt"]
        ]
    return wire


def _published_ids(
    conn, artifacts, owner: str, project_id: UUID, version: int
) -> list[str]:
    revisions = {
        str(finding["claim_revision_id"])
        for finding in eligible_findings(conn, artifacts, owner, project_id)
    }
    if version >= LIVE_VERSION:
        revisions.update(
            str(finding["claim_revision_id"])
            for finding in published_live(conn, artifacts, project_id)
        )
    return sorted(revisions)


def _authorized_artifacts(
    records: dict,
) -> tuple[set[str], dict[str, int], list[RegistryAttachment]]:
    allowed = {
        record["snapshot_id"]
        for record in records["source_access"]
        if record["allowed"] is True
    }
    snapshots = records["source_snapshot"]
    if any(snapshot["id"] not in allowed for snapshot in snapshots):
        raise DomainError(
            "Complete private bundle requires access to every source snapshot."
        )
    originals = pdf_originals(records)
    registries = registry_originals(records)
    sizes = {
        attachment.digest: attachment.size for attachment in registries
    } | originals
    return (
        {snapshot["sha256"] for snapshot in snapshots}.union(sizes),
        originals,
        registries,
    )


def _validate_history(conn, artifacts, project_id: UUID, version: int) -> None:
    validate_identity_history(conn, project_id)
    validate_lineage_history(conn, project_id)
    if version >= QUEUE_VERSION:
        validate_queue_history(conn, project_id)
    if version >= EXPANSION_VERSION:
        validate_expansion_history(conn, project_id)
    if version >= RECOVERY_VERSION:
        validate_event_history(conn, project_id)
    if version >= LIVE_VERSION:
        validate_live_history(conn, artifacts, project_id, version=version)
    if version >= LIVE_IDENTITY_VERSION:
        validate_live_identity_history(conn, project_id)


def _has_live_coverage_records(records: dict) -> bool:
    return bool(
        records.get("live_candidate_question")
        or any(
            row.get("network_requests") is not None
            for row in records.get("live_attempt", ())
        )
        or any(
            isinstance(row.get("scope"), dict)
            and (
                "direct_url" in row["scope"]
                or "query_questions" in row["scope"]
                or "evidence_criteria" in row["scope"]
                or "strict_dates" in row["scope"]
            )
            for row in records.get("live_scope", ())
        )
    )


def export_bundle(
    conn, artifacts, owner: str, project_id: UUID, destination: Path
) -> dict:
    with conn.transaction():
        require_project(conn, owner, project_id, lock="read")
        records = _read_records(
            conn, project_id, VERSIONED_RECORD_KEYS[LIVE_COVERAGE_VERSION]
        )
        if _has_live_coverage_records(records):
            version = LIVE_COVERAGE_VERSION
        elif any(records[table] for table in LIVE_DEEP_RESEARCH_KEYS):
            version = LIVE_DEEP_RESEARCH_VERSION
        elif records["live_candidate_span"]:
            version = LIVE_SPANS_VERSION
        elif records["live_identity_decision"]:
            version = LIVE_IDENTITY_VERSION
        elif records["live_investigation"]:
            version = LIVE_VERSION
        elif any(records[table] for table in RECOVERY_KEYS):
            version = RECOVERY_VERSION
        elif any(records[table] for table in EXPANSION_KEYS):
            version = EXPANSION_VERSION
        elif any(records[table] for table in QUEUE_KEYS):
            version = QUEUE_VERSION
        elif any(records[table] for table in PROVENANCE_KEYS):
            version = PROVENANCE_VERSION
        else:
            version = LEGACY_VERSION
        records = _version_records(records, version)
        authorized, originals, registries = _authorized_artifacts(records)
        digests = sorted(authorized)
        validate_pdf_originals(artifacts, originals)
        validate_registry_originals(artifacts, registries)
        _validate_anchors(records, artifacts)
        validate_publications(conn, artifacts, project_id)
        _validate_history(conn, artifacts, project_id, version)
        published = _published_ids(conn, artifacts, owner, project_id, version)
        sizes = {digest: len(artifacts.read(digest)) for digest in digests}
        manifest = {
            "format": FORMAT,
            "version": version,
            "project_id": str(project_id),
            "artifact_sha256": digests,
            "records_sha256": _digest(records),
            "published_sha256": _digest(published),
        }
        _write_bundle(
            destination,
            {
                "manifest": manifest,
                "private_records": records,
                "published_claim_revision_ids": published,
            },
            artifacts,
            sizes,
            MAX_PDF_BUNDLE_BYTES if (originals or registries) else MAX_BUNDLE_BYTES,
        )
    return {"project_id": str(project_id), "published_claim_revision_ids": published}


def _require_fields(value, fields) -> None:
    if not isinstance(value, dict) or value.keys() != set(fields):
        raise DomainError("Bundle has unexpected or missing fields.")


def _parse_uuid(value) -> UUID:
    if not isinstance(value, str):
        raise DomainError("Bundle contains an invalid identifier.")
    try:
        parsed = UUID(value)
    except ValueError as error:
        raise DomainError("Bundle contains an invalid identifier.") from error
    if str(parsed) != value:
        raise DomainError("Bundle contains a noncanonical identifier.")
    return parsed


def _validate_records(records: dict, project_id: str, owner: str, version: int) -> None:
    for table, rows in records.items():
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise DomainError(f"Bundle has invalid {table} records.")
    if version == PROVENANCE_VERSION and not any(
        records[table] for table in PROVENANCE_KEYS
    ):
        raise DomainError("Provenance bundle does not contain provenance records.")
    if version == QUEUE_VERSION and not any(records[table] for table in QUEUE_KEYS):
        raise DomainError("Worker queue bundle does not contain queue records.")
    if version == EXPANSION_VERSION and not any(
        records[table] for table in EXPANSION_KEYS
    ):
        raise DomainError("Expansion bundle does not contain expansion records.")
    if version == RECOVERY_VERSION and not any(
        records[table] for table in RECOVERY_KEYS
    ):
        raise DomainError(
            "Recovery bundle does not contain cancellation or event records."
        )
    if version >= LIVE_VERSION and len(records["live_investigation"]) != 1:
        raise DomainError("Live research bundle must contain one live investigation.")
    if version == LIVE_IDENTITY_VERSION and not records["live_identity_decision"]:
        raise DomainError("Live identity bundle must contain identity decisions.")
    if version == LIVE_SPANS_VERSION and not records["live_candidate_span"]:
        raise DomainError("Live span bundle must contain multi-span evidence records.")
    if version == LIVE_DEEP_RESEARCH_VERSION and not any(
        records[table] for table in LIVE_DEEP_RESEARCH_KEYS
    ):
        raise DomainError(
            "Deep-research bundle must contain question, preview, policy, or follow-up records."
        )
    if version == LIVE_COVERAGE_VERSION and not _has_live_coverage_records(records):
        raise DomainError(
            "Coverage bundle must contain question-evidence, request-count, or attributed-scope records."
        )
    if len(records["project"]) != 1:
        raise DomainError("Bundle must contain one project.")
    project = records["project"][0]
    if project.get("id") != project_id or project.get("owner") != owner:
        raise DomainError("Bundle project or operator does not match.")
    for table in records.keys() - {"project"}:
        if any(row.get("project_id") != project_id for row in records[table]):
            raise DomainError("Bundle contains a record outside its project.")


class _BundleArtifacts:
    def __init__(self, by_digest: dict[str, bytes]):
        self.by_digest = by_digest

    def read(self, digest: str) -> bytes:
        try:
            return self.by_digest[digest]
        except KeyError as error:
            raise DomainError(
                "Bundle is missing a referenced source artifact."
            ) from error


def _validate_artifact_manifest(encoded, declared, expected):
    if not isinstance(encoded, dict) or not isinstance(declared, list):
        raise DomainError("Bundle has an invalid artifact manifest.")
    if any(
        not isinstance(item, str) or not SHA256.fullmatch(item) for item in declared
    ):
        raise DomainError("Bundle has an invalid artifact digest.")
    if declared != sorted(encoded) or set(declared) != expected:
        raise DomainError(
            "Bundle artifacts do not match the source snapshots and manifest."
        )


def _decode_artifacts(encoded) -> _BundleArtifacts:
    decoded = {}
    for digest, value in encoded.items():
        if not isinstance(value, str):
            raise DomainError("Bundle contains an invalid artifact encoding.")
        try:
            content = base64.b64decode(value, validate=True)
        except ValueError as error:
            raise DomainError(
                "Bundle contains an invalid artifact encoding."
            ) from error
        if sha256(content).hexdigest() != digest:
            raise DomainError("Bundle artifact checksum mismatch.")
        decoded[digest] = content
    return _BundleArtifacts(decoded)


def _validate_bundle(
    bundle, owner: str, size: int, packed_handle=None
) -> tuple[int, UUID, dict, list[str], _BundleArtifacts | PackedArtifacts]:
    _require_fields(
        bundle,
        ("manifest", "private_records", "published_claim_revision_ids", "artifacts"),
    )
    manifest = bundle["manifest"]
    _require_fields(
        manifest,
        (
            "format",
            "version",
            "project_id",
            "artifact_sha256",
            "records_sha256",
            "published_sha256",
        ),
    )
    version = manifest["version"]
    if (
        manifest["format"] != FORMAT
        or type(version) is not int
        or version not in VERSIONED_RECORD_KEYS
    ):
        raise DomainError("Unsupported bundle format or version.")
    project_id = _parse_uuid(manifest["project_id"])
    records = bundle["private_records"]
    if (
        not isinstance(records, dict)
        or records.keys() != VERSIONED_RECORD_KEYS[version].keys()
    ):
        raise DomainError("Unsupported bundle format or version for these records.")
    published = bundle["published_claim_revision_ids"]
    _validate_records(records, str(project_id), owner, version)
    if not isinstance(published, list):
        raise DomainError("Bundle has an invalid publication projection.")
    for revision_id in published:
        _parse_uuid(revision_id)
    if published != sorted(set(published)):
        raise DomainError("Bundle has an invalid publication projection.")
    try:
        checksums_match = (
            _digest(records) == manifest["records_sha256"]
            and _digest(published) == manifest["published_sha256"]
        )
    except (ValueError, RecursionError) as error:
        raise DomainError("Bundle contains invalid canonical JSON values.") from error
    if not checksums_match:
        raise DomainError("Bundle record or publication checksum mismatch.")
    try:
        digests, originals, registries = _authorized_artifacts(records)
    except (KeyError, TypeError) as error:
        raise DomainError(
            "Bundle has invalid source snapshot or access records."
        ) from error
    encoded = bundle["artifacts"]
    _validate_artifact_manifest(encoded, manifest["artifact_sha256"], digests)
    if packed_handle is None:
        if size > MAX_BUNDLE_BYTES and not (originals or registries):
            raise DomainError("Bundle exceeds the size limit.")
        staged = _decode_artifacts(encoded)
    else:
        original_sizes = {a.digest: a.size for a in registries} | originals
        limits = {
            digest: original_sizes.get(digest, MAX_BUNDLE_BYTES) for digest in digests
        }
        staged = PackedArtifacts(packed_handle, encoded, limits)
    validate_pdf_originals(staged, originals)
    validate_registry_originals(staged, registries)
    return version, project_id, records, published, staged


def _insert_rows(conn, table: str, rows: list[dict]) -> None:
    if rows:
        relation = sql.Identifier("asterism", table)
        statement = sql.SQL(
            "insert into {} select * from jsonb_populate_recordset(null::{}, %s)"
        ).format(relation, relation)
        conn.execute(statement, (Jsonb(rows),))


def _insert_records(conn, records: dict, keys: dict) -> None:
    for table in keys:
        rows = records[table]
        if table == "identity_decision":
            # Bundle order is by ID. Restore the referenced merge before its reversal.
            _insert_rows(
                conn, table, [row for row in rows if row.get("reverses_id") is None]
            )
            _insert_rows(
                conn, table, [row for row in rows if row.get("reverses_id") is not None]
            )
        else:
            _insert_rows(conn, table, rows)


def _restore_records(conn, records: dict, keys: dict) -> None:
    previous = conn.execute(
        "select current_setting('asterism.replaying_bundle', true) as setting"
    ).fetchone()["setting"]
    # Preserve recorded event sequence and keep legacy imports free of generated events.
    conn.execute("set local asterism.replaying_bundle = 'on'")
    _insert_records(conn, records, keys)
    conn.execute(
        "select set_config('asterism.replaying_bundle', %s, true)", (previous or "off",)
    )


def _validate_anchors(records: dict, staged) -> None:
    digest_by_snapshot = {
        snapshot["id"]: snapshot["sha256"] for snapshot in records["source_snapshot"]
    }
    for evidence in records["evidence_item"]:
        verify_source_excerpt(
            staged, digest_by_snapshot[evidence["snapshot_id"]], evidence
        )


def import_bundle(conn, artifacts, owner: str, source: Path) -> dict:
    with source.open("rb") as handle:
        return _import_from_handle(conn, artifacts, owner, handle)


def _import_from_handle(conn, artifacts, owner, handle):
    bundle, size, packed = _read_bundle(handle)
    version, project_id, records, published, staged = _validate_bundle(
        bundle, owner, size, handle if packed else None
    )
    keys = VERSIONED_RECORD_KEYS[version]
    try:
        with conn.transaction():
            if conn.execute(
                "select 1 from project where id = %s", (project_id,)
            ).fetchone():
                raise DomainError("Bundle identifier collision for project.")
            _restore_records(conn, records, keys)
            if version >= LIVE_VERSION:
                hold_imported_runs(conn, project_id)
            stored = _version_records(_read_records(conn, project_id, keys), version)
            if _canonical(stored) != _canonical(records):
                raise DomainError(
                    "Bundle records do not match the canonical storage schema."
                )
            _validate_anchors(records, staged)
            validate_publications(conn, staged, project_id)
            _validate_history(conn, staged, project_id, version)
            if _published_ids(conn, staged, owner, project_id, version) != published:
                raise DomainError(
                    "Bundle publication projection does not match eligible findings."
                )
            # Store bytes only after validation. A failed database commit can at most
            # leave an unreferenced content-addressed file, never a missing reference.
            for digest in bundle["manifest"]["artifact_sha256"]:
                if artifacts.put(staged.read(digest)) != digest:
                    raise DomainError(
                        "Stored artifact checksum does not match the bundle."
                    )
    except errors.UniqueViolation as error:
        raise DomainError(
            "Bundle contains an identifier collision or duplicate record."
        ) from error
    except (DataError, IntegrityError) as error:
        raise DomainError(
            "Bundle contains invalid records or broken references."
        ) from error
    return {"project_id": str(project_id), "published_claim_revision_ids": published}
