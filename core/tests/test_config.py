from dataclasses import FrozenInstanceError

import pytest
from themis_core.config import (
    C0_CONFIG,
    C0_REPAIR_CONFIG,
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
        {"schema_mode": SchemaMode.PRUNED},
        {"schema_mode": "pruned"},
        {"glossary": True},
        {"cost_gate": True},
        {"glossary": True, "repair": True, "cost_gate": True},
    ],
)
def test_non_c0_settings_raise_not_implemented(kwargs: dict[str, object]) -> None:
    with pytest.raises(PipelineConfigNotImplementedError, match="C0"):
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
