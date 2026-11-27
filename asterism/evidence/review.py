"""Strict review rules for the offline synthetic announcement format."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext


LOCAL_TEXT_REVIEW = "local_text_v1"
HEADER = "ASTERISM SYNTHETIC ANNOUNCEMENT V1"

ENTITY_NAME = r"[A-Za-z0-9]+(?: [A-Za-z0-9]+)*"
_NUMBER = r"(?:0|[1-9][0-9]*|[1-9][0-9]?(?:,[0-9]{2})*,[0-9]{3})(?:\.[0-9]+)?"
_AMOUNT = rf"₹(?P<number>{_NUMBER}) crore"
_MONEY = re.compile(rf"(?:up to )?{_AMOUNT}")
_DATED_LINE = re.compile(r"On (?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2}), (?P<body>.+)")
_ACTOR = rf"(?P<subject>{ENTITY_NAME})"
_WORK = rf"(?P<work>{ENTITY_NAME})"

_TARGET = "financing_target"
_RECEIPT = "financing_receipt"
_NEGATIVE_RECEIPT = "negative_receipt"
_UNDISCLOSED = "undisclosed"
CLAIM_TYPES = {
    _TARGET: ("proposed", "upper_bound"),
    _RECEIPT: ("completed", "exact"),
}

_PATTERNS = {
    _TARGET: re.compile(
        rf"{_ACTOR} announced it plans to seek (?P<money>up to {_AMOUNT}) for {_WORK}\."
    ),
    _RECEIPT: re.compile(
        rf"{_ACTOR} confirmed it received (?P<money>{_AMOUNT}) for {_WORK}\."
    ),
    _NEGATIVE_RECEIPT: re.compile(
        rf"{_ACTOR} stated it had not received financing for {_WORK}\."
    ),
    _UNDISCLOSED: re.compile(
        rf"{_ACTOR} stated financing terms for {_WORK} remain undisclosed\."
    ),
}


def normalize_amount(money_original: str) -> Decimal:
    """Normalize the supported crore expression to exact base INR, at storage scale."""
    match = (
        _MONEY.fullmatch(money_original) if isinstance(money_original, str) else None
    )
    if match is None:
        raise ValueError(
            "Expected an INR crore expression, with optional Indian grouping"
        )
    whole, _, fraction = match["number"].replace(",", "").partition(".")
    fraction = fraction.rstrip("0")
    # A crore moves seven decimal places. NUMERIC(30,6) has room for 24
    # integral places and six fractional places after that shift.
    if len(whole) > 17 or len(fraction) > 13:
        raise ValueError("INR amount cannot be represented exactly as NUMERIC(30,6)")
    value = Decimal(f"{whole}.{fraction}" if fraction else whole)
    with localcontext() as context:
        context.prec = 30
        return value.scaleb(7).quantize(Decimal("0.000001"))


def format_statement(row: dict) -> str:
    phrases = {
        _TARGET: "announced it plans to seek",
        _RECEIPT: "confirmed it received",
    }
    return (
        f"{row['subject_name']} {phrases[row['predicate']]} "
        f"{row['money_original']} for {row['work_name']}."
    )


@dataclass(frozen=True)
class _Record:
    kind: str
    subject: str
    work: str
    event_on: date
    start: int
    end: int
    quotation: str
    money: str | None
    amount: Decimal | None

    @property
    def context(self) -> tuple[str, str, date]:
        return self.subject, self.work, self.event_on


def _parse_record(line: str, start: int) -> _Record:
    dated = _DATED_LINE.fullmatch(line)
    if dated is None:
        raise ValueError("Expected a complete dated announcement record")
    event_on = date.fromisoformat(dated["date"])
    body = dated["body"]
    matches = [(kind, pattern.fullmatch(body)) for kind, pattern in _PATTERNS.items()]
    parsed = [(kind, match) for kind, match in matches if match is not None]
    if len(parsed) != 1:
        raise ValueError("Expected one recognized announcement record form")
    kind, match = parsed[0]
    # These forms contain no currency marker to disambiguate names containing
    # the full phrase that separates the actor and the work.
    separator = {
        _NEGATIVE_RECEIPT: " stated it had not received financing for ",
        _UNDISCLOSED: " stated financing terms for ",
    }.get(kind)
    if separator and body.count(separator) != 1:
        raise ValueError("Announcement record has ambiguous name boundaries")
    money = match.groupdict().get("money")
    amount = normalize_amount(money) if money is not None else None
    return _Record(
        kind,
        match["subject"],
        match["work"],
        event_on,
        start,
        start + len(line),
        line,
        money,
        amount,
    )


def _parse_source(text: str) -> list[_Record]:
    header, *lines = text.removesuffix("\n").split("\n")
    if header != HEADER or not lines:
        raise ValueError("Expected a synthetic announcement header and dated records")
    records = []
    start = len(header) + 1
    for line in lines:
        records.append(_parse_record(line, start))
        start += len(line) + 1
    return records


def _conflicting_context(
    records: list[_Record], anchor: _Record, predicate: str
) -> bool:
    related = [record for record in records if record.context == anchor.context]
    amounts = {record.amount for record in related if record.kind == predicate}
    kinds = {record.kind for record in related}
    return len(amounts) > 1 or (
        bool(amounts)
        and (
            _UNDISCLOSED in kinds
            or (predicate == _RECEIPT and _NEGATIVE_RECEIPT in kinds)
        )
    )


def _valid_claim(row: dict) -> bool:
    modality = (row["event_state"], row["amount_kind"])
    try:
        normalized = normalize_amount(row["money_original"])
    except ValueError:
        return False
    return (
        row["subject_kind"] == "organization"
        and row["work_kind"] == "work"
        and row["attribution"] == "studio_announcement"
        and modality == CLAIM_TYPES.get(row["predicate"])
        and row["money_original"].startswith("up to ") == (row["predicate"] == _TARGET)
        and (row["currency"], row["unit"]) == ("INR", "crore")
        and row["amount"] == normalized
    )


def assess_support(text: str, anchor: dict, row: dict) -> tuple[str, str]:
    """Return review status and reason for a candidate and its complete record anchor."""
    try:
        records = _parse_source(text)
    except ValueError:
        return "held", "Source contains unrecognized or ambiguous announcement context."

    selected = (anchor["start_offset"], anchor["end_offset"], anchor["quotation"])
    statement = next(
        (
            record
            for record in records
            if (record.start, record.end, record.quotation) == selected
        ),
        None,
    )
    if statement is None:
        return "held", "Evidence does not anchor a complete announcement record."
    published_on = row["source_published_on"]
    if published_on is None or any(
        record.event_on > published_on for record in records
    ):
        return "held", "The source publication date does not cover its reported events."
    if not _valid_claim(row):
        return "rejected", "Candidate's typed financial qualifiers are inconsistent."
    if statement.kind == _UNDISCLOSED:
        return "held", "The anchored record leaves the financing terms undisclosed."

    context = (row["subject_name"], row["work_name"], row["event_on"])
    predicate = row["predicate"]
    if statement.context != context:
        if statement.kind == _NEGATIVE_RECEIPT:
            return (
                "held",
                "The negative statement refers to a different actor, work, or event date.",
            )
        return (
            "rejected",
            "The anchored statement concerns a different actor, work, or event date.",
        )
    if _conflicting_context(records, statement, predicate):
        return (
            "held",
            "The source contains conflicting statements for this actor, work, and event date.",
        )
    if statement.kind == _NEGATIVE_RECEIPT and predicate == _RECEIPT:
        return (
            "rejected",
            "The anchored statement explicitly denies receiving financing.",
        )
    if statement.kind != predicate:
        return (
            "held",
            "The anchored statement leaves the candidate's financing modality unestablished.",
        )
    if statement.money != row["money_original"] or statement.amount != row["amount"]:
        return (
            "rejected",
            "The anchored statement has a different amount or original money text.",
        )
    return (
        "accepted",
        "The complete anchored statement supports the candidate and its financial qualifiers.",
    )
