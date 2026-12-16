"""YAML loader for the semantic catalog (M5).

Loads and validates glossary.yaml, tables.yaml, and examples.yaml using
Pydantic models. Provides a single entry point for the resolver and linter.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from themis_core.semantic.models import (
    ExamplesBank,
    Glossary,
    TablesCatalog,
)


class SemanticLoadError(RuntimeError):
    """Raised when a semantic catalog file fails to load or validate."""


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Load a YAML file safely."""

    if not path.exists():
        raise SemanticLoadError(f"Semantic file not found: {path}")
    try:
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise SemanticLoadError(f"Invalid YAML in {path}: {exc}") from exc
    if data is None:
        raise SemanticLoadError(f"Empty YAML file: {path}")
    if not isinstance(data, dict):
        raise SemanticLoadError(f"YAML root must be a mapping: {path}")
    return data


def load_glossary(path: Path | str = "semantic/glossary.yaml") -> Glossary:
    """Load and validate the glossary catalog."""

    data = load_yaml_file(Path(path))
    try:
        return Glossary.model_validate(data)
    except Exception as exc:
        raise SemanticLoadError(f"Glossary validation failed: {exc}") from exc


def load_tables(path: Path | str = "semantic/tables.yaml") -> TablesCatalog:
    """Load and validate the tables catalog."""

    data = load_yaml_file(Path(path))
    try:
        return TablesCatalog.model_validate(data)
    except Exception as exc:
        raise SemanticLoadError(f"Tables catalog validation failed: {exc}") from exc


def load_examples(path: Path | str = "semantic/examples.yaml") -> ExamplesBank:
    """Load and validate the examples bank."""

    data = load_yaml_file(Path(path))
    try:
        return ExamplesBank.model_validate(data)
    except Exception as exc:
        raise SemanticLoadError(f"Examples bank validation failed: {exc}") from exc


def load_all(
    glossary_path: Path | str = "semantic/glossary.yaml",
    tables_path: Path | str = "semantic/tables.yaml",
    examples_path: Path | str = "semantic/examples.yaml",
) -> tuple[Glossary, TablesCatalog, ExamplesBank]:
    """Load all three semantic catalogs."""

    return (
        load_glossary(glossary_path),
        load_tables(tables_path),
        load_examples(examples_path),
    )
