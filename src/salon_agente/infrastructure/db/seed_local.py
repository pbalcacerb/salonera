"""Seed idempotente de datos de demostración local para SalónAgente RD."""

from decimal import Decimal
from typing import Any

from salon_agente.domain.models import Service, Staff, StaffRole, Tenant
from salon_agente.infrastructure.db.connection import session_scope
from salon_agente.infrastructure.db.migrate import apply_pending_migrations
from salon_agente.infrastructure.db.repositories import (
    ServiceRepository,
    StaffRepository,
    TenantRepository,
)

DEMO_TENANT_NAME = "Salón Demo RD"
DEMO_PHONE_NUMBER_ID = "test_18292972020"
DEMO_OWNER_PHONE = "+18292972020"
DEMO_OWNER_NAME = "Dueño Demo"
DEMO_SERVICES: tuple[dict[str, Any], ...] = (
    {
        "name": "Lavado & Blower",
        "description": "Lavado con shampoo, acondicionador y secado con blower.",
        "price_min": Decimal("500.00"),
        "price_max": Decimal("800.00"),
        "is_chemical": False,
    },
    {
        "name": "Tinte",
        "description": "Aplicación de tinte profesional completo.",
        "price_min": Decimal("1500.00"),
        "price_max": Decimal("3500.00"),
        "is_chemical": True,
    },
)


def seed_local() -> dict[str, Any]:
    """Crea tenant, owner y servicios demo de forma idempotente."""
    summary: dict[str, Any] = {"tenant": "", "owner": "", "services": {}}
    with session_scope() as session:
        tenant_repo = TenantRepository(session)
        staff_repo = StaffRepository(session)
        service_repo = ServiceRepository(session)

        tenant = tenant_repo.get_by_phone_number_id(DEMO_PHONE_NUMBER_ID)
        if tenant is None:
            tenant = tenant_repo.create(
                Tenant(
                    name=DEMO_TENANT_NAME,
                    phone_number_id=DEMO_PHONE_NUMBER_ID,
                    owner_phone_e164=DEMO_OWNER_PHONE,
                )
            )
            summary["tenant"] = "creado"
        else:
            summary["tenant"] = "existente"

        owner = staff_repo.get_by_phone(tenant.id, DEMO_OWNER_PHONE)
        if owner is None:
            staff_repo.create(
                Staff(
                    tenant_id=tenant.id,
                    full_name=DEMO_OWNER_NAME,
                    phone_e164=DEMO_OWNER_PHONE,
                    role=StaffRole.OWNER,
                )
            )
            summary["owner"] = "creado"
        else:
            summary["owner"] = "existente"

        existing_services = {service.name for service in service_repo.list_active(tenant.id)}
        for definition in DEMO_SERVICES:
            name = definition["name"]
            if name in existing_services:
                summary["services"][name] = "existente"
                continue
            service_repo.create(
                Service(
                    tenant_id=tenant.id,
                    name=name,
                    description=definition["description"],
                    price_min=definition["price_min"],
                    price_max=definition["price_max"],
                    is_chemical=definition["is_chemical"],
                )
            )
            summary["services"][name] = "creado"

    return summary


def main() -> None:
    """Punto de entrada CLI: python -m salon_agente.infrastructure.db.seed_local."""
    apply_pending_migrations()
    summary = seed_local()
    print(f"Tenant '{DEMO_TENANT_NAME}' ({DEMO_PHONE_NUMBER_ID}): {summary['tenant']}")
    print(f"Owner '{DEMO_OWNER_NAME}' ({DEMO_OWNER_PHONE}): {summary['owner']}")
    for name, status in summary["services"].items():
        print(f"Servicio '{name}': {status}")
    print("Seed local completado.")


if __name__ == "__main__":
    main()
