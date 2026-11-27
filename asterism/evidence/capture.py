"""Read a bounded local manifest and preserve exact UTF-8 source anchors."""

import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from ..store import DomainError
from .review import CLAIM_TYPES, ENTITY_NAME, normalize_amount


MAX_MANIFEST_BYTES = 256 * 1024
MAX_SOURCE_BYTES = 128 * 1024
MAX_CANDIDATES = 100
DEMO_MANIFEST = Path(__file__).resolve().with_name("fixtures") / "announcement.json"
NAME = re.compile(ENTITY_NAME)
SOURCE_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.txt")
CASE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


@dataclass(frozen=True)
class Candidate:
    case_id: str
    subject: str
    work: str
    predicate: str
    event_on: date
    money_original: str
    amount: Decimal
    quotation: str | None

    def to_input(self) -> dict:
        return {
            "id": self.case_id,
            "subject": self.subject,
            "work": self.work,
            "predicate": self.predicate,
            "event_on": self.event_on.isoformat(),
            "money_original": self.money_original,
            "quotation": self.quotation,
        }

    def claim(self) -> dict:
        event_state, amount_kind = CLAIM_TYPES[self.predicate]
        return {
            "subject_name": self.subject,
            "subject_kind": "organization",
            "work_name": self.work,
            "work_kind": "work",
            "predicate": self.predicate,
            "event_on": self.event_on,
            "money_original": self.money_original,
            "amount": self.amount,
            "amount_kind": amount_kind,
            "event_state": event_state,
            "attribution": "studio_announcement",
            "currency": "INR",
            "unit": "crore",
        }

    def identity(self) -> str:
        return json.dumps(
            (
                self.subject,
                self.work,
                self.predicate,
                self.event_on.isoformat(),
                self.money_original,
                self.quotation,
            ),
            ensure_ascii=False,
        )


@dataclass(frozen=True)
class Capture:
    payload: bytes
    text: str
    digest: str
    published_on: date
    candidates: tuple[Candidate, ...]

    def matching_anchors(self, quotation: str | None) -> list[dict]:
        anchors = []
        offset = 0
        for line in self.text.split("\n"):
            if line == quotation:
                anchors.append(
                    {
                        "start_offset": offset,
                        "end_offset": offset + len(line),
                        "quotation": line,
                    }
                )
            offset += len(line) + 1
        return anchors


def read_bounded_local(
    path: Path | str, limit: int, *, directory_fd: int | None = None
) -> bytes:
    # Reject links and special files before their contents can enter the pipeline.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise DomainError("Fixture input must be a regular local file")
        payload = handle.read(limit + 1)
    if len(payload) > limit:
        raise DomainError("Fixture input exceeds its size limit")
    return payload


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DomainError("Duplicate field in fixture manifest")
        result[key] = value
    return result


def _string(value, label, *, limit=256, pattern=None):
    if not isinstance(value, str) or not 0 < len(value) <= limit or "\x00" in value:
        raise DomainError(f"Invalid {label} in fixture manifest")
    if pattern is not None and not pattern.fullmatch(value):
        raise DomainError(f"Invalid {label} in fixture manifest")
    return value


def _date(value, label) -> date:
    try:
        parsed = date.fromisoformat(_string(value, label, limit=10))
    except ValueError as exc:
        raise DomainError(f"Invalid {label} in fixture manifest") from exc
    if parsed.isoformat() != value:
        raise DomainError(f"Invalid {label} in fixture manifest")
    return parsed


def parse_candidate(value) -> Candidate:
    fields = {
        "id",
        "subject",
        "work",
        "predicate",
        "event_on",
        "money_original",
        "quotation",
    }
    if not isinstance(value, dict) or set(value) != fields:
        raise DomainError("Unexpected or missing candidate fields in fixture manifest")
    predicate = _string(value["predicate"], "predicate")
    if predicate not in CLAIM_TYPES:
        raise DomainError("Unsupported fixture predicate")
    money = _string(value["money_original"], "money amount", limit=64)
    if money.startswith("up to ") != (predicate == "financing_target"):
        raise DomainError("Fixture amount form does not match the predicate")
    try:
        amount = normalize_amount(money)
    except ValueError as exc:
        raise DomainError("Invalid INR crore amount in fixture manifest") from exc
    quote = value["quotation"]
    if quote is not None:
        quote = _string(quote, "quotation", limit=512)
        try:
            quote.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise DomainError("Invalid Unicode quotation in fixture manifest") from exc
    return Candidate(
        _string(value["id"], "candidate ID", pattern=CASE_ID),
        _string(value["subject"], "subject", limit=80, pattern=NAME),
        _string(value["work"], "work", limit=80, pattern=NAME),
        predicate,
        _date(value["event_on"], "event date"),
        money,
        amount,
        quote,
    )


def capture(manifest_path: Path) -> Capture:
    directory_fd = os.open(manifest_path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        raw = read_bounded_local(
            manifest_path.name, MAX_MANIFEST_BYTES, directory_fd=directory_fd
        )
        try:
            manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise DomainError("Fixture manifest must be UTF-8 JSON") from exc
        fields = {"version", "source", "published_on", "candidates"}
        if not isinstance(manifest, dict) or set(manifest) != fields:
            raise DomainError("Unexpected or missing fixture manifest fields")
        if type(manifest["version"]) is not int or manifest["version"] != 1:
            raise DomainError("Unsupported fixture manifest version")
        source = _string(
            manifest["source"], "local source filename", pattern=SOURCE_NAME
        )
        published_on = _date(manifest["published_on"], "source publication date")
        raw_candidates = manifest["candidates"]
        if (
            not isinstance(raw_candidates, list)
            or not 0 < len(raw_candidates) <= MAX_CANDIDATES
        ):
            raise DomainError("Invalid candidate list size in fixture manifest")
        candidates = tuple(parse_candidate(value) for value in raw_candidates)
        if len({candidate.case_id for candidate in candidates}) != len(candidates):
            raise DomainError("Duplicate candidate ID in fixture manifest")
        payload = read_bounded_local(
            source, MAX_SOURCE_BYTES, directory_fd=directory_fd
        )
    finally:
        os.close(directory_fd)
    return source_capture(payload, published_on, candidates)


def source_capture(
    payload: bytes, published_on: date, candidates: tuple[Candidate, ...] = ()
) -> Capture:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DomainError("Fixture source must be UTF-8 text") from exc
    return Capture(payload, text, sha256(payload).hexdigest(), published_on, candidates)
