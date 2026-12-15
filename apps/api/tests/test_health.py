"""Unit tests for the M0 liveness endpoint."""

from fastapi.testclient import TestClient
from themis_api.main import create_app


def test_healthz_does_not_require_database_configuration() -> None:
    client = TestClient(create_app())

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
