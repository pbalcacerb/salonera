"""Pruebas de integración de enrutamiento, idempotencia, cuotas y endpoints."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from salon_agente.api.main import app
from salon_agente.application.message_router import (
    MessageRouter,
    QuotaExceededError,
    QuotaGuard,
)
from salon_agente.domain.messaging import (
    InboundMessage,
    Lane,
    MessageCategory,
    OutboundMessage,
)
from salon_agente.domain.models import Staff, StaffRole, Tenant
from salon_agente.infrastructure.config import get_settings
from salon_agente.infrastructure.db.connection import get_engine
from salon_agente.infrastructure.db.migrate import apply_pending_migrations
from salon_agente.infrastructure.db.repositories import (
    StaffRepository,
    TenantRepository,
    WaMessageLogRepository,
)
from salon_agente.infrastructure.messaging.mock_adapter import MockWhatsAppAdapter


@pytest.fixture(scope="session")
def engine() -> Engine:
    eng = get_engine()
    apply_pending_migrations(eng)
    return eng


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    current = factory()
    try:
        yield current
    finally:
        current.rollback()
        current.close()


@pytest.fixture
def make_tenant(session: Session, engine: Engine) -> Iterator[Callable[..., Tenant]]:
    created: list[UUID] = []

    def _create(
        name: str = "Salón Router",
        *,
        utility_quota: int = 250,
        marketing_quota: int = 15,
        phone_number_id: str | None = None,
    ) -> Tenant:
        tenant = TenantRepository(session).create(
            Tenant(
                name=name,
                phone_number_id=phone_number_id or f"pnid-{uuid4()}",
                monthly_wa_utility_quota=utility_quota,
                monthly_wa_marketing_quota=marketing_quota,
            )
        )
        session.commit()
        created.append(tenant.id)
        return tenant

    yield _create

    with engine.begin() as conn:
        for tenant_id in created:
            conn.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant_id})


def _inbound(
    tenant: Tenant, phone: str, meta_id: str | None = None, text_body: str = "Hola"
) -> InboundMessage:
    return InboundMessage(
        tenant_id=tenant.id,
        meta_message_id=meta_id or f"wamid.in.{uuid4()}",
        from_phone=phone,
        message_type="text",
        text=text_body,
    )


def test_routes_unknown_number_to_client_lane(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant()
    router = MessageRouter(session)

    result = router.route_inbound(_inbound(tenant, "+18095550000", "wamid.client.1"))
    session.commit()

    assert result["status"] == "routed"
    assert result["lane"] == Lane.CARRIL_A_CLIENT
    assert result["lane"] == "CARRIL_A_CLIENT"
    log = WaMessageLogRepository(session)
    assert log.exists_by_meta_id(tenant.id, "wamid.client.1")
    temp = session.execute(
        text(
            "SELECT direction, category, estimated_cost_usd FROM wa_message_log "
            "WHERE tenant_id = :tid AND meta_message_id = :mid"
        ),
        {"tid": tenant.id, "mid": "wamid.client.1"},
    ).one()
    assert temp.direction == "INBOUND"
    assert temp.category == "SERVICE"
    assert temp.estimated_cost_usd == 0


def test_routes_seeded_owner_number_to_staff_lane(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant()
    StaffRepository(session).create(
        Staff(
            tenant_id=tenant.id,
            full_name="Dueño Demo",
            phone_e164="+18292972020",
            role=StaffRole.OWNER,
        )
    )
    session.commit()

    result = MessageRouter(session).route_inbound(
        _inbound(tenant, "+18292972020", "wamid.staff.1")
    )
    session.commit()

    assert result["status"] == "routed"
    assert result["lane"] == Lane.CARRIL_B_STAFF


def test_stylist_number_also_routes_to_staff_lane(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant()
    StaffRepository(session).create(
        Staff(
            tenant_id=tenant.id,
            full_name="Estilista",
            phone_e164="+18095557777",
            role=StaffRole.STYLIST,
        )
    )
    session.commit()

    result = MessageRouter(session).route_inbound(
        _inbound(tenant, "+18095557777", "wamid.stylist.1")
    )
    session.commit()
    assert result["lane"] == Lane.CARRIL_B_STAFF


def test_duplicate_message_is_idempotent_and_not_duplicated(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant()
    router = MessageRouter(session)
    message = _inbound(tenant, "+18095551111", "wamid.duplicate.1")

    first = router.route_inbound(message)
    session.commit()
    second = router.route_inbound(message)
    session.commit()

    assert first["status"] == "routed"
    assert second == {"status": "duplicate", "lane": None}
    rows = session.execute(
        text(
            "SELECT COUNT(*) FROM wa_message_log WHERE tenant_id = :tid "
            "AND meta_message_id = :mid"
        ),
        {"tid": tenant.id, "mid": "wamid.duplicate.1"},
    ).scalar_one()
    assert rows == 1


def test_quota_guard_strictly_blocks_marketing(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant(marketing_quota=1)
    gateway = MockWhatsAppAdapter()
    router = MessageRouter(session, gateway=gateway)
    outbound = OutboundMessage(
        tenant_id=tenant.id,
        to_phone="+18095552222",
        text="Promoción",
        category=MessageCategory.MARKETING,
    )

    first_id = router.send_message(tenant, outbound)
    session.commit()
    assert first_id.startswith("wamid.mock.")
    assert len(gateway.sent_messages) == 1
    now = datetime.now(UTC)
    log_repo = WaMessageLogRepository(session)
    assert log_repo.count_monthly_outbound(tenant.id, "MARKETING", now.year, now.month) == 1

    with pytest.raises(QuotaExceededError):
        router.send_message(tenant, outbound)
    session.commit()

    assert len(gateway.sent_messages) == 1
    assert log_repo.count_monthly_outbound(tenant.id, "MARKETING", now.year, now.month) == 1


def test_quota_guard_strictly_blocks_utility(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant(utility_quota=1)
    gateway = MockWhatsAppAdapter()
    router = MessageRouter(session, gateway=gateway)
    outbound = OutboundMessage(
        tenant_id=tenant.id,
        to_phone="+18095553333",
        text="Recordatorio de cita",
        category=MessageCategory.UTILITY,
    )

    router.send_message(tenant, outbound)
    session.commit()

    with pytest.raises(QuotaExceededError):
        router.send_message(tenant, outbound)
    assert len(gateway.sent_messages) == 1


def test_quota_guard_zero_quota_blocks_first_outbound(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant(marketing_quota=0)
    guard = QuotaGuard(WaMessageLogRepository(session))
    with pytest.raises(QuotaExceededError):
        guard.check(tenant, MessageCategory.MARKETING)


def test_simulate_message_endpoint_routes_and_records(
    make_tenant: Callable[..., Tenant],
) -> None:
    phone_number_id = f"pnid-sim-{uuid4()}"
    tenant = make_tenant(phone_number_id=phone_number_id)
    client = TestClient(app)

    response = client.post(
        "/dev/simulate-message",
        json={
            "phone_number_id": phone_number_id,
            "from_phone": "+18095559999",
            "text": "Hola desde simulador",
            "message_type": "text",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "routed"
    assert body["lane"] == "CARRIL_A_CLIENT"
    assert body["text"] == "Hola desde simulador"
    assert body["meta_message_id"]
    assert tenant.id is not None


def test_simulate_message_returns_404_outside_local(
    make_tenant: Callable[..., Tenant],
) -> None:
    tenant = make_tenant()
    client = TestClient(app)
    settings = get_settings()
    original_env = settings.app_env
    settings.app_env = "production"
    try:
        response = client.post(
            "/dev/simulate-message",
            json={
                "phone_number_id": tenant.phone_number_id,
                "from_phone": "+18095559999",
                "text": "Hola",
            },
        )
    finally:
        settings.app_env = original_env
    assert response.status_code == 404


def test_webhook_get_verification(make_tenant: Callable[..., Tenant]) -> None:
    make_tenant()
    client = TestClient(app)
    settings = get_settings()
    original_token = settings.meta_verify_token
    settings.meta_verify_token = "token-secreto-test"
    try:
        ok = client.get(
            "/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "token-secreto-test",
                "hub.challenge": "CHALLENGE-123",
            },
        )
        bad = client.get(
            "/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "incorrecto",
                "hub.challenge": "CHALLENGE-123",
            },
        )
    finally:
        settings.meta_verify_token = original_token

    assert ok.status_code == 200
    assert ok.text == "CHALLENGE-123"
    assert bad.status_code == 403


def test_webhook_post_parses_and_routes_and_always_returns_200(
    make_tenant: Callable[..., Tenant], session: Session
) -> None:
    phone_number_id = f"pnid-hook-{uuid4()}"
    tenant = make_tenant(phone_number_id=phone_number_id)
    meta_id = f"wamid.hook.{uuid4()}"
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"phone_number_id": phone_number_id},
                            "messages": [
                                {
                                    "from": "18095554444",
                                    "id": meta_id,
                                    "timestamp": "1700000000",
                                    "type": "text",
                                    "text": {"body": "Hola webhook"},
                                }
                            ],
                        }
                    }
                ]
            }
        ],
    }
    client = TestClient(app)

    first = client.post("/webhooks/whatsapp", json=payload)
    second = client.post("/webhooks/whatsapp", json=payload)
    status_update = client.post(
        "/webhooks/whatsapp",
        json={"entry": [{"changes": [{"value": {"statuses": [{"id": "s1"}]}}]}]},
    )

    assert first.status_code == 200
    assert first.json() == {"status": "ok", "processed": 1}
    assert second.status_code == 200
    assert second.json() == {"status": "ok", "processed": 1}
    assert status_update.status_code == 200
    log_repo = WaMessageLogRepository(session)
    assert log_repo.exists_by_meta_id(tenant.id, meta_id)
    rows = session.execute(
        text(
            "SELECT COUNT(*) FROM wa_message_log WHERE tenant_id = :tid "
            "AND meta_message_id = :mid"
        ),
        {"tid": tenant.id, "mid": meta_id},
    ).scalar_one()
    assert rows == 1
