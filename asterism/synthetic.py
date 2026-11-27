"""Synthetic announcement and claim definitions for F01 and F02."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class FixtureClaim:
    predicate: str
    statement: str
    event_state: str
    amount_kind: str
    money_original: str


PASSAGE = (
    "Studio A plans to seek up to ₹100 crore for Project B. "
    "No financing agreement has been signed."
)
SOURCE_LOCATOR = "fixture://asterism/f01-f02/announcement"
EVENT_ON = date(2026, 1, 15)
NORMALIZED_INR = Decimal("1000000000.000000")
FIXTURE_REVIEW = "prerecorded_fixture_v1"
TARGET = FixtureClaim(
    "financing_target",
    "Studio A announced it plans to seek up to ₹100 crore for Project B.",
    "proposed",
    "upper_bound",
    "up to ₹100 crore",
)
RECEIPT = FixtureClaim(
    "financing_receipt",
    "Studio A received ₹100 crore for Project B.",
    "completed",
    "exact",
    "₹100 crore",
)
FIXTURE_CLAIMS = {claim.predicate: claim for claim in (TARGET, RECEIPT)}
