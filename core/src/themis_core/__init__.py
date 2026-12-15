"""themisQL core modules: executor, schema introspection and the C0 pipeline.

The executor and pipeline are **UNSAFE BEYOND LOCALHOST** until M2 adds the AST
guardrail engine. Guardrails, cost inspection, retrieval and presentation remain
future milestones.
"""

from themis_core.config import (
    C0_CONFIG,
    PipelineConfig,
    PipelineConfigNotImplementedError,
    SchemaMode,
)
from themis_core.executor import (
    DEFAULT_MAX_ROWS,
    ExecutionError,
    ExecutionResult,
    execute_readonly,
)
from themis_core.pipeline import PipelineResult, PipelineStatus, run_c0
from themis_core.role_settings import (
    DEFAULT_ROLE_SETTINGS_FILE,
    STATEMENT_TIMEOUT_ENV,
    STATEMENT_TIMEOUT_KEY,
    StatementTimeout,
    load_statement_timeout,
    parse_pg_duration,
)
from themis_core.schema import (
    SchemaColumn,
    SchemaIntrospectionError,
    SchemaSnapshot,
    SchemaView,
    introspect_analytics,
    render_full_ddl,
    schema_fingerprint,
)

__all__ = [
    "C0_CONFIG",
    "DEFAULT_MAX_ROWS",
    "DEFAULT_ROLE_SETTINGS_FILE",
    "STATEMENT_TIMEOUT_ENV",
    "STATEMENT_TIMEOUT_KEY",
    "ExecutionError",
    "ExecutionResult",
    "PipelineConfig",
    "PipelineConfigNotImplementedError",
    "PipelineResult",
    "PipelineStatus",
    "SchemaColumn",
    "SchemaIntrospectionError",
    "SchemaMode",
    "SchemaSnapshot",
    "SchemaView",
    "StatementTimeout",
    "execute_readonly",
    "introspect_analytics",
    "load_statement_timeout",
    "parse_pg_duration",
    "render_full_ddl",
    "run_c0",
    "schema_fingerprint",
]
