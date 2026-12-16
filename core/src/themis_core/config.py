"""Pipeline configuration flags for benchmark ablations.

M3 adds the full-DDL plus bounded-repair preset while keeping C0 single-shot.
M4 enables PRUNED schema mode (C1 preset).
M5 adds C2 preset: pruned schema + glossary enabled, single shot.
M6 enables the cost gate and adds C3: pruned schema + glossary + bounded repair
+ cost gate (project deviation from the plan's C3/C4 split, where the plan put
the cost gate in C4).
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
    pruned schema (C1) is supported in M4; glossary (C2) is supported in M5;
    the EXPLAIN cost gate is supported in M6 (``C3_CONFIG``).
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

    @classmethod
    def c2(cls) -> "PipelineConfig":
        """Return the M5 C2 preset: pruned schema + glossary enabled, single shot."""
        return cls(
            schema_mode=SchemaMode.PRUNED,
            glossary=True,
            repair=False,
            cost_gate=False,
        )

    @classmethod
    def c3(cls) -> "PipelineConfig":
        """Return the M6 C3 preset: pruned + glossary + repair + cost gate."""
        return cls(
            schema_mode=SchemaMode.PRUNED,
            glossary=True,
            repair=True,
            cost_gate=True,
        )


C0_CONFIG = PipelineConfig.c0()
C0_REPAIR_CONFIG = PipelineConfig.c0_repair()
C1_CONFIG = PipelineConfig.c1()
C2_CONFIG = PipelineConfig.c2()
C3_CONFIG = PipelineConfig.c3()
