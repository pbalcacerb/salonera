"""Pruebas unitarias del endpoint de salud."""

from fastapi.testclient import TestClient

from salon_agente.api.main import app
from salon_agente.infrastructure.config import get_settings


def test_health_returns_ok_status() -> None:
    client = TestClient(app)

    response = client.get("/health")

    assert response.status_code == 200


def test_health_returns_configured_environment_and_provider() -> None:
    settings = get_settings()
    client = TestClient(app)

    response = client.get("/health")

    assert response.json() == {
        "status": "ok",
        "env": settings.app_env,
        "messaging_provider": settings.messaging_provider,
    }
