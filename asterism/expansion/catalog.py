"""The bundled financing branch and its relation-specific fixture limits."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Branch:
    key: str
    predicate: str
    prompt: str

    @property
    def manifest(self) -> Path:
        return Path(__file__).resolve().with_name("fixtures") / f"{self.key}.json"


SUBJECT = "Orbit Studio"
WORK = "Lantern Film"
BRANCHES = (
    Branch(
        "receipts",
        "financing_receipt",
        "Did Orbit Studio report a later financing receipt for Lantern Film?",
    ),
    Branch(
        "target",
        "financing_target",
        "Did Orbit Studio announce an updated financing target for Lantern Film?",
    ),
    Branch(
        "corroboration",
        "financing_receipt",
        "Does a second local bulletin add a new financing receipt for Lantern Film?",
    ),
)
