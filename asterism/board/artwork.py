"""Presentation artwork for the bundled synthetic investigation."""

from datetime import date
from functools import cache

from ..evidence.capture import DEMO_MANIFEST, capture
from ..store import DomainError


LANTERN_FILM_ARTWORK = "/fixtures/lantern-film.webp"


@cache
def _demo_source_identity() -> tuple[str, date] | None:
    try:
        source = capture(DEMO_MANIFEST)
    except (DomainError, OSError):
        return None
    return source.digest, source.published_on


def fixture_artwork(entity: dict, evidence: dict) -> dict | None:
    """Attach local artwork only to the eligible demo work and verified source."""
    if (entity["kind"], entity["name"]) != ("work", "Lantern Film"):
        return None
    if (evidence["sha256"], evidence["source_published_on"]) != _demo_source_identity():
        return None
    return {
        "url": LANTERN_FILM_ARTWORK,
        "label": "Synthetic fixture artwork for Lantern Film",
    }
