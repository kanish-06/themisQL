"""Pipeline configuration flags for benchmark ablations.

Only the C0 baseline preset is implemented in M1 Part A: full DDL, no glossary,
no repair loop and no cost gate. Any non-C0 setting fails loudly instead of
silently doing nothing.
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

    The defaults are the C0 baseline. Non-C0 values raise
    :class:`PipelineConfigNotImplementedError` until their milestones land.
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
        if mode is not SchemaMode.FULL_DDL:
            unsupported.append(f"schema_mode={mode.value}")
        if self.glossary:
            unsupported.append("glossary=True")
        if self.repair:
            unsupported.append("repair=True")
        if self.cost_gate:
            unsupported.append("cost_gate=True")
        if unsupported:
            joined = ", ".join(unsupported)
            raise PipelineConfigNotImplementedError(
                f"Only the C0 pipeline preset is implemented; unsupported setting(s): {joined}"
            )

    @classmethod
    def c0(cls) -> "PipelineConfig":
        """Return the only supported baseline preset."""
        return cls(
            schema_mode=SchemaMode.FULL_DDL,
            glossary=False,
            repair=False,
            cost_gate=False,
        )


C0_CONFIG = PipelineConfig.c0()
