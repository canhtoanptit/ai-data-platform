"""Time comes from a port so tests can fix it (plan rule 13)."""

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """The current instant, timezone-aware, in UTC."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


def format_timestamp(value: datetime) -> str:
    """RFC 3339, UTC, `Z` suffix, millisecond precision (02 §1)."""
    if value.tzinfo is None or value.utcoffset() is None:
        # A naive value has no instant; guessing a zone would make hashes depend on the host.
        raise ValueError("timestamp must be timezone-aware")
    utc = value.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"
