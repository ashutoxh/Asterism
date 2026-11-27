"""Normalize the three private mock reply formats without calling providers."""

import json

from ...store import DomainError


ADAPTERS = ("local-model", "claude", "codex")
MAX_SUBMISSION_BYTES = 64 * 1024


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DomainError("Mock reply JSON contains a duplicate key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise DomainError("Mock reply JSON requires finite numbers")


def _utf8_json(value: dict) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def decode_json_object(
    raw: str | bytes, *, max_bytes: int = MAX_SUBMISSION_BYTES
) -> dict:
    """Read strict, bounded UTF-8 JSON without weakening object-key integrity."""
    if not isinstance(raw, (bytes, str)) or len(raw) > max_bytes:
        raise DomainError("Mock reply JSON exceeds its byte limit or is not text")
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        elif len(raw.encode("utf-8")) > max_bytes:
            raise DomainError("Mock reply JSON exceeds its byte limit")
        value = json.loads(
            raw, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant
        )
        if not isinstance(value, dict):
            raise DomainError("Mock reply JSON must contain one object")
        # Python's decoder can produce non-finite floats or escaped lone surrogates.
        _utf8_json(value)
    except DomainError:
        raise
    except (ValueError, RecursionError) as exc:
        raise DomainError("Mock reply must be valid UTF-8 JSON") from exc
    return value


def _submission_bytes(submission: dict) -> bytes:
    if not isinstance(submission, dict):
        raise DomainError("Mock reply submission must be a JSON object")
    try:
        raw = _utf8_json(submission)
    except (TypeError, ValueError, RecursionError) as exc:
        raise DomainError("Mock reply submission must be valid UTF-8 JSON") from exc
    if len(raw) > MAX_SUBMISSION_BYTES:
        raise DomainError("Mock reply submission exceeds its byte limit")
    return raw


def _require_keys(value, *keys: str) -> None:
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise DomainError("Unexpected fields in mock provider reply")


def _text_submission(text) -> dict:
    if not isinstance(text, str):
        raise DomainError("Mock provider text submission must be a string")
    return decode_json_object(text)


def encode_mock_reply(name: str, submission: dict) -> dict:
    """Render a submission as one successful reply in the chosen mock format."""
    if name not in ADAPTERS:
        raise DomainError("Unsupported mock worker adapter")
    raw = _submission_bytes(submission)
    validated = decode_json_object(raw)
    if name == "claude":
        return {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "structured_output": validated,
        }
    text = raw.decode("utf-8")
    if name == "local-model":
        return {"done": True, "message": {"role": "assistant", "content": text}}
    return {"type": "item.completed", "item": {"type": "agent_message", "text": text}}


def decode_reply(name: str, reply: dict) -> dict:
    """Extract only the submission of a successful, final mock reply."""
    if name == "local-model":
        _require_keys(reply, "done", "message")
        message = reply["message"]
        _require_keys(message, "role", "content")
        if reply["done"] is not True or message["role"] != "assistant":
            raise DomainError("Local model reply must be a completed assistant message")
        return _text_submission(message["content"])
    if name == "claude":
        _require_keys(reply, "type", "subtype", "is_error", "structured_output")
        if (
            reply["type"] != "result"
            or reply["subtype"] != "success"
            or reply["is_error"] is not False
        ):
            raise DomainError("Claude reply must be a successful structured result")
        return decode_json_object(_submission_bytes(reply["structured_output"]))
    if name == "codex":
        _require_keys(reply, "type", "item")
        item = reply["item"]
        _require_keys(item, "type", "text")
        if reply["type"] != "item.completed" or item["type"] != "agent_message":
            raise DomainError("Codex reply must be a completed agent message")
        return _text_submission(item["text"])
    raise DomainError("Unsupported mock worker adapter")
