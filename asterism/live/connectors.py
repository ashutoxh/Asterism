"""Audited structured public-record registry connectors over Asterism's pinned fetch transport."""

from collections import deque
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from .capture import (
    MAX_TEXT_BYTES,
    CaptureGap,
    _destination,
    _remaining,
    fetch_public_response,
)
from .contracts import CapturedPage, Scope
from .documents import DocumentTooLarge, _parse_pub_date, unique_json_keys
from .parser_worker import parse_source

MAX_REGISTRY_BYTES = 2 * 1024 * 1024
MAX_JSON_DEPTH = 64
MAX_JSON_SEPARATORS = 128_000
_LEGACY_MAX_TEXT_BYTES = 128 * 1024
_LEGACY_VERSION = "asterism-registry-json-v1"
REGISTRY_EXTRACTOR_VERSION = "asterism-registry-json-v2"
REGISTRY_EXTRACTOR_VERSIONS = {_LEGACY_VERSION, REGISTRY_EXTRACTOR_VERSION}

CONNECTORS = {
    "sec_edgar": {
        "label": "SEC EDGAR public JSON API",
        "allowed_hosts": ("data.sec.gov",),
        "description": "Official SEC corporate submissions and XBRL company facts",
    },
    "gleif_lei": {
        "label": "GLEIF Global LEI Index API",
        "allowed_hosts": ("api.gleif.org",),
        "description": "Global Legal Entity Identifier records and accounting parent links",
    },
}


def connector_for_url(url: str) -> str | None:
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    for name, spec in CONNECTORS.items():
        if host in spec["allowed_hosts"]:
            return name
    return None


def _flatten_json(value, path: str, lines: list[str], *, limit: int = 800) -> None:
    if len(lines) >= limit:
        return
    if isinstance(value, dict):
        for key in sorted(value):
            child = value[key]
            next_path = f"{path}.{key}"
            _flatten_json(child, next_path, lines, limit=limit)
            if len(lines) >= limit:
                return
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            next_path = f"{path}[{idx}]"
            _flatten_json(item, next_path, lines, limit=limit)
            if len(lines) >= limit:
                return
    elif value is not None:
        rendered = json.dumps(value, ensure_ascii=False)
        lines.append(f"{path} = {rendered}")


def _legacy_registry_text(
    connector: str, url: str, data: dict | list
) -> tuple[str, str, int]:
    """Reproduce field paths and limits used by already-saved v1 captures."""
    lines: list[str] = [f"Registry: {connector}", f"Source: {url}"]
    record_count = 0
    if connector == "gleif_lei" and isinstance(data, dict):
        records = data.get("data")
        if isinstance(records, dict):
            records = [records]
        if isinstance(records, list):
            record_count = len(records)
            for idx, item in enumerate(records[:25]):
                _flatten_json(item, f"$.data[{idx}]", lines)
        else:
            _flatten_json(data, "$", lines)
            record_count = 1
        title = "GLEIF LEI Registry Record"
    elif connector == "sec_edgar" and isinstance(data, dict):
        name = data.get("name") or data.get("entityName") or "SEC EDGAR Filing Record"
        title = f"SEC EDGAR: {name}"[:240]
        _flatten_json(data, "$", lines)
        record_count = 1
    else:
        title = f"Public Registry ({connector})"
        _flatten_json(data, "$", lines)
        record_count = 1
    text = "\n".join(lines)
    if len(text.encode("utf-8")) > _LEGACY_MAX_TEXT_BYTES:
        encoded = text.encode("utf-8")[: _LEGACY_MAX_TEXT_BYTES - 64]
        text = encoded.decode("utf-8", errors="ignore").rsplit("\n", 1)[0]
    return title, text, record_count


def _check_json_structure(raw: bytes) -> None:
    # Bound decoder allocations before json.loads builds containers. Bytes
    # inside quoted keys and values do not count toward the structural budget.
    depth = separators = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:  # backslash
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:  # quote
            quoted = True
        elif byte in b"[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise DocumentTooLarge("JSON exceeds the parser nesting limit.")
        elif byte in b"]}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced JSON document")
        elif byte in b",:":
            separators += 1
            if separators > MAX_JSON_SEPARATORS:
                raise DocumentTooLarge("JSON exceeds the parser field limit.")


