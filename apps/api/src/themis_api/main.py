"""themisQL API entrypoint.

M1 Part B adds the C0 ``/ask`` endpoint. The executor and pipeline are **UNSAFE
BEYOND LOCALHOST** until the M2 guardrail engine lands.
"""

from typing import Annotated

from fastapi import Depends, FastAPI, Request, status
from fastapi.responses import JSONResponse
from themis_llm import LLMClient, LLMConfigurationError

from .ask import (
    AskError,
    AskRequest,
    AskResponse,
    C0Runner,
    get_c0_runner,
    get_llm_client,
    run_ask,
)
from .config import Settings, get_settings
from .db import check_database


def create_app() -> FastAPI:
    """Build the FastAPI application without performing I/O at import time."""
    application = FastAPI(title="themisQL API", version="0.1.0")

    @application.exception_handler(LLMConfigurationError)
    def llm_configuration_error(request: Request, exc: LLMConfigurationError) -> JSONResponse:
        # The client dependency constructs the provider before the route body, so
        # configuration failures must be mapped here to keep JSON responses stable.
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "error",
                "question": None,
                "error": "LLM is not configured; set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL.",
                "error_code": "llm_not_configured",
            },
        )

    @application.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz")
    def readyz() -> JSONResponse:
        settings = get_settings()
        checks = [
            check_database(
                "target_db", settings.target_database_url, settings.db_connect_timeout_seconds
            ),
            check_database(
                "app_db", settings.app_database_url, settings.db_connect_timeout_seconds
            ),
        ]
        ready = all(check.ok for check in checks)
        payload: dict[str, object] = {
            "status": "ok" if ready else "unavailable",
            "databases": {check.name: check.ok for check in checks},
        }
        return JSONResponse(
            status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload,
        )

    @application.post("/ask", response_model=AskResponse)
    def ask(
        payload: AskRequest,
        settings: Annotated[Settings, Depends(get_settings)],
        runner: Annotated[C0Runner, Depends(get_c0_runner)],
        llm_client: Annotated[LLMClient, Depends(get_llm_client)],
    ) -> AskResponse | JSONResponse:
        try:
            return run_ask(
                payload.question,
                target_database_url=settings.target_database_url.get_secret_value(),
                max_rows=settings.ask_max_rows,
                llm_client=llm_client,
                runner=runner,
            )
        except AskError as exc:
            error_payload = AskResponse(
                status="error",
                question=payload.question,
                error=exc.message,
                error_code=exc.code,
            )
            return JSONResponse(
                status_code=exc.http_status,
                content=error_payload.model_dump(mode="json"),
            )

    return application


app = create_app()
