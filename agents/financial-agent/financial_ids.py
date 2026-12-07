import re
from datetime import datetime
from secrets import randbits
from unicodedata import normalize
from uuid import UUID


def uuid7(created_at: datetime) -> str:
    # Python 3.13 lacks uuid.uuid7. Set the RFC 9562 timestamp, version, and variant.
    milliseconds = int(created_at.timestamp() * 1000)
    value = (milliseconds << 80) | (7 << 76) | (randbits(12) << 64)
    value |= (2 << 62) | randbits(62)
    return str(UUID(int=value))


def asset_alias(description: str) -> str:
    """Build an alias from a human-readable description."""
    ascii_text = normalize("NFKD", description.casefold()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]+", "-", ascii_text).strip("-")[:30].rstrip("-") or "actiu"
