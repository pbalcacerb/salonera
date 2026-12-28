"""Endpoints administrativos protegidos por API key."""

import hmac
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query

from salon_agente.infrastructure.config import get_settings
from salon_agente.infrastructure.db.connection import session_scope
from salon_agente.infrastructure.db.repositories import (
    TenantRepository,
    WaMessageLogRepository,
)

router = APIRouter(prefix="/admin")


def _require_admin_key(provided: str | None) -> None:
    expected = get_settings().admin_api_key
    if not expected or provided is None or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="API key administrativa inválida")


@router.get("/tenants/{tenant_id}/usage")
def get_tenant_usage(
    tenant_id: UUID,
    year: Annotated[int, Query(ge=2000, le=2100)],
    month: Annotated[int, Query(ge=1, le=12)],
    x_admin_api_key: Annotated[str | None, Header(alias="X-Admin-Api-Key")] = None,
) -> dict[str, Any]:
    """Devuelve consumo mensual, cuotas y costo estimado en USD de un tenant."""
    _require_admin_key(x_admin_api_key)
    with session_scope() as session:
        tenant = TenantRepository(session).get_by_id(tenant_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="Tenant no encontrado")
        logs = WaMessageLogRepository(session)
        counts = logs.counts_monthly_outbound(tenant.id, year, month)
        cost = logs.total_monthly_cost_usd(tenant.id, year, month)
        return {
            "tenant_id": str(tenant.id),
            "year": year,
            "month": month,
            "counts": counts,
            "quotas": {
                "utility": tenant.monthly_wa_utility_quota,
                "marketing": tenant.monthly_wa_marketing_quota,
            },
            "estimated_cost_usd": str(cost),
        }
