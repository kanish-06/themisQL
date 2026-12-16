"""themisQL LLM client interface, OpenAI-compatible client and response cache."""

from themis_llm.cache import ResponseCache, build_cache_key, resolve_cache_dir
from themis_llm.client import (
    API_KEY_ENV,
    BASE_URL_ENV,
    MIN_INTERVAL_ENV,
    MODEL_ENV,
    LLMClient,
    OpenAICompatibleLLMClient,
)
from themis_llm.models import (
    SQL_OUTPUT_SCHEMA,
    LLMConfigurationError,
    LLMHTTPError,
    LLMInvalidOutputError,
    LLMRequest,
    LLMRequestError,
    LLMResponse,
    LLMResponseError,
)
from themis_llm.prompts import SYSTEM_PROMPT, build_c0_prompts, build_user_prompt
from themis_llm.repair_prompts import (
    REPAIR_SYSTEM_PROMPT,
    build_repair_prompts,
    build_repair_user_prompt,
)

__all__ = [
    "API_KEY_ENV",
    "BASE_URL_ENV",
    "MIN_INTERVAL_ENV",
    "MODEL_ENV",
    "REPAIR_SYSTEM_PROMPT",
    "SQL_OUTPUT_SCHEMA",
    "SYSTEM_PROMPT",
    "LLMClient",
    "LLMConfigurationError",
    "LLMHTTPError",
    "LLMInvalidOutputError",
    "LLMRequest",
    "LLMRequestError",
    "LLMResponse",
    "LLMResponseError",
    "OpenAICompatibleLLMClient",
    "ResponseCache",
    "build_c0_prompts",
    "build_cache_key",
    "build_repair_prompts",
    "build_repair_user_prompt",
    "build_user_prompt",
    "resolve_cache_dir",
]
