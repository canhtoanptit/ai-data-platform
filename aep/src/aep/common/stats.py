"""Small statistics shared by the registry's report and, later, evaluation (06 §6.3)."""

import math


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """The 95 % Wilson score interval for `k` successes in `n` cases; no cases is the whole range."""
    if n <= 0:
        return (0.0, 1.0)
    centre = (k + z * z / 2) / (n + z * z)
    half = z * math.sqrt(k * (n - k) / n + z * z / 4) / (n + z * z)
    return (max(0.0, centre - half), min(1.0, centre + half))
