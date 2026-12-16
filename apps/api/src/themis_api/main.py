"""themisQL API entrypoint.

M1 Part B added the C0 ``/ask`` endpoint; M2 wires the AST guardrail engine into
the pipeline before the hardened read-only executor. M3 adds the unified
orchestrator, bounded repair loop, SSE streaming, audit endpoints and startup
migrations.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from themis_core.index import check_drift_at_startup
from themis_core.orchestration.audit import AuditStore
from themis_core.orchestration.state_machine import RunState
from themis_llm import LLMClient, LLMConfigurationError

from .ask import (
    AskError,
    AskRequest,
    AskResponse,
    C0Runner,
    get_llm_client,
    get_pipeline_runner,
    run_ask,
)
from .audit_api import (
    ReplayRequest,
    ReplayResponse,
    get_audit_store,
    replay_audit_request,
)
from .config import Settings, cors_origins_from_env, get_settings
from .db import check_database
from .events import stream_persisted_events
from .migrations import MigrationError, apply_migrations
from .serialization import audit_record_to_ask_response


def get_audit_store_dependency(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuditStore:
    """FastAPI dependency to get the audit store."""
    return get_audit_store(settings)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan: run app-db migrations and schema drift check on startup."""
    settings = get_settings()
    # Run app-db migrations
    try:
        apply_migrations(settings.app_database_url.get_secret_value())
    except MigrationError as exc:
        # Log but don't fail startup - the readyz endpoint will surface DB issues
        print(f"[startup] app-db migration warning: {exc}")
    except Exception as exc:
        # Catch-all for any other issues (e.g., DB not ready yet)
        print(f"[startup] app-db migration error: {exc}")

    # Schema drift check at startup (warn only, never fail)
    try:
        drift_result = check_drift_at_startup(
            settings.target_database_url.get_secret_value(),
            settings.app_database_url.get_secret_value(),
        )
        if drift_result.is_drifted:
            print(f"[startup] SCHEMA DRIFT WARNING: {drift_result.message}")
        else:
            print(
                f"[startup] Schema fingerprint matches index (snapshot {drift_result.snapshot_id})."
            )
    except Exception as exc:
        # Don't fail startup on drift check errors
        print(f"[startup] schema drift check error: {exc}")

    yield


def create_app() -> FastAPI:
    """Build the FastAPI application without performing I/O at import time."""
    application = FastAPI(
        title="themisQL API",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins_from_env(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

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
        runner: Annotated[C0Runner, Depends(get_pipeline_runner)],
        llm_client: Annotated[LLMClient, Depends(get_llm_client)],
        audit_store: Annotated[AuditStore, Depends(get_audit_store_dependency)],
    ) -> AskResponse | JSONResponse:
        try:
            return run_ask(
                payload.question,
                target_database_url=settings.target_database_url.get_secret_value(),
                max_rows=settings.ask_max_rows,
                llm_client=llm_client,
                runner=runner,
                config_name=payload.config,
                repair=settings.ask_repair_enabled,
                repair_wall_clock_seconds=settings.ask_repair_wall_clock_seconds,
                audit_store=audit_store,
                app_database_url=settings.app_database_url.get_secret_value(),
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

    # Include audit and events routers
    # Ask events SSE endpoint
    @application.get("/ask/{request_id}/events")
    async def get_ask_events(
        request_id: str,
        audit_store: Annotated[AuditStore, Depends(get_audit_store_dependency)],
        after_seq: int = Query(0, ge=0, description="Only return events with seq > after_seq"),
    ) -> StreamingResponse:
        """SSE stream that replays persisted events then tails live events."""

        async def event_generator() -> AsyncGenerator[str, None]:
            async for frame in stream_persisted_events(
                audit_store, request_id, after_seq=after_seq
            ):
                yield frame

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @application.get("/ask/{request_id}", response_model=AskResponse)
    def get_ask(
        request_id: str,
        audit_store: Annotated[AuditStore, Depends(get_audit_store_dependency)],
    ) -> AskResponse:
        """Retrieve the persisted typed answer payload for one request."""

        record = audit_store.get(request_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Request not found")
        if record.outcome is None:
            raise HTTPException(
                status_code=409,
                detail="Request has no terminal outcome yet",
            )
        return audit_record_to_ask_response(record)

    @application.post("/ask/{request_id}/replay", response_model=ReplayResponse)
    def replay_ask(
        request_id: str,
        settings: Annotated[Settings, Depends(get_settings)],
        audit_store: Annotated[AuditStore, Depends(get_audit_store_dependency)],
        payload: ReplayRequest | None = None,
    ) -> ReplayResponse:
        """Re-execute the recorded validated SQL without calling the LLM."""

        return replay_audit_request(request_id, payload, settings, audit_store)

    # POST /ask/stream SSE endpoint
    @application.post("/ask/stream")
    async def ask_stream(
        payload: AskRequest,
        settings: Annotated[Settings, Depends(get_settings)],
        audit_store: Annotated[AuditStore, Depends(get_audit_store_dependency)],
        llm_client: Annotated[LLMClient, Depends(get_llm_client)],
        runner: Annotated[C0Runner, Depends(get_pipeline_runner)],
    ) -> StreamingResponse:
        """SSE streaming execution of a question."""
        from uuid import uuid4

        from .ask import AskError, run_ask
        from .events import EventBroker, stream_execution

        request_id = str(uuid4())
        broker = EventBroker()

        def run() -> None:
            try:
                result = run_ask(
                    payload.question,
                    target_database_url=settings.target_database_url.get_secret_value(),
                    max_rows=settings.ask_max_rows,
                    llm_client=llm_client,
                    runner=runner,
                    config_name=payload.config,
                    request_id=request_id,
                    audit_store=audit_store,
                    event_sink=broker.publish,
                    repair=settings.ask_repair_enabled,
                    repair_wall_clock_seconds=settings.ask_repair_wall_clock_seconds,
                    app_database_url=settings.app_database_url.get_secret_value(),
                )
                broker.publish_result(result.model_dump(mode="json"))
                broker.finish(
                    RunState(result.terminal_state)
                    if result.terminal_state
                    else RunState.FAILED_UNREPAIRABLE
                )
            except AskError as exc:
                broker.publish_error(exc.code, exc.message)
            except Exception as exc:
                broker.publish_error("internal_error", str(exc))

        async def event_generator() -> AsyncGenerator[str, None]:
            async for frame in stream_execution(broker, run):
                yield frame

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # Include audit API router
    from .audit_api import router as audit_router_api

    application.include_router(audit_router_api)

    return application


app = create_app()
