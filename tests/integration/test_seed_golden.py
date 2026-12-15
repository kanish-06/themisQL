"""Run the named golden aggregate queries as ask_readonly/admin and compare."""

from __future__ import annotations

import json
from typing import Any, cast

import psycopg
import pytest
from integration_support import GOLDEN_FILE, SeededTargetDb
from themis_seed.golden import GOLDEN_QUERIES, query_needs_admin
from themis_seed.presets import SMALL

pytestmark = pytest.mark.integration


def _load_golden() -> tuple[str, int, dict[str, int]]:
    payload = cast("dict[str, Any]", json.loads(GOLDEN_FILE.read_text(encoding="utf-8")))
    preset = payload["preset"]
    seed = payload["seed"]
    aggregates = payload["aggregates"]
    assert isinstance(preset, str)
    assert isinstance(seed, int) and not isinstance(seed, bool)
    assert isinstance(aggregates, dict)
    expected: dict[str, int] = {}
    for key, value in cast("dict[str, Any]", aggregates).items():
        assert isinstance(key, str)
        assert isinstance(value, int) and not isinstance(value, bool), key
        expected[key] = value
    return preset, seed, expected


def test_golden_file_matches_the_committed_manifest() -> None:
    preset, seed, expected = _load_golden()
    assert preset == SMALL.name
    assert seed == SMALL.seed
    assert set(expected) == set(GOLDEN_QUERIES)


def test_golden_aggregates_match_seeded_database(
    seeded_target_db: SeededTargetDb,
) -> None:
    _preset, _seed, expected = _load_golden()
    actual: dict[str, int] = {}

    with (
        psycopg.connect(seeded_target_db.admin_dsn, autocommit=True) as admin,
        psycopg.connect(seeded_target_db.readonly_dsn, autocommit=True) as readonly,
    ):
        for key, query in GOLDEN_QUERIES.items():
            connection = admin if query_needs_admin(query) else readonly
            row = connection.execute(query).fetchone()
            assert row is not None and len(row) == 1, key
            value = row[0]
            assert isinstance(value, int) and not isinstance(value, bool), key
            actual[key] = value

    mismatches = {
        key: {"expected": expected[key], "actual": actual[key]}
        for key in expected
        if expected[key] != actual[key]
    }
    assert mismatches == {}
