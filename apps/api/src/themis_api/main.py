"""themisQL API entrypoint.

M0 deliberately exposes only liveness and readiness. Query, orchestration and
guardrail endpoints arrive in later milestones.
"""

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse

from .config import get_settings
from .db import check_database


def create_app() -> FastAPI:
    """Build the FastAPI application without performing I/O at import time."""
    application = FastAPI(title="themisQL API", version="0.1.0")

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

    return application


app = create_app()
