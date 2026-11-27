"""Bind an adapter submission to an approved task and its captured source."""

import re
from uuid import UUID

from ...evidence.capture import Candidate, parse_candidate
from ...store import DomainError


PROTOCOL_VERSION = 1
_ID_FIELDS = ("task_id", "scope_id", "snapshot_id")
_BINDING_FIELDS = (*_ID_FIELDS, "source_sha256")
_FIELDS = frozenset(("version", *_BINDING_FIELDS, "candidate"))
_SHA256 = re.compile(r"[0-9a-f]{64}")


class AdapterContractError(DomainError):
    """An adapter request or submission violates the offline protocol."""


def _canonical_uuid(value) -> bool:
    if type(value) is not str or len(value) != 36:
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _parse_envelope(envelope: dict) -> Candidate:
    if type(envelope) is not dict or envelope.keys() != _FIELDS:
        raise AdapterContractError("Adapter envelope has unexpected or missing fields")
    version = envelope["version"]
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise AdapterContractError("Unsupported adapter protocol version")
    if not all(_canonical_uuid(envelope[field]) for field in _ID_FIELDS):
        raise AdapterContractError("Invalid adapter task, scope, or snapshot ID")
    digest = envelope["source_sha256"]
    if type(digest) is not str or not _SHA256.fullmatch(digest):
        raise AdapterContractError("Invalid adapter source checksum")
    candidate = envelope["candidate"]
    if type(candidate) is not dict:
        raise AdapterContractError("Invalid adapter candidate")
    try:
        return parse_candidate(candidate)
    except DomainError as exc:
        raise AdapterContractError("Invalid adapter candidate") from exc


def make_request(
    task_id: UUID,
    scope_id: UUID,
    snapshot_id: UUID,
    source_digest: str,
    candidate: Candidate,
) -> dict:
    """Build a JSON request from the coordinator's approved task, with no source bytes."""
    if not all(isinstance(value, UUID) for value in (task_id, scope_id, snapshot_id)):
        raise AdapterContractError(
            "Adapter request requires UUID task, scope, and snapshot IDs"
        )
    if not isinstance(candidate, Candidate):
        raise AdapterContractError("Invalid adapter candidate")
    request = {
        "version": PROTOCOL_VERSION,
        "task_id": str(task_id),
        "scope_id": str(scope_id),
        "snapshot_id": str(snapshot_id),
        "source_sha256": source_digest,
        "candidate": candidate.to_input(),
    }
    if _parse_envelope(request) != candidate:
        raise AdapterContractError(
            "Adapter request candidate does not match its typed fields"
        )
    return request


def authorize_submission(request: dict, response: dict) -> Candidate:
    """Check task identity and exact candidate data before common evidence review."""
    approved = _parse_envelope(request)
    submitted = _parse_envelope(response)
    if any(response[field] != request[field] for field in _BINDING_FIELDS):
        raise AdapterContractError(
            "Adapter submission does not match the approved task or source"
        )
    if submitted != approved:
        raise AdapterContractError(
            "Adapter submission does not match the approved candidate"
        )
    return submitted
