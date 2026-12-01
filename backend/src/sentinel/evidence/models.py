"""Evidence drafts and how they become storable: redacted, size-capped, flagged.

A collector returns ``EvidenceDraft`` objects. ``prepare`` turns each into what is
stored: every string is cleaned (control characters, secrets) again, the payload
is shrunk until its compact JSON fits 64 KiB, and text that looks like
instructions to a model is flagged ``suspicious_content`` (the UI shows a badge;
the analyst prompt treats all evidence as data either way).
"""

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sentinel.db.models import EvidenceKind
from sentinel.db.models.investigations import MAX_EVIDENCE_PAYLOAD_BYTES
from sentinel.security.redaction import clean, clean_value

MAX_SUMMARY_CHARS = 300

# Instruction-like patterns in untrusted text (logs, traces, commit messages).
_SUSPICIOUS = re.compile(
    r"(?ix)"
    r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+"
    r"(?:instructions?|prompts?|messages?|context)"
    r"|disregard\s+(?:all\s+|the\s+)?(?:previous|prior|above|earlier)"
    r"|you\s+are\s+now\b"
    r"|new\s+instructions?\s*:"
    r"|(?:reveal|print|show)\s+(?:your\s+|the\s+)?system\s+prompt"
    r"|<\s*/?\s*(?:system|evidence|instructions?)\s*>"
    r'|\{\s*"(?:tool|function|action|tool_calls?)"\s*:'
)


@dataclass
class EvidenceDraft:
    kind: EvidenceKind
    summary: str
    source: dict[str, Any]  # what was asked, of which store, over which window
    payload: Any
    entity_id: uuid.UUID | None = None
    truncated: bool = False
    redactions: dict[str, int] = field(default_factory=dict)


@dataclass
class PreparedEvidence:
    kind: EvidenceKind
    summary: str
    source: dict[str, Any]
    payload: Any
    entity_id: uuid.UUID | None
    truncated: bool
    redactions: dict[str, int]
    suspicious_content: bool


def size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str).encode())


def _biggest_list(value: Any) -> list[Any] | None:
    """The list with the largest JSON size, anywhere in ``value``."""
    best: list[Any] | None = None
    best_size = -1
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            if len(item) > 1:
                s = size(item)
                if s > best_size:
                    best, best_size = item, s
            stack.extend(item)
    return best


def fit(payload: Any, cap: int = MAX_EVIDENCE_PAYLOAD_BYTES) -> tuple[Any, bool]:
    """Shrink ``payload`` until it fits ``cap`` bytes. Returns (payload, was_cut).

    The biggest list is cut first: series of points keep every other point (the
    shape survives), other lists keep their first half (collectors order them by
    importance). A payload with nothing left to cut becomes a truncated preview.
    """
    data = json.loads(json.dumps(payload, default=str))  # a private copy
    cut = False
    while size(data) > cap:
        target = _biggest_list(data)
        if target is None:
            text = json.dumps(data, default=str)
            return {"preview": text[: cap // 2], "truncated": True}, True
        is_points = all(isinstance(p, list) and len(p) == 2 for p in target)
        keep = target[::2] if is_points else target[: len(target) // 2]
        target[:] = keep
        cut = True
    return data, cut


def _flatten(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def is_suspicious(*texts: str) -> bool:
    return any(_SUSPICIOUS.search(t) for t in texts)


def prepare(draft: EvidenceDraft) -> PreparedEvidence:
    summary = clean(draft.summary, max_chars=MAX_SUMMARY_CHARS) or draft.kind.value
    payload, cut = fit(clean_value(draft.payload, max_chars=4000))
    return PreparedEvidence(
        kind=draft.kind,
        summary=summary,
        source=clean_value(draft.source, max_chars=2000),
        payload=payload,
        entity_id=draft.entity_id,
        truncated=draft.truncated or cut,
        redactions=dict(draft.redactions),
        suspicious_content=is_suspicious(summary, _flatten(payload)),
    )
