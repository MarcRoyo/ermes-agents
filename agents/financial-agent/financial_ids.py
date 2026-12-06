from datetime import datetime
from secrets import randbits
from uuid import UUID


def uuid7(created_at: datetime) -> str:
    # Python 3.13 lacks uuid.uuid7. Set the RFC 9562 timestamp, version, and variant.
    milliseconds = int(created_at.timestamp() * 1000)
    value = (milliseconds << 80) | (7 << 76) | (randbits(12) << 64)
    value |= (2 << 62) | randbits(62)
    return str(UUID(int=value))
