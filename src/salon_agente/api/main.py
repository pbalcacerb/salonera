"""Punto de entrada de la API HTTP de SalónAgente RD."""

from fastapi import FastAPI

from salon_agente.api.webhooks import router as webhooks_router
from salon_agente.infrastructure.config import get_settings

settings = get_settings()

app = FastAPI(title="SalónAgente RD")
app.include_router(webhooks_router)


@app.get("/health")
def health() -> dict[str, str]:
    """Comprueba que el servicio está operativo y expone su configuración básica."""
    return {
        "status": "ok",
        "env": settings.app_env,
        "messaging_provider": settings.messaging_provider,
    }
