"""Pipeline configuration flags for benchmark ablations.

M3 adds the full-DDL plus bounded-repair preset while keeping C0 single-shot.
M4 enables PRUNED schema mode (C1 preset). Glossary and cost gate still raise.
"""

from dataclasses import dataclass
from enum import StrEnum


class SchemaMode(StrEnum):
    """How much schema context is supplied to the generator."""

    FULL_DDL = "full_ddl"
    PRUNED = "pruned"


class PipelineConfigNotImplementedError(NotImplementedError):
    """Raised when a pipeline flag is not implemented yet."""


@dataclass(frozen=True)
class PipelineConfig:
    """Configuration for one benchmark run.

    The defaults are the C0 baseline. ``repair=True`` is supported in M3;
    pruned schema (C1) is supported in M4; glossary and cost gate raise.
    """

    schema_mode: SchemaMode = SchemaMode.FULL_DDL
    glossary: bool = False
    repair: bool = False
    cost_gate: bool = False

    def __post_init__(self) -> None:
        try:
            mode = SchemaMode(self.schema_mode)
        except ValueError as exc:
            raise ValueError(f"unknown schema_mode: {self.schema_mode!r}") from exc
        object.__setattr__(self, "schema_mode", mode)

        unsupported: list[str] = []
        if self.glossary:
            unsupported.append("glossary=True")
        if self.cost_gate:
            unsupported.append("cost_gate=True")
        if unsupported:
            joined = ", ".join(unsupported)
            raise PipelineConfigNotImplementedError(f"Unsupported setting(s): {joined}")

    @classmethod
    def c0(cls) -> "PipelineConfig":
        """Return the C0 baseline preset."""
        return cls(
            schema_mode=SchemaMode.FULL_DDL,
            glossary=False,
            repair=False,
            cost_gate=False,
        )

    @classmethod
    def c0_repair(cls) -> "PipelineConfig":
        """Return the M3 full-DDL plus bounded-repair preset."""
        return cls(
            schema_mode=SchemaMode.FULL_DDL,
            glossary=False,
            repair=True,
            cost_gate=False,
        )

    @classmethod
    def c1(cls) -> "PipelineConfig":
        """Return the M4 C1 preset: pruned schema, single shot."""
        return cls(
            schema_mode=SchemaMode.PRUNED,
            glossary=False,
            repair=False,
            cost_gate=False,
        )


C0_CONFIG = PipelineConfig.c0()
C0_REPAIR_CONFIG = PipelineConfig.c0_repair()
C1_CONFIG = PipelineConfig.c1()