def parse_registry_json(raw: bytes, *, version: str = REGISTRY_EXTRACTOR_VERSION):
    _check_json_structure(raw)
    if version == _LEGACY_VERSION:
        return json.loads(raw.decode("utf-8"))
    if version != REGISTRY_EXTRACTOR_VERSION:
        raise ValueError("Unknown registry text representation")

    def invalid_constant(value):
        raise ValueError("Registry record contains a non-finite number")

    try:
        return json.loads(
            raw.decode("utf-8"),
            parse_float=Decimal,
            object_pairs_hook=unique_json_keys,
            parse_constant=invalid_constant,
        )
    except InvalidOperation as exc:
        raise ValueError(
            "Registry record contains an unsupported numeric exponent"
        ) from exc


def _registry_fields(value, path: str):
    if isinstance(value, dict) and value:
        for key in sorted(value):
            suffix = (
                "." + key
                if re.fullmatch(r"[A-Za-z_]\w*", key, re.ASCII)
                else ("[" + json.dumps(key, ensure_ascii=False) + "]")
            )
            yield from _registry_fields(value[key], path + suffix)
    elif isinstance(value, list) and value:
        for index, item in enumerate(value):
            yield from _registry_fields(item, f"{path}[{index}]")
    else:
        rendered = (
            str(value)
            if isinstance(value, Decimal)
            else json.dumps(value, ensure_ascii=False, allow_nan=False)
        )
        yield f"{path} = {rendered}"


def format_registry_json(
    connector: str,
    url: str,
    data: dict | list,
    *,
    version: str = REGISTRY_EXTRACTOR_VERSION,
) -> tuple[str, str, int]:
    if version == _LEGACY_VERSION:
        return _legacy_registry_text(connector, url, data)
    if version != REGISTRY_EXTRACTOR_VERSION:
        raise ValueError("Unknown registry text representation")
    if connector not in CONNECTORS or not isinstance(data, dict):
        raise ValueError("Registry response does not match a supported record")
    records = data
    path = "$"
    count = 1
    if connector == "gleif_lei":
        records = data.get("data")
        if not isinstance(records, (list, dict)) or not records:
            raise CaptureGap(
                "empty_source", "The registry returned no matching records."
            )
        path = "$.data"
        count = len(records) if isinstance(records, list) else 1
        title = "GLEIF LEI Registry Record"
    else:
        name = data.get("name") or data.get("entityName") or "SEC EDGAR Filing Record"
        title = f"SEC EDGAR: {name}"[:240]
    lines = [f"Registry: {connector}", f"Source: {url}"]
    size = len("\n".join(lines).encode("utf-8"))
    for field in _registry_fields(records, path):
        size += len(field.encode("utf-8")) + 1
        if size > MAX_TEXT_BYTES:
            raise CaptureGap(
                "source_too_large",
                "The complete registry record exceeds the capture text limit.",
            )
        lines.append(field)
    return title, "\n".join(lines), count


