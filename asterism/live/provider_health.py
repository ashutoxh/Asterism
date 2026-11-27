"""Check configured model access with vendor metadata requests only."""

from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from ..store import DomainError
from .provider_http import (
    API_PROVIDERS,
    _headers,
    _NoRedirects,
    _safe_id,
    decode_object,
)

_MODEL_TESTS = {"openai": "object", "anthropic": "type"}
_TIMEOUT = 8
_RESPONSE_LIMIT = 128 * 1024


def can_test(provider: str) -> bool:
    return provider in _MODEL_TESTS


def _read_metadata(stream, deadline: float) -> dict:
    payload = bytearray()
    while chunk := stream.read1(min(16_384, _RESPONSE_LIMIT + 1 - len(payload))):
        payload.extend(chunk)
        if len(payload) > _RESPONSE_LIMIT or monotonic() >= deadline:
            raise DomainError("Model metadata exceeded the response limit")
    if monotonic() >= deadline:
        raise DomainError("Model metadata exceeded the response limit")
    return decode_object(bytes(payload), maximum=_RESPONSE_LIMIT)


def _http_failure(code: int) -> str:
    if code in (401, 403):
        return f"The provider denied this key or its model access (HTTP {code})."
    if code == 404:
        return "The configured model was not found or is unavailable to this key (HTTP 404)."
    if code == 429:
        return "The provider rate-limited this check (HTTP 429)."
    return f"The provider did not return model metadata (HTTP {code})."


def check_api_model(provider: str, key: str, model: str) -> dict:
    if not can_test(provider):
        raise DomainError("This provider supports local readiness checks only")
    if not key or any(not 33 <= ord(character) <= 126 for character in key):
        return {"ok": False, "message": "Set a valid API key to test the connection."}
    if not _safe_id(model) or model in {".", ".."}:
        return {"ok": False, "message": "Set a valid model ID to test the connection."}

    base, _ = API_PROVIDERS[provider]
    path = f"{base.rsplit('/', 1)[0]}/models/{quote(model, safe='')}"
    request = Request(path, headers=_headers(provider, key), method="GET")
    opener = build_opener(ProxyHandler({}), _NoRedirects())
    deadline = monotonic() + _TIMEOUT
    try:
        with opener.open(request, timeout=_TIMEOUT) as stream:
            metadata = _read_metadata(stream, deadline)
    except HTTPError as error:
        code = error.code
        error.close()
        return {"ok": False, "message": _http_failure(code)}
    except (OSError, HTTPException):
        return {
            "ok": False,
            "message": "Could not reach the provider for model metadata.",
        }
    except DomainError:
        return {
            "ok": False,
            "message": "Could not verify the provider's model metadata.",
        }

    model_id = _safe_id(metadata.get("id"))
    if (
        not model_id
        or metadata.get(_MODEL_TESTS[provider]) != "model"
        or (provider == "openai" and model_id != model)
    ):
        return {
            "ok": False,
            "message": "Could not verify the provider's model metadata.",
        }
    return {
        "ok": True,
        "message": "The provider confirmed access to the configured model.",
    }
