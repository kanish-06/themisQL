"""Typed models for guardrail policy, reports, and rejections."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class GuardrailRejectionCode(StrEnum):
    """Stable machine-readable reasons a candidate SQL string was rejected."""

    PARSE_ERROR = "parse_error"
    CROSS_CHECK_MISMATCH = "cross_check_mismatch"
    MULTIPLE_STATEMENTS = "multiple_statements"
    FORBIDDEN_STATEMENT = "forbidden_statement"
    FORBIDDEN_NODE = "forbidden_node"
    FORBIDDEN_FUNCTION = "forbidden_function"
    FORBIDDEN_RELATION = "forbidden_relation"
    PII_COLUMN = "pii_column"
    UNKNOWN_IDENTIFIER = "unknown_identifier"
    INVALID_LIMIT = "invalid_limit"
    SERIALIZATION_ERROR = "serialization_error"


class CheckStatus(StrEnum):
    """Outcome of one guardrail check."""

    PASS = "pass"  # noqa: S105
    WARNING = "warning"
    ADVISORY = "advisory"
    FAIL = "fail"


@dataclass(frozen=True, slots=True)
class GuardrailCheck:
    """One named check that ran (or failed) during validation."""

    name: str
    status: CheckStatus
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "status": self.status.value, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class GuardrailRewrite:
    """One deterministic rewrite applied to the AST before execution."""

    kind: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class GuardrailReport:
    """Structured provenance emitted by the guardrail engine."""

    checks: tuple[GuardrailCheck, ...] = ()
    rewrites: tuple[GuardrailRewrite, ...] = ()
    cost_flags: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    original_limit: int | None = None
    effective_limit: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def checks_run(self) -> tuple[str, ...]:
        return tuple(check.name for check in self.checks)

    def with_check(self, check: GuardrailCheck) -> GuardrailReport:
        return GuardrailReport(
            checks=(*self.checks, check),
            rewrites=self.rewrites,
            cost_flags=self.cost_flags,
            warnings=self.warnings,
            original_limit=self.original_limit,
            effective_limit=self.effective_limit,
            metadata=dict(self.metadata),
        )

    def with_rewrite(self, rewrite: GuardrailRewrite) -> GuardrailReport:
        return GuardrailReport(
            checks=self.checks,
            rewrites=(*self.rewrites, rewrite),
            cost_flags=self.cost_flags,
            warnings=self.warnings,
            original_limit=self.original_limit,
            effective_limit=self.effective_limit,
            metadata=dict(self.metadata),
        )

    def with_cost_flag(self, flag: str) -> GuardrailReport:
        return GuardrailReport(
            checks=self.checks,
            rewrites=self.rewrites,
            cost_flags=(*self.cost_flags, flag),
            warnings=self.warnings,
            original_limit=self.original_limit,
            effective_limit=self.effective_limit,
            metadata=dict(self.metadata),
        )

    def with_warning(self, warning: str) -> GuardrailReport:
        return GuardrailReport(
            checks=self.checks,
            rewrites=self.rewrites,
            cost_flags=self.cost_flags,
            warnings=(*self.warnings, warning),
            original_limit=self.original_limit,
            effective_limit=self.effective_limit,
            metadata=dict(self.metadata),
        )

    def with_limits(self, *, original_limit: int | None, effective_limit: int) -> GuardrailReport:
        return GuardrailReport(
            checks=self.checks,
            rewrites=self.rewrites,
            cost_flags=self.cost_flags,
            warnings=self.warnings,
            original_limit=original_limit,
            effective_limit=effective_limit,
            metadata=dict(self.metadata),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "checks": [check.to_dict() for check in self.checks],
            "rewrites": [rewrite.to_dict() for rewrite in self.rewrites],
            "cost_flags": list(self.cost_flags),
            "warnings": list(self.warnings),
            "original_limit": self.original_limit,
            "effective_limit": self.effective_limit,
        }


class GuardrailRejection(Exception):
    """A hard guardrail rejection carrying a stable code and report."""

    def __init__(
        self,
        code: GuardrailRejectionCode,
        message: str,
        *,
        report: GuardrailReport | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.report = report
