import pytest

from aep.common.stats import wilson

pytestmark = pytest.mark.unit


def _pct(k: int, n: int) -> tuple[float, float]:
    lo, hi = wilson(k, n)
    return lo * 100, hi * 100


@pytest.mark.parametrize(
    ("k", "n", "lo", "hi"),
    [(18, 20, 70, 97), (27, 30, 74, 97), (45, 50, 79, 96), (90, 100, 83, 94), (180, 200, 85, 93)],
)
def test_wilson_matches_the_table_of_06_6_3(k: int, n: int, lo: float, hi: float) -> None:
    got_lo, got_hi = _pct(k, n)
    assert abs(got_lo - lo) <= 1 and abs(got_hi - hi) <= 1


def test_wilson_of_zero_and_all() -> None:
    for k in (0, 10):
        lo, hi = wilson(k, 10)
        assert 0.0 <= lo <= hi <= 1.0
    assert wilson(0, 10)[0] == 0.0 and wilson(10, 10)[1] == 1.0


def test_wilson_of_no_cases_is_the_whole_range() -> None:
    assert wilson(0, 0) == (0.0, 1.0)


def test_wilson_is_pure() -> None:
    assert wilson(18, 20) == wilson(18, 20)
