"""Extract font-aware page text from captured PDF bytes in an OS sandbox."""

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import monotonic

from .process_limits import MonitorUnavailable, wait_for_parser

MAX_PDF_BYTES = 16 * 1024 * 1024
MAX_PDF_PAGES = 120
MAX_TEXT_BYTES = 256 * 1024
MAX_STDERR_BYTES = 4096
DECODE_TIMEOUT_SECONDS = 15
EXTRACTOR_VERSION = "asterism-poppler-pdf-v2"
_ENCRYPT_REF = re.compile(rb"/Encrypt(?:\s+\d+\s+\d+\s+R|\s*<<)")
_BENIGN_WARNING_PREFIXES = (
    "Syntax Warning:",
    "Config Warning:",
    "Fontconfig warning:",
)


class DecoderUnavailable(ValueError):
    """The trusted decoder or its mandatory OS isolation is unavailable."""


@dataclass(frozen=True)
class PdfExtraction:
    text: str
    pages_reviewed: int
    captured_pages: tuple[int, ...]
    extractor: str
    text_scope: str


def _decoder_command() -> list[str]:
    args = [
        "-layout",
        "-enc",
        "UTF-8",
        "-eol",
        "unix",
        "-l",
        str(MAX_PDF_PAGES + 1),
        "-",
        "-",
    ]
    if sys.platform == "darwin":
        sandbox = Path("/usr/bin/sandbox-exec")
        candidates = (
            (Path("/opt/homebrew"), ("opt/poppler/bin/pdftotext", "bin/pdftotext"), ("Cellar", "opt", "lib", "etc/fonts", "share/poppler")),
            (Path("/usr/local"), ("opt/poppler/bin/pdftotext", "bin/pdftotext"), ("Cellar", "opt", "lib", "etc/fonts", "share/poppler")),
            (Path("/opt/local"), ("bin/pdftotext",), ("lib", "etc/fonts", "share/poppler")),
        )
        for prefix, rel_bins, allow_subdirs in candidates:
            executable = next(
                (prefix / rel for rel in rel_bins if (prefix / rel).is_file()),
                None,
            )
            if sandbox.is_file() and executable is not None:
                resolved = executable.resolve()
                # The decoder sees system resources and read-only package libraries, plus its stdio.
                rules = "\n".join(
                    f'(allow file-read* file-map-executable (subpath "{prefix / sub}"))'
                    if sub in {"Cellar", "opt", "lib"}
                    else f'(allow file-read* (subpath "{prefix / sub}"))'
                    for sub in allow_subdirs
                )
                profile = (
                    '(version 1)\n'
                    '(deny default)\n'
                    '(import "system.sb")\n'
                    f'(allow process-exec (literal "{resolved}"))\n'
                    '(allow file-read-metadata sysctl-read)\n'
                    f"{rules}\n"
                )
                return [str(sandbox), "-p", profile, str(resolved), *args]
    if sys.platform.startswith("linux"):
        sandbox = Path("/usr/bin/bwrap")
        executable = Path("/usr/bin/pdftotext")
        if sandbox.is_file() and executable.is_file():
            return [
                str(sandbox),
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--ro-bind",
                "/usr",
                "/usr",
                "--ro-bind-try",
                "/lib",
                "/lib",
                "--ro-bind-try",
                "/lib64",
                "/lib64",
                "--ro-bind-try",
                "/etc/fonts",
                "/etc/fonts",
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--chdir",
                "/",
                "--",
                str(executable),
                *args,
            ]
    raise DecoderUnavailable("PDF capture requires Poppler and a supported OS sandbox")


def _benign_poppler_warnings(diagnostic: bytes) -> bool:
    if len(diagnostic) > MAX_STDERR_BYTES:
        return False
    lines = [
        line.strip()
        for line in diagnostic.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    return bool(lines) and all(
        line.startswith(_BENIGN_WARNING_PREFIXES) for line in lines
    )


def _decode(raw: bytes, deadline: float) -> bytes:
    # Enforce file and CPU limits before the sandbox execs, without forking Python
    # callbacks in the multithreaded research process. Source and output are anonymous.
    limits = "ulimit -c 0 && ulimit -f 1024 && ulimit -t 12"
    if sys.platform.startswith("linux"):
        limits += " && ulimit -v 524288"
    command = [
        "/bin/sh",
        "-c",
        limits + ' && exec "$@"',
        "pdf-worker",
        *_decoder_command(),
    ]
    with (
        tempfile.TemporaryFile() as source,
        tempfile.TemporaryFile() as output,
        tempfile.TemporaryFile() as errors,
    ):
        source.write(raw)
        source.seek(0)
        with subprocess.Popen(
            command,
            stdin=source,
            stdout=output,
            stderr=errors,
            env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C"},
            cwd="/",
        ) as proc:
            try:
                wait_for_parser(
                    proc, deadline=deadline,
                    memory_bytes=512 * 1024 * 1024,
                )
            except MonitorUnavailable as exc:
                raise DecoderUnavailable("Cannot monitor the isolated PDF decoder") from exc
        errors.seek(0)
        diagnostic = errors.read(MAX_STDERR_BYTES + 1)
        if b"sandbox-exec:" in diagnostic or b"bwrap:" in diagnostic:
            raise DecoderUnavailable(
                "The PDF decoder could not start its required OS sandbox"
            )
        if proc.returncode or (diagnostic and not _benign_poppler_warnings(diagnostic)):
            raise ValueError("The PDF decoder could not reliably extract this document")
        output.seek(0)
        result = output.read(MAX_TEXT_BYTES + 1)
        if len(result) > MAX_TEXT_BYTES:
            raise ValueError("Extracted PDF text exceeds the capture size limit")
        return result


def extract_pdf_sandboxed(raw: bytes, *, deadline: float | None = None) -> PdfExtraction:
    end = monotonic() + DECODE_TIMEOUT_SECONDS
    if deadline is not None:
        end = min(end, deadline)
    if (
        not raw.startswith(b"%PDF-")
        or len(raw) > MAX_PDF_BYTES
        or b"%%EOF" not in raw[-1024:]
    ):
        raise ValueError("Input is not a valid bounded PDF document")
    if _ENCRYPT_REF.search(raw):
        raise ValueError("Encrypted PDF documents are not supported")
    try:
        decoded = _decode(raw, end).decode("utf-8")
    except OSError as exc:
        raise DecoderUnavailable("The isolated PDF decoder could not run") from exc
    if not decoded.endswith("\f"):
        raise ValueError("The PDF decoder returned incomplete page boundaries")
    pages = decoded[:-1].split("\f")
    if len(pages) > MAX_PDF_PAGES:
        raise ValueError("PDF exceeds the page limit for complete evidence capture")
    blocks, captured = [], []
    for number, page in enumerate(pages, 1):
        text = "\n".join(
            " ".join(line.split()) for line in page.splitlines() if line.strip()
        )
        if text:
            if "\ufffd" in text or "\x00" in text:
                raise ValueError("PDF contains undecodable evidence text")
            blocks.append(f"[Page {number}]\n{text}")
            captured.append(number)
    if not blocks:
        raise ValueError("PDF contains no extractable text")
    text = "\n\n".join(blocks)
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError("Extracted PDF text exceeds the capture size limit")
    return PdfExtraction(
        text,
        len(pages),
        tuple(captured),
        EXTRACTOR_VERSION,
        f"Pages 1-{len(pages)} ({len(captured)} with text)",
    )
