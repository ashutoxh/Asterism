"""Offline reply transport for the three provider-shaped fixture adapters."""

from pathlib import Path

from ...evidence.capture import CASE_ID, MAX_CANDIDATES, read_bounded_local
from ...store import DomainError
from .providers import decode_json_object, encode_mock_reply


MAX_REPLAY_BYTES = 1024 * 1024


def load_mock_responses(path: Path) -> dict[str, dict]:
    recording = decode_json_object(
        read_bounded_local(path, MAX_REPLAY_BYTES), max_bytes=MAX_REPLAY_BYTES
    )
    if (
        recording.keys() != {"version", "replies"}
        or type(recording["version"]) is not int
        or recording["version"] != 1
        or not isinstance(recording["replies"], dict)
    ):
        raise DomainError("Expected a version 1 mock response recording")
    replies = recording["replies"]
    if len(replies) > MAX_CANDIDATES or any(
        not CASE_ID.fullmatch(case) for case in replies
    ):
        raise DomainError("Mock response recording has invalid case IDs")
    if any(not isinstance(reply, dict) for reply in replies.values()):
        raise DomainError("Each mock response must be a JSON object")
    return replies


def call_mock(adapter: str, request: dict, *, replay: bool, reply: dict | None) -> dict:
    if not replay:
        return encode_mock_reply(adapter, request)
    if reply is None:
        raise DomainError("No mock response recorded for the approved case")
    return reply
