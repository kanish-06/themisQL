"""Deterministic repair prompts for the bounded generation loop.

The orchestrator passes an already-sanitized error and the relevant DDL. This
module never adds timestamps, hostnames, row values or random examples, so the
prompt hash and response-cache key stay reproducible.
"""

from __future__ import annotations

from themis_llm.models import LLMRequest
from themis_llm.prompts import SYSTEM_PROMPT

REPAIR_SYSTEM_PROMPT = (
    f"{SYSTEM_PROMPT}\n"
    "\n"
    "Repair mode:\n"
    "- The previous SQL failed deterministic validation or execution.\n"
    "- Return a corrected query, not an explanation or an apology.\n"
    "- Use only the DDL supplied below. Do not repeat the same failing query.\n"
    "- Keep the user's question unchanged; do not narrow or broaden its meaning "
    "just to make the query succeed.\n"
    "- If the failure concerns an identifier, check every referenced column "
    "against the DDL before returning.\n"
    "- If no safe query can answer the question, return `sql: null` and state why "
    "in `assumptions`."
)


def build_repair_user_prompt(
    question: str,
    previous_sql: str,
    failure_class: str,
    sanitized_error: str,
    ddl: str,
    *,
    attempt_number: int,
    max_attempts: int = 3,
) -> str:
    """Build the deterministic repair prompt for one failed generation."""

    cleaned_question = question.strip()
    cleaned_sql = previous_sql.strip()
    cleaned_error = sanitized_error.strip()
    cleaned_ddl = ddl.strip()
    cleaned_class = failure_class.strip()

    if not cleaned_question:
        raise ValueError("question must not be empty")
    if not cleaned_sql:
        raise ValueError("previous_sql must not be empty")
    if not cleaned_class:
        raise ValueError("failure_class must not be empty")
    if not cleaned_error:
        raise ValueError("sanitized_error must not be empty")
    if not cleaned_ddl:
        raise ValueError("ddl must not be empty")
    if attempt_number < 1 or max_attempts < 1:
        raise ValueError("attempt numbers must be positive")
    if attempt_number > max_attempts:
        raise ValueError("attempt_number must not exceed max_attempts")

    return (
        "Question:\n"
        f"{cleaned_question}\n\n"
        "Previous SQL that failed:\n"
        f"{cleaned_sql}\n\n"
        f"Failure class: {cleaned_class}\n"
        f"Attempt: {attempt_number} of {max_attempts}\n"
        "Sanitized error:\n"
        f"{cleaned_error}\n\n"
        "Relevant DDL for the analytics schema:\n"
        f"{cleaned_ddl}\n\n"
        'Return one corrected JSON object with exactly the keys "sql", '
        '"tables_used" and "assumptions".'
    )


def build_repair_prompts(
    question: str,
    previous_sql: str,
    failure_class: str,
    sanitized_error: str,
    ddl: str,
    *,
    attempt_number: int,
    max_attempts: int = 3,
) -> LLMRequest:
    """Build the frozen repair request (temperature 0)."""

    return LLMRequest(
        system_prompt=REPAIR_SYSTEM_PROMPT,
        user_prompt=build_repair_user_prompt(
            question,
            previous_sql,
            failure_class,
            sanitized_error,
            ddl,
            attempt_number=attempt_number,
            max_attempts=max_attempts,
        ),
        temperature=0.0,
    )
