"""JSON values shared by the CLI and the loopback board."""

from datetime import date
from decimal import Decimal
from uuid import UUID


def json_scalar(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"Unsupported result value: {type(value).__name__}")
