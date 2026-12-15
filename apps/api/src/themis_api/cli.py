"""Bare CLI for ``POST /ask`` or running the C0 pipeline locally.

The local mode is **UNSAFE BEYOND LOCALHOST** until M2: it executes generated SQL
without the AST guardrail. Remote mode only talks to the local API.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

import httpx
from themis_core.executor import DEFAULT_MAX_ROWS
from themis_llm import OpenAICompatibleLLMClient

from .ask import AskError, AskResponse, run_ask

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_REMOTE_TIMEOUT_SECONDS = 120.0


def run_local(question: str, *, max_rows: int | None = None) -> AskResponse:
    """Run the C0 pipeline in-process against ``TARGET_DATABASE_URL``."""

    dsn = os.environ.get("TARGET_DATABASE_URL")
    if not dsn:
        raise AskError(
            "TARGET_DATABASE_URL is required for --local.",
            http_status=503,
            code="target_db_not_configured",
        )
    resolved_max_rows = max_rows if max_rows is not None else _max_rows_from_env()
    return run_ask(
        question,
        target_database_url=dsn,
        max_rows=resolved_max_rows,
        llm_client=OpenAICompatibleLLMClient(),
    )


def run_remote(url: str, question: str) -> dict[str, Any]:
    """POST one question to a running API and return its JSON payload."""

    endpoint = f"{url.rstrip('/')}/ask"
    try:
        response = httpx.post(
            endpoint,
            json={"question": question},
            timeout=DEFAULT_REMOTE_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise AskError(
            f"could not reach {endpoint}: {exc}",
            http_status=503,
            code="api_unreachable",
        ) from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise AskError(
            f"{endpoint} returned non-JSON content (HTTP {response.status_code}).",
            http_status=502,
            code="api_invalid_response",
        ) from exc
    if not isinstance(payload, dict):
        raise AskError(
            f"{endpoint} returned an unexpected JSON payload.",
            http_status=502,
            code="api_invalid_response",
        )
    if response.status_code >= 400 and "error" not in payload:
        raise AskError(
            f"{endpoint} returned HTTP {response.status_code}.",
            http_status=502,
            code="api_error",
        )
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run local or remote mode and print JSON."""

    parser = argparse.ArgumentParser(
        prog="themis-ask",
        description="Ask the themisQL C0 pipeline a question (local or via /ask).",
    )
    parser.add_argument("question", nargs="?", help="natural-language analytics question")
    parser.add_argument(
        "--local",
        action="store_true",
        help="run the C0 pipeline locally instead of POSTing to the API",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("THEMIS_API_URL", DEFAULT_API_URL),
        help="base URL of a running API (default: %(default)s)",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=None,
        help="row cap for --local (default: ASK_MAX_ROWS or 200)",
    )
    args = parser.parse_args(argv)

    question = args.question
    if question is None or not question.strip():
        parser.error("a question is required")

    try:
        if args.local:
            response = run_local(question, max_rows=args.max_rows)
            payload: Any = response.model_dump(mode="json")
        else:
            payload = run_remote(str(args.url), question)
    except AskError as exc:
        error_payload = {
            "status": "error",
            "question": question,
            "error": exc.message,
            "error_code": exc.code,
        }
        print(json.dumps(error_payload, indent=2, sort_keys=True))
        return 1

    print(json.dumps(payload, indent=2, sort_keys=True))
    status = payload.get("status") if isinstance(payload, dict) else None
    return 0 if status in {"answered", "needs_clarification"} else 1


def _max_rows_from_env() -> int:
    raw = os.environ.get("ASK_MAX_ROWS")
    if raw is None or not raw.strip():
        return DEFAULT_MAX_ROWS
    try:
        value = int(raw)
    except ValueError as exc:
        raise AskError(
            "ASK_MAX_ROWS must be an integer.",
            http_status=500,
            code="invalid_max_rows",
        ) from exc
    if value < 1:
        raise AskError(
            "ASK_MAX_ROWS must be at least 1.",
            http_status=500,
            code="invalid_max_rows",
        )
    return value


if __name__ == "__main__":
    sys.exit(main())
