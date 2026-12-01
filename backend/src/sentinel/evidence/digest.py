"""The evidence digest: one line per evidence item, what the analyst model reads first.

``E-12 [error_group] orders: KeyError: 'currency' at app/orders.py:42 x143 in the window``

Lines are ordered by kind (changes and where-it-started first, raw series last),
then by ID, and the digest stops at a character budget (about 6k tokens).
"""

from collections.abc import Iterable
from dataclasses import dataclass

from sentinel.db.models import EvidenceKind

MAX_CHARS = 24_000

_ORDER = {
    EvidenceKind.DEPLOYMENT: 0,
    EvidenceKind.CHANGE_EVENT: 1,
    EvidenceKind.AFFECTED_ENTITIES: 2,
    EvidenceKind.TELEMETRY_GAP: 3,
    EvidenceKind.ERROR_GROUP: 4,
    EvidenceKind.METRIC_COMPARISON: 5,
    EvidenceKind.TRACE: 6,
    EvidenceKind.PROBE_HISTORY: 7,
    EvidenceKind.LOG_EXCERPT: 8,
    EvidenceKind.METRIC_SERIES: 9,
}


@dataclass(frozen=True)
class DigestItem:
    seq: int
    kind: str
    summary: str
    suspicious: bool = False


def _rank(kind: str) -> int:
    try:
        return _ORDER.get(EvidenceKind(kind), 50)
    except ValueError:
        return 50


def line(item: DigestItem) -> str:
    flag = " [suspicious content]" if item.suspicious else ""
    text = " ".join(item.summary.split())  # one line, whatever the summary held
    return f"E-{item.seq} [{item.kind}]{flag} {text}"


def build_digest(items: Iterable[DigestItem], *, max_chars: int = MAX_CHARS) -> tuple[str, int]:
    """(digest text, number of items left out for the budget)."""
    ordered = sorted(items, key=lambda i: (_rank(i.kind), i.seq))
    lines: list[str] = []
    used = 0
    for item in ordered:
        text = line(item)
        if used + len(text) + 1 > max_chars:
            return "\n".join(lines), len(ordered) - len(lines)
        lines.append(text)
        used += len(text) + 1
    return "\n".join(lines), 0
