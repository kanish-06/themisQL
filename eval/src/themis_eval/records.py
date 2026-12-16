"""Typed per-case JSON result records and JSONL persistence."""

from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from themis_eval.models import Difficulty, ExpectedBehavior, Split


class Verdict(StrEnum):
    STRICT_MATCH = "strict_match"
    LENIENT_MATCH = "lenient_match"
    MISMATCH = "mismatch"
    ERROR = "error"


class CaseResult(BaseModel):
    """Outcome record for one benchmark case."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1)
    split: Split
    tags: list[str] = Field(default_factory=list)
    difficulty: Difficulty
    expected_behavior: ExpectedBehavior = ExpectedBehavior.ANSWER
    verdict: Verdict
    strict_correct: bool = False
    lenient_correct: bool = False
    predicted_sql: str | None = None
    tables_used: list[str] = Field(default_factory=list)
    error: str | None = None
    latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


def write_results_jsonl(path: Path, results: Iterable[CaseResult]) -> None:
    """Write one JSON object per case result."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [result.model_dump_json() for result in results]
    target.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def load_results_jsonl(path: Path) -> list[CaseResult]:
    """Read per-case JSON records from a JSONL file."""

    results: list[CaseResult] = []
    for line_number, line in enumerate(
        Path(path).read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            results.append(CaseResult.model_validate_json(line))
        except ValueError as exc:
            raise ValueError(f"{path}:{line_number}: invalid result record: {exc}") from exc
    return results
