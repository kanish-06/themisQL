"""Deterministic C0 prompt templates for single-shot SQL generation.

C0 supplies full DDL, no glossary, no repair loop and no cost gate. The prompt is
advisory only: the untrusted model output is not validated until M2, so these
prompts must never be described as a security control.
"""

from themis_llm.models import LLMRequest

SYSTEM_PROMPT = (
    "You are themisQL's SQL generator. Translate one analytics question into "
    "exactly one PostgreSQL read-only query.\n"
    "\n"
    "Rules:\n"
    "- Query only the curated `analytics` schema objects listed in the DDL. Never "
    "reference `warehouse`, `pg_catalog`, `information_schema`, `pg_toast` or any "
    "other schema.\n"
    "- Use only tables, views and columns present in the DDL. Do not invent "
    "identifiers.\n"
    "- Return exactly one statement: a SELECT, a set operation of SELECTs, or a "
    "WITH query ending in SELECT. Never emit DML, DDL, COPY, SET, transaction "
    "control, locking clauses, or multiple statements.\n"
    "- Read the DDL comments. They document deliberate traps such as integer-cent "
    "money, legacy status codes, test accounts, soft deletes, deprecated columns "
    "and UTC-versus-local dates.\n"
    "- Apply filters that the question and DDL comments make necessary (for "
    "example `is_test` exclusions or revenue status codes) and record each "
    "interpretation in `assumptions`.\n"
    "- If the question is under-specified, make the most reasonable assumption, "
    "state it, and still return the best SQL. Use `sql: null` only when no "
    "read-only query can answer the question.\n"
    "- Respond with only a JSON object. Do not use Markdown fences or prose.\n"
    "\n"
    "The JSON object must contain exactly these keys:\n"
    "- `sql`: a single SQL string, or null when no query is appropriate.\n"
    "- `tables_used`: an array of fully qualified analytics view names referenced "
    "by the SQL.\n"
    "- `assumptions`: an array of short strings describing interpretations you made."
)


def build_user_prompt(question: str, ddl: str) -> str:
    """Combine the question and full DDL into one deterministic user prompt."""

    cleaned_question = question.strip()
    if not cleaned_question:
        raise ValueError("question must not be empty")
    cleaned_ddl = ddl.strip()
    if not cleaned_ddl:
        raise ValueError("ddl must not be empty")
    return (
        "Question:\n"
        f"{cleaned_question}\n\n"
        "Full DDL for the analytics schema:\n"
        f"{cleaned_ddl}\n\n"
        'Return one JSON object with exactly the keys "sql", "tables_used" and '
        '"assumptions".'
    )


def build_c0_prompts(question: str, ddl: str) -> LLMRequest:
    """Build the frozen C0 generation request (temperature 0)."""

    return LLMRequest(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=build_user_prompt(question, ddl),
        temperature=0.0,
    )
