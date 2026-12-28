"""Pruebas de integración del Carril B contra PostgreSQL 17 real con MockLLMClient."""

import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from salon_agente.application.message_router import MessageRouter
from salon_agente.application.staff_agent import StaffAgent
from salon_agente.domain.agent import LLMResponse
from salon_agente.domain.ledger import DailyCloseSummary
from salon_agente.domain.messaging import InboundMessage, MessageCategory
from salon_agente.domain.models import (
    PaymentMethod,
    Service,
    Staff,
    StaffRole,
    Tenant,
    TransactionStatus,
)
from salon_agente.infrastructure.db.connection import get_engine
from salon_agente.infrastructure.db.migrate import apply_pending_migrations
from salon_agente.infrastructure.db.repositories import (
    ServiceRepository,
    StaffRepository,
    TenantRepository,
    TransactionRepository,
)
from salon_agente.infrastructure.llm.mock_llm import MockLLMClient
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
def salon(session: Session, engine: Engine) -> Iterator[dict[str, object]]:
    tenant = TenantRepository(session).create(
        Tenant(name="Salón Caja", phone_number_id=f"pnid-caja-{uuid4()}")
    )
    session.commit()
    owner = StaffRepository(session).create(
        Staff(
            tenant_id=tenant.id,
            full_name="Dueña Ana",
            phone_e164="+18295550000",
            role=StaffRole.OWNER,
        )
    )
    yolanda = StaffRepository(session).create(
        Staff(
            tenant_id=tenant.id,
            full_name="Yolanda Pérez",
            phone_e164="+18095550001",
            role=StaffRole.STYLIST,
        )
    )
    carla = StaffRepository(session).create(
        Staff(
            tenant_id=tenant.id,
            full_name="Carla Gómez",
            phone_e164="+18095550002",
            role=StaffRole.STYLIST,
        )
    )
    tinte = ServiceRepository(session).create(
        Service(
            tenant_id=tenant.id,
            name="Tinte",
            price_min=Decimal("1500.00"),
            price_max=Decimal("3500.00"),
            is_chemical=True,
            commission_rate_salon_product=Decimal("0.5000"),
            commission_rate_stylist_product=Decimal("0.6000"),
        )
    )
    session.commit()
    try:
        yield {
            "tenant": tenant,
            "owner": owner,
            "yolanda": yolanda,
            "carla": carla,
            "tinte": tinte,
        }
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant.id})


def _llm_json(payload: dict[str, object]) -> LLMResponse:
    return LLMResponse(content=json.dumps(payload, ensure_ascii=False))


def _mixed_payload() -> dict[str, object]:
    return {
        "client_name": "María Rodríguez",
        "service_codes": ["Tinte"],
        "payments": [
            {"method": "TRANSFER_BHD", "amount": "1500.00"},
            {"method": "CASH", "amount": "500.00"},
        ],
        "product_source": "SALON",
    }


def _commissions(session: Session, tenant_id: object) -> list[object]:
    return list(
        session.execute(
            text("SELECT * FROM commissions WHERE tenant_id = :tid"),
            {"tid": tenant_id},
        ).mappings().all()
    )


