"""YAML loader and validation for benchmark case files."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from themis_eval.models import EvalCase


def load_cases(path: Path) -> list[EvalCase]:
    """Load and validate cases from a YAML file.

    The file may be a top-level list of case mappings or a mapping with a
    ``cases`` list. Case ids must be unique within the file.
    """

    data: Any = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if data is None:
        raw_cases: Any = []
    elif isinstance(data, list):
        raw_cases = data
    elif isinstance(data, dict) and "cases" in data:
        raw_cases = data["cases"]
    else:
        raise ValueError(f"{path}: expected a list or a mapping with a 'cases' list")

    if not isinstance(raw_cases, list):
        raise ValueError(f"{path}: 'cases' must be a list")

    cases: list[EvalCase] = []
    seen_ids: set[str] = set()
    for index, raw_case in enumerate(raw_cases):
        if not isinstance(raw_case, dict):
            raise ValueError(f"{path}: case #{index + 1} must be a mapping")
        try:
            case = EvalCase.model_validate(raw_case)
        except ValidationError as exc:
            raise ValueError(f"{path}: invalid case #{index + 1}: {exc}") from exc
        if case.id in seen_ids:
            raise ValueError(f"{path}: duplicate case id {case.id!r}")
        seen_ids.add(case.id)
        cases.append(case)
    return cases
