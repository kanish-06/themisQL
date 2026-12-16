"""Typed presentation and grounding models for the themisQL presenter stage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class GroundingIssue:
    """One numeric or entity claim that could not be grounded in the result set."""

    kind: str
    claim: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Return a JSON-serializable representation for API and audit payloads."""

        return {"kind": self.kind, "claim": self.claim, "message": self.message}


@dataclass(frozen=True, slots=True)
class GroundingReport:
    """Programmatic verification outcome for one candidate summary."""

    checked: bool = True
    passed: bool = True
    summary_retained: bool = True
    numbers_checked: int = 0
    entities_checked: int = 0
    issues: tuple[GroundingIssue, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation for API and audit payloads."""

        return {
            "checked": self.checked,
            "passed": self.passed,
            "summary_retained": self.summary_retained,
            "numbers_checked": self.numbers_checked,
            "entities_checked": self.entities_checked,
            "issues": [issue.to_dict() for issue in self.issues],
            "reason": self.reason,
        }
