"""Deterministic time and ids for tests (plan rule 13)."""

from datetime import UTC, datetime, timedelta

_ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


class FixedClock:
    """A clock that moves only when the test says so."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 6, 9, 15, 30, 123000, tzinfo=UTC)
        if self._now.tzinfo is None:
            raise ValueError("FixedClock needs a timezone-aware start")

    def now(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> None:
        self._now += timedelta(**delta)


class SequentialIds:
    """`req_00000000000000000000000001`, `req_…02`, …: valid ids that a test can predict."""

    def __init__(self) -> None:
        self._count = 0

    def __call__(self, prefix: str) -> str:
        self._count += 1
        number = self._count
        digits = []
        for _ in range(26):
            number, rest = divmod(number, 32)
            digits.append(_ULID_ALPHABET[rest])
        return f"{prefix}_{''.join(reversed(digits))}"
