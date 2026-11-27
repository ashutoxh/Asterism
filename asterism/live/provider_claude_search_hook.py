"""Standalone Claude Code hook copied into the isolated search workspace."""

import json
import sys
from pathlib import Path


_LIMIT = 1024 * 1024


def _pairs(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _constant(_):
    raise ValueError("Invalid JSON number")


def _read(stream) -> dict:
    data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("Oversized hook payload")
    result = json.loads(
        data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant
    )
    if not isinstance(result, dict):
        raise ValueError("Invalid hook payload")
    return result


def _load(path: Path) -> dict:
    with path.open("rb") as stream:
        return _read(stream)


def _record(path: Path, record: dict) -> None:
    encoded = json.dumps(record, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > _LIMIT:
        raise ValueError("Oversized hook receipt")
    with path.open("xb") as stream:
        stream.write(encoded)


def matches_policy(arguments, approved: dict) -> bool:
    if not isinstance(arguments, dict):
        return False
    canonical = arguments.copy()
    for key in ("allowed_domains", "blocked_domains"):
        if canonical.get(key) == []:
            canonical.pop(key)
    if canonical.get("mode") == "standard":
        canonical.pop("mode")
    return canonical == approved


def _bound_call(event: dict, approved: dict) -> dict:
    call_id = event.get("tool_use_id")
    arguments = event.get("tool_input")
    if (
        event.get("tool_name") != "WebSearch"
        or not isinstance(call_id, str)
        or not 0 < len(call_id) <= 128
        or not matches_policy(arguments, approved)
    ):
        raise ValueError("Discovery tool call lacks approval")
    return {"id": call_id, "input": arguments}


def main(workspace: Path) -> int:
    try:
        event = _read(sys.stdin.buffer)
        call = _bound_call(event, _load(workspace / "search-policy.json"))
        prior = workspace / "search-approved.json"
        if event.get("hook_event_name") == "PreToolUse":
            _record(prior, call)
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "allow",
                        }
                    }
                )
            )
        elif event.get("hook_event_name") == "PostToolUse":
            if _load(prior) != call or not isinstance(event.get("tool_response"), dict):
                raise ValueError("Discovery result lacks a matching approval")
            _record(
                workspace / "search-results.json",
                {**call, "response": event["tool_response"]},
            )
        else:
            raise ValueError("Unexpected hook event")
    except (OSError, ValueError, RecursionError):
        print(
            "Asterism could not authorize or record the native search.", file=sys.stderr
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parent))