def test_mixed_payment_stays_pending_until_emoji_confirmation_and_persists_commission(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    yolanda: Staff = salon["yolanda"]  # type: ignore[assignment]
    llm = MockLLMClient([_llm_json(_mixed_payload())])
    agent = StaffAgent(session, llm)
    repo = TransactionRepository(session)

    pending_reply = agent.handle_message(
        tenant.id, yolanda, "Cobré tinte a María: 1500 transferencia BHD y 500 efectivo"
    )
    session.commit()

    assert "RD$2,000.00" in pending_reply.reply_text
    assert "sí" in pending_reply.reply_text
    pending = repo.get_latest_pending_for_staff(tenant.id, yolanda.id)
    assert pending is not None
    assert pending.status is TransactionStatus.PENDING_CONFIRM
    assert pending.total_amount == Decimal("2000.00")
    loaded = repo.get_with_splits(tenant.id, pending.id)
    assert loaded is not None
    _, splits = loaded
    assert sum(split.amount for split in splits) == Decimal("2000.00")
    assert {split.method for split in splits} == {
        PaymentMethod.TRANSFER_BHD,
        PaymentMethod.CASH,
    }
    assert _commissions(session, tenant.id) == []

    confirm_reply = agent.handle_message(tenant.id, yolanda, "👍")
    session.commit()

    assert "Confirmado" in confirm_reply.reply_text
    assert llm.call_count == 1
    confirmed = repo.get_with_splits(tenant.id, pending.id)
    assert confirmed is not None
    assert confirmed[0].status is TransactionStatus.CONFIRMED
    commission_rows = _commissions(session, tenant.id)
    assert len(commission_rows) == 1
    row = commission_rows[0]
    assert row["transaction_id"] == pending.id
    assert row["staff_id"] == yolanda.id
    assert row["base_amount"] == Decimal("2000.00")
    assert row["rate"] == Decimal("0.5000")
    assert row["amount"] == Decimal("1000.00")


def test_credit_fiado_sale_appears_in_daily_close_pending_fiado_total(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    owner: Staff = salon["owner"]  # type: ignore[assignment]
    yolanda: Staff = salon["yolanda"]  # type: ignore[assignment]
    payload = {
        "client_name": "Luisa",
        "service_codes": ["Tinte"],
        "payments": [{"method": "CREDIT_FIADO", "amount": "350.00"}],
        "product_source": "SALON",
    }
    llm = MockLLMClient([_llm_json(payload)])
    agent = StaffAgent(session, llm)

    agent.handle_message(tenant.id, yolanda, "Fié un tinte a Luisa por 350")
    agent.handle_message(tenant.id, yolanda, "sí")
    session.commit()

    close = agent.handle_message(tenant.id, owner, "cierre")
    session.commit()

    assert isinstance(close.summary, DailyCloseSummary)
    assert close.summary.pending_fiado_total == Decimal("350.00")
    assert close.summary.totals_by_method[PaymentMethod.CREDIT_FIADO] == Decimal("350.00")
    assert close.summary.total_sales == Decimal("350.00")
    assert "Fiado pendiente: RD$350.00" in close.reply_text


def test_cancellation_voids_transaction_and_excludes_it_from_daily_close(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    owner: Staff = salon["owner"]  # type: ignore[assignment]
    yolanda: Staff = salon["yolanda"]  # type: ignore[assignment]
    payload = {
        "client_name": "Rosa",
        "service_codes": ["Tinte"],
        "payments": [{"method": "CASH", "amount": "800.00"}],
        "product_source": "SALON",
    }
    llm = MockLLMClient([_llm_json(payload)])
    agent = StaffAgent(session, llm)
    repo = TransactionRepository(session)

    agent.handle_message(tenant.id, yolanda, "Cobré 800 en efectivo a Rosa")
    session.commit()
    pending = repo.get_latest_pending_for_staff(tenant.id, yolanda.id)
    assert pending is not None

    cancel_reply = agent.handle_message(tenant.id, yolanda, "cancela")
    session.commit()

    assert "anulada" in cancel_reply.reply_text
    voided = repo.get_with_splits(tenant.id, pending.id)
    assert voided is not None
    assert voided[0].status is TransactionStatus.VOIDED
    assert _commissions(session, tenant.id) == []
    today = datetime.now(timezone(timedelta(hours=-4))).date()
    assert repo.list_confirmed_for_date(tenant.id, today) == []

    close = agent.handle_message(tenant.id, owner, "cuadre")
    assert isinstance(close.summary, DailyCloseSummary)
    assert close.summary.total_sales == Decimal("0.00")
    assert close.summary.commissions_by_staff == {}


def test_owner_daily_close_has_exact_totals_by_method_and_stylist(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    owner: Staff = salon["owner"]  # type: ignore[assignment]
    yolanda: Staff = salon["yolanda"]  # type: ignore[assignment]
    carla: Staff = salon["carla"]  # type: ignore[assignment]
    responses = [
        _llm_json(
            {
                "client_name": "Cliente Uno",
                "service_codes": ["Tinte"],
                "payments": [
                    {"method": "CASH", "amount": "300.00"},
                    {"method": "TRANSFER_BHD", "amount": "700.00"},
                ],
                "product_source": "SALON",
            }
        ),
        _llm_json(
            {
                "client_name": "Cliente Dos",
                "service_codes": ["Tinte"],
                "payments": [
                    {"method": "CASH", "amount": "200.00"},
                    {"method": "CARD", "amount": "800.00"},
                ],
                "product_source": "STYLIST",
            }
        ),
    ]
    agent = StaffAgent(session, MockLLMClient(responses))

    agent.handle_message(tenant.id, yolanda, "Venta uno")
    agent.handle_message(tenant.id, yolanda, "dale")
    agent.handle_message(tenant.id, carla, "Venta dos")
    agent.handle_message(tenant.id, carla, "confirma")
    session.commit()

    close = agent.handle_message(tenant.id, owner, "cuadre diario")
    session.commit()

    assert isinstance(close.summary, DailyCloseSummary)
    summary = close.summary
    assert summary.total_sales == Decimal("2000.00")
    assert summary.totals_by_method[PaymentMethod.CASH] == Decimal("500.00")
    assert summary.totals_by_method[PaymentMethod.TRANSFER_BHD] == Decimal("700.00")
    assert summary.totals_by_method[PaymentMethod.CARD] == Decimal("800.00")
    assert summary.pending_fiado_total == Decimal("0.00")
    assert summary.commissions_by_staff[yolanda.id] == Decimal("500.00")
    assert summary.commissions_by_staff[carla.id] == Decimal("600.00")
    assert "Yolanda Pérez" in close.reply_text
    assert "Carla Gómez" in close.reply_text
    assert "RD$2,000.00" in close.reply_text


def test_message_router_invokes_staff_agent_and_logs_outbound_service(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    yolanda: Staff = salon["yolanda"]  # type: ignore[assignment]
    gateway = MockWhatsAppAdapter()
    llm = MockLLMClient([_llm_json(_mixed_payload())])
    router = MessageRouter(
        session, gateway=gateway, staff_agent=StaffAgent(session, llm)
    )
    meta_id = f"wamid.staff.{uuid4()}"

    result = router.route_inbound(
        InboundMessage(
            tenant_id=tenant.id,
            meta_message_id=meta_id,
            from_phone=yolanda.phone_e164,
            message_type="text",
            text="Cobré tinte a María: 1500 transferencia BHD y 500 efectivo",
        )
    )
    session.commit()

    assert result["lane"] == "CARRIL_B_STAFF"
    assert "RD$2,000.00" in result["reply"]
    assert len(gateway.sent_messages) == 1
    assert gateway.sent_messages[0].category == MessageCategory.SERVICE
    outbound = session.execute(
        text(
            "SELECT category, estimated_cost_usd FROM wa_message_log "
            "WHERE tenant_id = :tid AND direction = 'OUTBOUND' "
            "AND recipient_phone_e164 = :phone"
        ),
        {"tid": tenant.id, "phone": yolanda.phone_e164},
    ).mappings().all()
    assert len(outbound) == 1
    assert outbound[0]["category"] == "SERVICE"
    assert outbound[0]["estimated_cost_usd"] == Decimal("0.0000")
