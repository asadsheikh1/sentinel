"""Before/after comparison of a metric around a moment (a deployment, or the incident start).

The test is Mann-Whitney U (rank-based: no assumption that the values are normally
distributed, robust to a few outliers), with the normal approximation, tie
correction and continuity correction. A shift is reported when it is both
statistically clear (``p < alpha``) and large enough to matter (``min_change``).
"""

import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class Stats:
    n: int
    median: float
    mean: float
    p95: float
    max: float


@dataclass(frozen=True)
class Comparison:
    pivot: datetime
    before: Stats
    after: Stats
    change: float | None  # (after median - before median) / |before median|; None if before is 0
    p_value: float
    shifted: bool  # large and statistically clear
    direction: str  # "up", "down" or "none"
    large: bool = False  # large, whether or not statistically clear

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["pivot"] = self.pivot.isoformat()
        return out


def quantile(sorted_values: list[float], q: float) -> float:
    """Linear interpolation between closest ranks (numpy's default)."""
    if not sorted_values:
        raise ValueError("no values")
    pos = (len(sorted_values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def stats(values: list[float]) -> Stats:
    s = sorted(values)
    return Stats(
        n=len(s),
        median=quantile(s, 0.5),
        mean=sum(s) / len(s),
        p95=quantile(s, 0.95),
        max=s[-1],
    )


def _ranks(values: list[float]) -> tuple[list[float], float]:
    """Average ranks (1-based) and the tie term sum(t^3 - t)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    ties = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        t = j - i + 1
        ties += t**3 - t
        i = j + 1
    return ranks, ties


def mann_whitney_p(a: list[float], b: list[float]) -> float:
    """Two-sided p-value that ``a`` and ``b`` come from the same distribution."""
    n1, n2 = len(a), len(b)
    if n1 == 0 or n2 == 0:
        return 1.0
    ranks, ties = _ranks([*a, *b])
    r1 = sum(ranks[:n1])
    u = r1 - n1 * (n1 + 1) / 2
    n = n1 + n2
    mean_u = n1 * n2 / 2
    var_u = n1 * n2 / 12 * ((n + 1) - ties / (n * (n - 1))) if n > 1 else 0.0
    if var_u <= 0:
        return 1.0  # every value identical: no evidence of a difference
    z = (abs(u - mean_u) - 0.5) / math.sqrt(var_u)
    return min(1.0, math.erfc(max(z, 0.0) / math.sqrt(2)))


def compare(
    points: list[tuple[datetime, float]],
    pivot: datetime,
    *,
    before: timedelta = timedelta(minutes=30),
    settle: timedelta = timedelta(0),
    min_points: int = 3,
    alpha: float = 0.01,
    min_change: float = 0.2,
) -> Comparison | None:
    """Compare values in ``[pivot - before, pivot)`` with those at or after ``pivot + settle``.

    None when either side has fewer than ``min_points`` finite values.
    """
    left = [v for t, v in points if pivot - before <= t < pivot and math.isfinite(v)]
    right = [v for t, v in points if t >= pivot + settle and math.isfinite(v)]
    if len(left) < min_points or len(right) < min_points:
        return None
    sb, sa = stats(left), stats(right)
    change = (sa.median - sb.median) / abs(sb.median) if sb.median != 0 else None
    p = mann_whitney_p(left, right)
    big = (abs(change) >= min_change) if change is not None else (sa.median != 0)
    shifted = p < alpha and big
    direction = "none" if not shifted else ("up" if sa.median > sb.median else "down")
    return Comparison(pivot, sb, sa, change, p, shifted, direction, large=big)
