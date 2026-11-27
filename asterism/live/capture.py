"""Capture only inert text from public HTTP endpoints within the approved scope."""

import http.client
import ipaddress
import re
import socket
import ssl
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import Message
from hashlib import sha256
from queue import Empty, Queue
from threading import BoundedSemaphore, Thread, Timer
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from ..store import DomainError
from .contracts import CapturedPage, Scope
from .documents import MAX_DOCUMENT_TEXT_BYTES
from .parser_worker import parse_source
from .pdf_worker import MAX_PDF_BYTES, DecoderUnavailable, extract_pdf_sandboxed


MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_TEXT_BYTES = MAX_DOCUMENT_TEXT_BYTES
MAX_REDIRECTS = 5
FETCH_SECONDS = 25
DNS_SECONDS = 4
_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
_LOCAL_SUFFIXES = (
    ".localhost",
    ".localdomain",
    ".local",
    ".internal",
    ".intranet",
    ".corp",
    ".home",
    ".lan",
    ".arpa",
    ".test",
    ".invalid",
    ".example",
    ".onion",
)
_REDIRECTS = {301, 302, 303, 307, 308}
_PORTS = {"http": 80, "https": 443}
_IETF_V4 = ipaddress.ip_network("192.0.0.0/24")
_TUNNELED_V6 = tuple(
    ipaddress.ip_network(network)
    for network in (
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "2001::/32",
        "2002::/16",
    )
)
_DNS_SLOTS = BoundedSemaphore(3)


