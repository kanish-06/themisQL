from dataclasses import FrozenInstanceError

import pytest
from themis_core.config import (
    C0_CONFIG,
    C0_REPAIR_CONFIG,
    C1_CONFIG,
    C2_CONFIG,
    C3_CONFIG,
    PipelineConfig,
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
    config = PipelineConfig(schema_mode=SchemaMode.PRUNED)
    assert config.schema_mode is SchemaMode.PRUNED
    assert config.glossary is False
    assert config.repair is False
    assert config.cost_gate is False


def test_glossary_now_supported_in_c2() -> None:
    """M5 enables glossary support (C2 preset)."""
    config = PipelineConfig.c2()
    assert config.schema_mode is SchemaMode.PRUNED
    assert config.glossary is True
    assert config.repair is False
    assert config.cost_gate is False
    assert config == C2_CONFIG


def test_cost_gate_is_supported_in_m6() -> None:
    """M6 enables the EXPLAIN cost gate for C3."""
    config = PipelineConfig(
        schema_mode=SchemaMode.PRUNED, glossary=True, repair=True, cost_gate=True
    )
    assert config.cost_gate is True


def test_c3_preset_values() -> None:
    config = PipelineConfig.c3()
    assert config.schema_mode is SchemaMode.PRUNED
    assert config.glossary is True
    assert config.repair is True
    assert config.cost_gate is True
    assert config == C3_CONFIG


def test_c0_c1_c2_keep_cost_gate_disabled() -> None:
    assert C0_CONFIG.cost_gate is False
    assert C0_REPAIR_CONFIG.cost_gate is False
    assert C1_CONFIG.cost_gate is False
    assert C2_CONFIG.cost_gate is False