def fetch_registry(
    url: str, scope: Scope, *, connector: str | None = None, before_request=None
) -> CapturedPage:
    """Fetch an approved public registry JSON record via pinned sockets and host allowlists."""
    selected = connector or connector_for_url(url)
    if selected not in CONNECTORS:
        raise CaptureGap(
            "unsupported_connector",
            "The URL does not belong to a qualified public-record connector.",
        )
    if (scope.date_from or scope.date_to) and scope.strict_dates:
        _destination(url, scope)
        raise CaptureGap(
            "date_unknown",
            "The registry does not establish a source publication date within the approved bounds.",
        )
    destination, reply, deadline = fetch_public_response(
        url,
        scope,
        before_request=before_request,
        allowed_hosts=CONNECTORS[selected]["allowed_hosts"],
        request_options={"accept": "application/json", "max_bytes": MAX_REGISTRY_BYTES},
    )
    raw_ct = (reply.header("content-type") or "").split(";", 1)[0].strip().lower()
    if raw_ct not in {"application/json", "application/vnd.api+json"}:
        raise CaptureGap(
            "unsupported_content",
            "The registry endpoint did not return JSON data.",
        )
    parsed = parse_source(
        reply.body, "registry", destination.url, connector=selected,
        version=REGISTRY_EXTRACTOR_VERSION, deadline=deadline,
    )
    original_digest = sha256(reply.body).hexdigest()
    evidence = {
        "connector": selected,
        "original_sha256": original_digest,
        "original_bytes": len(reply.body),
        "original_content_type": raw_ct,
        "extractor": REGISTRY_EXTRACTOR_VERSION,
        "record_count": parsed.record_count,
    }
    _remaining(deadline)
    return CapturedPage(
        url=destination.url,
        title=parsed.title,
        text=parsed.text,
        published_on=None,
        content_type="text/plain",
        retrieved_at=datetime.now(timezone.utc),
        digest=sha256(parsed.text.encode()).hexdigest(),
        raw_bytes=reply.body,
        registry_evidence=evidence,
    )


_JSON_TITLE_KEYS = ("briefTitle", "officialTitle", "title", "name", "entityName")
_PUBLICATION_KEYS = ("datePublished", "publicationDate", "published_at", "published")


def _record_publication_date(data, host: str) -> date | None:
    if not isinstance(data, dict):
        return None
    candidates = [data.get(key) for key in _PUBLICATION_KEYS]
    if host == "clinicaltrials.gov":
        status = data.get("protocolSection")
        if isinstance(status, dict):
            status = status.get("statusModule")
        if isinstance(status, dict):
            candidates.append(status.get("studyFirstPostDate"))
            posted = status.get("studyFirstPostDateStruct")
            if isinstance(posted, dict):
                candidates.append(posted.get("date"))
    dates = {
        parsed
        for value in candidates
        if isinstance(value, str) and (parsed := _parse_pub_date(value)) is not None
    }
    return dates.pop() if len(dates) == 1 else None


def _find_json_title(data) -> str | None:
    queue = deque([(data, 0)])
    remaining = 150
    while queue and remaining:
        node, depth = queue.popleft()
        remaining -= 1
        if isinstance(node, dict):
            for key in _JSON_TITLE_KEYS:
                value = node.get(key)
                if isinstance(value, str) and value.strip():
                    return " ".join(value.split())
            children = node.values() if depth < 3 else ()
        elif isinstance(node, list) and depth < 2:
            children = node[:5]
        else:
            continue
        for child in children:
            if len(queue) >= remaining:
                break
            if isinstance(child, (dict, list)):
                queue.append((child, depth + 1))
    return None


def format_public_json(url: str, raw: bytes) -> tuple[str, str, date | None]:
    """Deterministically normalize any bounded public JSON API response into inert text."""
    _check_json_structure(raw)
    def invalid_constant(value):
        raise ValueError("JSON document contains a non-finite number")

    try:
        parsed = json.loads(
            raw.decode("utf-8-sig"),
            parse_float=Decimal,
            parse_constant=invalid_constant,
            object_pairs_hook=unique_json_keys,
        )
    except InvalidOperation as exc:
        raise ValueError("JSON document contains an unsupported numeric exponent") from exc
    if not isinstance(parsed, (dict, list)) or not parsed:
        raise CaptureGap("empty_source", "The JSON source returned no usable records.")
    host = (urlsplit(url).hostname or "Public JSON record").lower()
    raw_title = _find_json_title(parsed)
    title = (raw_title or host)[:240]
    published = _record_publication_date(parsed, host)
    lines = [f"Source: {url}"]
    size = len(lines[0].encode("utf-8"))
    for field in _registry_fields(parsed, "$"):
        size += len(field.encode("utf-8")) + 1
        if size > MAX_TEXT_BYTES:
            raise CaptureGap(
                "source_too_large",
                "The normalized JSON text exceeds the capture size limit.",
            )
        lines.append(field)
    return title, "\n".join(lines), published