class CaptureGap(DomainError):
    """A safe, user-visible reason an authorized discovery lead could not be used."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class _Destination:
    url: str
    scheme: str
    host: str
    port: int
    target: str


@dataclass(frozen=True)
class _Reply:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes

    def header(self, name: str) -> str | None:
        values = [value.strip() for key, value in self.headers if key.lower() == name]
        if len(values) > 1:
            raise CaptureGap(
                "invalid_response", "The source returned ambiguous response headers."
            )
        return values[0] if values else None


def _matches(host: str, domains: list[str]) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _destination(url: str, scope: Scope) -> _Destination:
    if (
        not isinstance(url, str)
        or not url
        or len(url) > 2048
        or "\\" in url
        or any(
            character.isspace() or ord(character) < 32 or ord(character) == 127
            for character in url
        )
    ):
        raise CaptureGap("invalid_url", "Use a valid public web URL for this source.")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        port = parts.port
    except (ValueError, UnicodeError) as exc:
        raise CaptureGap(
            "invalid_url", "Use a valid public web URL for this source."
        ) from exc
    if (
        parts.scheme not in _PORTS
        or parts.username is not None
        or parts.password is not None
        or "%" in parts.netloc
    ):
        raise CaptureGap(
            "blocked_url", "Use public HTTP or HTTPS without URL credentials."
        )
    if port is not None and port != _PORTS[parts.scheme]:
        raise CaptureGap(
            "blocked_url", "The source must use the standard HTTP or HTTPS port."
        )
    if len(host) > 253 or not _HOST.fullmatch(host) or host.endswith(_LOCAL_SUFFIXES):
        raise CaptureGap(
            "blocked_host", "The source must identify a public web hostname."
        )
    if _matches(host, scope.excluded_domains) or (
        scope.domains and not _matches(host, scope.domains)
    ):
        raise CaptureGap(
            "out_of_scope", "The source hostname is outside the approved domains."
        )

    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
    target = path if not query else f"{path}?{query}"
    return _Destination(
        urlunsplit((parts.scheme, host, path, query, "")),
        parts.scheme,
        host,
        _PORTS[parts.scheme],
        target,
    )


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise CaptureGap("timeout", "The source request exceeded its time limit.")
    return remaining


def _dns_records(host: str, port: int, deadline: float) -> list:
    if not _DNS_SLOTS.acquire(timeout=min(_remaining(deadline), DNS_SECONDS)):
        raise CaptureGap(
            "dns_unavailable",
            "The public hostname could not be resolved within the time limit.",
        )
    result = Queue(maxsize=1)

    def resolve() -> None:
        try:
            records = socket.getaddrinfo(
                f"{host}.", port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
            )
        except OSError as exc:
            records = exc
        finally:
            _DNS_SLOTS.release()
        result.put(records)

    thread = Thread(target=resolve, daemon=True)
    try:
        thread.start()
    except RuntimeError as exc:
        _DNS_SLOTS.release()
        raise CaptureGap(
            "dns_unavailable", "The public hostname could not be resolved."
        ) from exc
    try:
        records = result.get(timeout=min(_remaining(deadline), DNS_SECONDS))
    except Empty as exc:
        raise CaptureGap(
            "dns_unavailable",
            "The public hostname could not be resolved within the time limit.",
        ) from exc
    if isinstance(records, OSError):
        raise CaptureGap(
            "dns_unavailable", "The public hostname could not be resolved."
        ) from records
    return records


def _is_public(address) -> bool:
    if (
        not address.is_global
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return False
    if isinstance(address, ipaddress.IPv6Address):
        return (
            not address.ipv4_mapped
            and not address.is_site_local
            and not any(address in network for network in _TUNNELED_V6)
        )
    return address not in _IETF_V4


def _resolve(destination: _Destination, deadline: float) -> tuple[int, tuple]:
    records = _dns_records(destination.host, destination.port, deadline)
    endpoints = []
    for family, _, _, _, sockaddr in records:
        if family not in (socket.AF_INET, socket.AF_INET6):
            continue
        try:
            address = ipaddress.ip_address(sockaddr[0])
        except ValueError as exc:
            raise CaptureGap(
                "blocked_address",
                "The source hostname did not resolve solely to public addresses.",
            ) from exc
        expected_family = socket.AF_INET if address.version == 4 else socket.AF_INET6
        if (
            not _is_public(address)
            or family != expected_family
            or sockaddr[1] != destination.port
            or (family == socket.AF_INET6 and sockaddr[3])
        ):
            raise CaptureGap(
                "blocked_address",
                "The source hostname did not resolve solely to public addresses.",
            )
        endpoints.append((family, sockaddr))
    if not endpoints:
        raise CaptureGap(
            "dns_unavailable", "The source hostname has no supported public address."
        )
    return endpoints[0]


def _tls_context() -> ssl.SSLContext:
    if sys.platform == "darwin":
        import truststore

        # macOS can build chains the Python CA bundle cannot complete.
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return ssl.create_default_context()


def _request(
    destination: _Destination,
    endpoint: tuple[int, tuple],
    deadline: float,
    *,
    accept: str = "text/html, text/plain, application/pdf, application/json",
    max_bytes: int | None = None,
) -> _Reply:
    timeout = _remaining(deadline)
    family, address = endpoint
    connection = http.client.HTTPConnection(
        destination.host, destination.port, timeout=timeout
    )
    try:
        wire = [socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)]
    except OSError as exc:
        raise CaptureGap(
            "http_unavailable",
            "The approved public source could not be reached safely.",
        ) from exc

    def interrupt() -> None:
        try:
            wire[0].shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        wire[0].close()

    timer = Timer(timeout, interrupt)
    timer.daemon = True
    timer.start()
    try:
        wire[0].settimeout(timeout)
        wire[0].connect(address)
        if ipaddress.ip_address(wire[0].getpeername()[0]) != ipaddress.ip_address(
            address[0]
        ):
            raise CaptureGap(
                "blocked_address",
                "The source connection did not stay on its approved public address.",
            )
        if destination.scheme == "https":
            context = _tls_context()
            wire[0] = context.wrap_socket(
                wire[0], server_hostname=destination.host, do_handshake_on_connect=False
            )
            wire[0].settimeout(_remaining(deadline))
            wire[0].do_handshake()
        # Attaching the verified socket keeps http.client from resolving the host again.
        connection.sock = wire[0]
        connection.request(
            "GET",
            destination.target,
            headers={
                "Accept": accept,
                "Accept-Encoding": "identity",
                "Connection": "close",
                "User-Agent": "Asterism/1.0 (authorized evidence capture)",
            },
        )
        with connection.getresponse() as response:
            headers = tuple(response.getheaders())
            reply = _Reply(response.status, headers, b"")
            if reply.status != 200:
                return reply
            if (reply.header("content-encoding") or "identity").lower() != "identity":
                raise CaptureGap(
                    "unsupported_encoding",
                    "The source returned encoded content instead of plain evidence bytes.",
                )
            ct_raw = (reply.header("content-type") or "").split(";", 1)[0].strip().lower()
            response_limit = (
                max_bytes
                if max_bytes is not None
                else (MAX_PDF_BYTES if ct_raw == "application/pdf" else MAX_RESPONSE_BYTES)
            )
            size = reply.header("content-length")
            if size is not None and (
                not size.isascii()
                or not size.isdecimal()
                or len(size) > 10
                or int(size) > response_limit
            ):
                raise CaptureGap(
                    "source_too_large", "The source exceeds the capture size limit."
                )
            chunks = bytearray()
            while len(chunks) <= response_limit:
                wire[0].settimeout(_remaining(deadline))
                chunk = response.read1(
                    min(16_384, response_limit + 1 - len(chunks))
                )
                if not chunk:
                    break
                chunks.extend(chunk)
            if len(chunks) > response_limit:
                raise CaptureGap(
                    "source_too_large", "The source exceeds the capture size limit."
                )
            if size is not None and len(chunks) != int(size):
                raise CaptureGap(
                    "invalid_response", "The source returned incomplete evidence bytes."
                )
            return _Reply(reply.status, reply.headers, bytes(chunks))
    except (socket.timeout, TimeoutError) as exc:
        raise CaptureGap(
            "timeout", "The source request exceeded its time limit."
        ) from exc
    except (OSError, http.client.HTTPException) as exc:
        _remaining(deadline)
        raise CaptureGap(
            "http_unavailable",
            "The approved public source could not be reached safely.",
        ) from exc
    finally:
        timer.cancel()
        connection.close()
        wire[0].close()


def _content_type(reply: _Reply) -> str:
    raw = reply.header("content-type")
    if not raw:
        raise CaptureGap(
            "unsupported_content", "The source did not identify its evidence format."
        )
    content = Message()
    content["content-type"] = raw
    mime = content.get_content_type()
    if (
        mime
        not in {
            "text/plain",
            "text/html",
            "application/pdf",
            "application/json",
            "application/vnd.api+json",
        }
        or raw.split(";", 1)[0].strip().lower() != mime
    ):
        raise CaptureGap(
            "unsupported_content",
            "This capture accepts static HTML, plain text, public JSON, and public PDF sources.",
        )
    if mime != "application/pdf":
        charset = content.get_content_charset()
        if charset is not None and charset.lower() not in {"utf-8", "utf8"}:
            raise CaptureGap(
                "unsupported_encoding", "The source must provide UTF-8 evidence text."
            )
    return mime


def _check_date_bounds(published, scope: Scope, label: str = "A source") -> None:
    if (scope.date_from or scope.date_to) and published is None:
        if scope.strict_dates:
            raise CaptureGap(
                "date_unknown",
                f"{label} publication date could not be established within the approved date bounds.",
            )
        return
    if published is not None and (
        (scope.date_from and published < scope.date_from)
        or (scope.date_to and published > scope.date_to)
    ):
        raise CaptureGap(
            "out_of_scope",
            "The source publication date is outside the approved date bounds.",
        )


def _page(reply: _Reply, destination: _Destination, scope: Scope, deadline: float) -> CapturedPage:
    mime = _content_type(reply)
    if mime == "application/pdf":
        if len(reply.body) > MAX_PDF_BYTES:
            raise CaptureGap(
                "source_too_large", "The PDF source exceeds the capture size limit."
            )
        # PDF creation metadata dates the file, not its publication.
        _check_date_bounds(None, scope, "A PDF source")
        try:
            extracted = extract_pdf_sandboxed(reply.body, deadline=deadline)
        except DecoderUnavailable as exc:
            raise CaptureGap("decoder_unavailable", str(exc)) from exc
        except ValueError as exc:
            raise CaptureGap("invalid_pdf", str(exc)) from exc
        text = extracted.text
        if "\x00" in text or not text.strip():
            raise CaptureGap("empty_source", "The PDF source contains no usable text.")
        payload = text.encode("utf-8")
        if len(payload) > MAX_TEXT_BYTES:
            raise CaptureGap(
                "source_too_large",
                "The extracted source text exceeds the capture size limit.",
            )
        filename = destination.target.rsplit("/", 1)[-1].split("?", 1)[0]
        title = (filename or destination.host)[:240]
        pdf_meta = {
            "original_sha256": sha256(reply.body).hexdigest(),
            "original_bytes": len(reply.body),
            "original_content_type": "application/pdf",
            "pages_reviewed": extracted.pages_reviewed,
            "captured_pages": list(extracted.captured_pages),
            "pages_with_operator_name": [],
            "extractor": extracted.extractor,
            "text_scope": extracted.text_scope,
        }
        return CapturedPage(
            url=destination.url,
            title=title,
            text=text,
            published_on=None,
            content_type="text/plain",
            retrieved_at=datetime.now(timezone.utc),
            digest=sha256(payload).hexdigest(),
            raw_bytes=reply.body,
            pdf_evidence=pdf_meta,
        )

    kind = {
        "text/html": "html",
        "text/plain": "text",
        "application/json": "json",
        "application/vnd.api+json": "json",
    }[mime]
    parsed = parse_source(reply.body, kind, destination.url, deadline=deadline)
    _check_date_bounds(parsed.published_on, scope)
    return CapturedPage(
        url=destination.url,
        title=parsed.title or destination.host,
        text=parsed.text,
        published_on=parsed.published_on,
        content_type="text/plain" if kind == "json" else mime,
        retrieved_at=datetime.now(timezone.utc),
        digest=sha256(parsed.text.encode()).hexdigest(),
        discovered_links=parsed.links,
    )


def fetch_public_response(url: str, scope: Scope, *, before_request=None,
                          allowed_hosts=(), request_options=None):
    """Apply the same scope, address and request-budget checks to every HTTP hop."""
    deadline = monotonic() + FETCH_SECONDS
    destination = _destination(url, scope)
    for hop in range(MAX_REDIRECTS + 1):
        if allowed_hosts and destination.host not in allowed_hosts:
            raise CaptureGap("out_of_scope", "The URL is outside the registry connector's permitted hosts.")
        endpoint = _resolve(destination, deadline)
        if before_request is not None:
            before_request()
        reply = _request(destination, endpoint, deadline, **(request_options or {}))
        if reply.status == 200:
            return destination, reply, deadline
        if reply.status not in _REDIRECTS:
            raise CaptureGap(
                "http_unavailable", f"The source returned HTTP {reply.status}."
            )
        redirect = reply.header("location")
        if hop == MAX_REDIRECTS or not redirect:
            raise CaptureGap(
                "redirect_limit",
                "The source did not resolve within the permitted redirects.",
            )
        try:
            redirected_url = urljoin(destination.url, redirect)
        except ValueError as exc:
            raise CaptureGap(
                "invalid_url", "The source returned an invalid redirect."
            ) from exc
        next_destination = _destination(redirected_url, scope)
        if destination.scheme == "https" and next_destination.scheme != "https":
            raise CaptureGap(
                "blocked_url",
                "The public source redirected from HTTPS to an insecure connection.",
            )
        destination = next_destination
    raise AssertionError("Capture redirect loop exceeded its bound")



def capture(url: str, scope: Scope, *, before_request=None) -> CapturedPage:
    """Preserve normalized evidence from a public source in the approved scope."""
    from .connectors import connector_for_url, fetch_registry

    connector = connector_for_url(url)
    if connector is not None:
        return fetch_registry(url, scope, connector=connector, before_request=before_request)
    destination, reply, deadline = fetch_public_response(url, scope, before_request=before_request)
    page = _page(reply, destination, scope, deadline)
    _remaining(deadline)
    return page
