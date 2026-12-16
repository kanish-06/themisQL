from dataclasses import FrozenInstanceError

import pytest
from themis_core.config import (
    C0_CONFIG,
    C0_REPAIR_CONFIG,
    C1_CONFIG,
    PipelineConfig,
    PipelineConfigNotImplementedError,
    SchemaMode,
)


def test_c0_preset_values() -> None:
    config = PipelineConfig.c0()
    assert config.schema_mode is SchemaMode.FULL_DDL
    assert config.glossary is False
    assert config.repair is False
    assert config.cost_gate is False
    assert config == C0_CONFIG
    assert PipelineConfig() == config


def test_config_is_frozen() -> None:
    config = PipelineConfig.c0()
    with pytest.raises(FrozenInstanceError):
        config.glossary = True  # type: ignore[misc]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"glossary": True},
        {"cost_gate": True},
        {"glossary": True, "repair": True, "cost_gate": True},
        {"schema_mode": SchemaMode.PRUNED, "glossary": True},
        {"schema_mode": SchemaMode.PRUNED, "cost_gate": True},
    ],
)
def test_non_c0_settings_raise_not_implemented(kwargs: dict[str, object]) -> None:
    with pytest.raises(PipelineConfigNotImplementedError):
        PipelineConfig(**kwargs)  # type: ignore[arg-type]


def test_m3_repair_preset_is_supported() -> None:
    config = PipelineConfig.c0_repair()

    assert config.schema_mode is SchemaMode.FULL_DDL
    assert config.repair is True
    assert config.glossary is False
    assert config.cost_gate is False
    assert config == C0_REPAIR_CONFIG


def test_unknown_schema_mode_raises_value_error() -> None:
    with pytest.raises(ValueError, match="unknown schema_mode"):
        PipelineConfig(schema_mode="invented")  # type: ignore[arg-type]


def test_string_full_ddl_is_normalized_to_enum() -> None:
    config = PipelineConfig(schema_mode="full_ddl")  # type: ignore[arg-type]
    assert config.schema_mode is SchemaMode.FULL_DDL


def test_c1_preset_values() -> None:
    config = PipelineConfig.c1()
    assert config.schema_mode is SchemaMode.PRUNED
    assert config.glossary is False
    assert config.repair is False
    assert config.cost_gate is False
    assert config == C1_CONFIG


def test_pruned_schema_mode_is_now_supported() -> None:
    """M4 enables PRUNED schema mode (C1)."""
    config = PipelineConfig(schema_mode=SchemaMode.PRUNED)  # type: ignore[arg-type]
    assert config.schema_mode is SchemaMode.PRUNED
    assert config.glossary is False
    assert config.repair is False
    assert config.cost_gate is False


def test_glossary_still_raises_not_implemented() -> None:
    """Glossary (M5) still raises."""
    with pytest.raises(PipelineConfigNotImplementedError, match="glossary"):
        PipelineConfig(schema_mode=SchemaMode.PRUNED, glossary=True)


def test_cost_gate_still_raises_not_implemented() -> None:
    """Cost gate (M6) still raises."""
    with pytest.raises(PipelineConfigNotImplementedError, match="cost_gate"):
        PipelineConfig(schema_mode=SchemaMode.PRUNED, cost_gate=True)
