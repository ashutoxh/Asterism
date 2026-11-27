"""Bounded subprocess for normalizing public documents during capture and restore."""

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic

CPU_SECONDS = 3
WALL_SECONDS = 6
MEMORY_BYTES = 192 * 1024 * 1024
HEADER_BYTES = 32 * 1024
OUTPUT_BYTES = 2 * 1024 * 1024  # Includes JSON escaping and extracted URLs.


@dataclass(frozen=True)
class ParsedSource:
    text: str
    title: str
    published_on: date | None
    links: list[str]
    record_count: int


def parse_source(
    raw: bytes,
    kind: str,
    url: str,
    *,
    connector: str = "",
    version: str = "",
    deadline: float | None = None,
) -> ParsedSource:
    from .capture import CaptureGap, MAX_RESPONSE_BYTES
    from .connectors import MAX_REGISTRY_BYTES
    from .process_limits import MonitorUnavailable, ParserLimit, wait_for_parser

    max_bytes = MAX_REGISTRY_BYTES if kind == "registry" else MAX_RESPONSE_BYTES
    if len(raw) > max_bytes:
        raise CaptureGap(
            "source_too_large", "The source exceeds the capture size limit."
        )
    end = monotonic() + WALL_SECONDS
    if deadline is not None:
        end = min(end, deadline)
    header = [kind, url, connector, version]
    if sum(map(len, header)) >= HEADER_BYTES:
        raise CaptureGap(
            "invalid_response", "Document metadata exceeds the parser limit."
        )
    encoded_header = json.dumps(header, ensure_ascii=False).encode() + b"\n"
    if len(encoded_header) > HEADER_BYTES:
        raise CaptureGap(
            "invalid_response", "Document metadata exceeds the parser limit."
        )
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output:
        source.write(encoded_header)
        source.write(raw)
        source.seek(0)
        try:
            with subprocess.Popen(
                [sys.executable, "-I", "-B", str(Path(__file__).resolve())],
                stdin=source,
                stdout=output,
                stderr=subprocess.DEVNULL,
                cwd="/",
                env={},
            ) as proc:
                wait_for_parser(proc, deadline=end, memory_bytes=MEMORY_BYTES)
        except ParserLimit as exc:
            raise CaptureGap("parser_limit", str(exc)) from exc
        except (MonitorUnavailable, OSError) as exc:
            raise CaptureGap(
                "parser_unavailable", "The bounded document parser is unavailable."
            ) from exc
        if proc.returncode:
            code = "parser_limit" if proc.returncode < 0 else "parser_unavailable"
            raise CaptureGap(code, "The bounded document parser could not finish.")
        output.seek(0)
        encoded = output.read(OUTPUT_BYTES + 1)
    if not encoded or len(encoded) > OUTPUT_BYTES:
        raise CaptureGap("parser_limit", "Document parsing exceeded its output limit.")
    result = json.loads(encoded)
    if "error" in result:
        raise CaptureGap(result["error"], result["message"])
    if result.get("published_on"):
        result["published_on"] = date.fromisoformat(result["published_on"])
    return ParsedSource(**result)


def _parse(kind, url, connector, version, raw):
    from asterism.live.capture import CaptureGap, MAX_TEXT_BYTES
    from asterism.live.documents import normalized_text, parse_html

    published = None
    links = ()
    title = ""
    count = 0
    if kind == "registry":
        from asterism.live.connectors import format_registry_json, parse_registry_json

        data = parse_registry_json(raw, version=version)
        if not isinstance(data, (dict, list)):
            raise ValueError("Invalid registry record")
        title, text, count = format_registry_json(connector, url, data, version=version)
    elif kind == "json":
        from asterism.live.connectors import format_public_json

        title, text, published = format_public_json(url, raw)
    elif kind in {"html", "text"}:
        try:
            decoded = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CaptureGap(
                "unsupported_encoding", "The source must provide UTF-8 evidence text."
            ) from exc
        if kind == "html":
            parsed = parse_html(decoded, base_url=url)
            text, title, links = parsed.text, parsed.title, parsed.links
            if len(parsed.dates) == 1:
                published = next(iter(parsed.dates))
        else:
            text = normalized_text(decoded)
    else:
        raise ValueError("Unknown document type")
    if "\x00" in text or "\x00" in title:
        raise ValueError("The source contains invalid text data")
    if not text:
        raise CaptureGap("empty_source", "The source contains no usable text.")
    if len(text.encode()) > MAX_TEXT_BYTES:
        raise CaptureGap(
            "source_too_large",
            "The extracted source text exceeds the capture size limit.",
        )
    return dict(
        title=title, text=text, published_on=published, links=links, record_count=count
    )


def _apply_limits() -> None:
    import resource

    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        raise RuntimeError("Unsupported parser limits")
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (OUTPUT_BYTES, OUTPUT_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))


def _main():
    _apply_limits()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from asterism.live.capture import CaptureGap, MAX_RESPONSE_BYTES
    from asterism.live.documents import DocumentTooLarge

    args = json.loads(sys.stdin.buffer.readline(HEADER_BYTES))
    try:
        raw = sys.stdin.buffer.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise DocumentTooLarge("The source exceeds the capture size limit.")
        result = _parse(*args, raw)
    except CaptureGap as exc:
        result = {"error": exc.code, "message": str(exc)}
    except DocumentTooLarge as exc:
        result = {"error": "source_too_large", "message": str(exc)}
    except (MemoryError, RecursionError):
        result = {
            "error": "parser_limit",
            "message": "Document exceeds parser resource limits.",
        }
    except (ValueError, AssertionError):
        result = {
            "error": "invalid_response",
            "message": "The source returned malformed content.",
        }
    sys.stdout.buffer.write(
        json.dumps(result, ensure_ascii=False, default=date.isoformat).encode()
    )


if __name__ == "__main__":
    _main()
