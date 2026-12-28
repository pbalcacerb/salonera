"""Pruebas de integración del Carril A contra PostgreSQL 17 real con MockLLMClient."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from salon_agente.application.client_agent import ClientAgent
from salon_agente.application.client_tools import AST, CHEMICAL_DISCLAIMER
from salon_agente.application.message_router import MessageRouter
from salon_agente.domain.agent import LLMResponse, ToolCall
from salon_agente.domain.messaging import InboundMessage, MessageCategory
from salon_agente.domain.models import Service, Staff, StaffRole, Tenant
from salon_agente.infrastructure.db.connection import get_engine
from salon_agente.infrastructure.db.migrate import apply_pending_migrations
from salon_agente.infrastructure.db.repositories import (
    AppointmentRepository,
    ServiceRepository,
    StaffRepository,
    TenantRepository,
)
from salon_agente.infrastructure.llm.mock_llm import MockLLMClient
from salon_agente.infrastructure.messaging.mock_adapter import MockWhatsAppAdapter

BOOKING_DATE = "2027-03-15"
BOOKING_ISO = "2027-03-15T14:00:00-04:00"
BOOKING_UTC = datetime(2027, 3, 15, 18, 0, tzinfo=UTC)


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
        Tenant(name="Salón Agente", phone_number_id=f"pnid-agent-{uuid4()}")
    )
    session.commit()
    staff = StaffRepository(session).create(
        Staff(
            tenant_id=tenant.id,
            full_name="Yolanda Pérez",
            phone_e164="+18095550001",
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
        )
    )
    lavado = ServiceRepository(session).create(
        Service(
            tenant_id=tenant.id,
            name="Lavado & Blower",
            price_min=Decimal("500.00"),
            price_max=Decimal("800.00"),
            is_chemical=False,
        )
    )
    session.commit()
    try:
        yield {"tenant": tenant, "staff": staff, "tinte": tinte, "lavado": lavado}
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant.id})


def _tool_messages(llm: MockLLMClient, call_index: int) -> list[dict[str, object]]:
    messages = llm.calls[call_index]["messages"]
    return [message for message in messages if message.get("role") == "tool"]


def test_client_agent_quotes_tinte_range_with_chemical_disclaimer(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_price",
                        name="estimate_price",
                        arguments={"service_code": "tinte"},
                    )
                ]
            ),
            LLMResponse(
                content=(
                    "El Tinte va de RD$1,500.00 a RD$3,500.00. "
                    "El precio final se confirma evaluando el cabello en el salón."
                )
            ),
        ]
    )
    agent = ClientAgent(session, llm)

    result = agent.handle_message(tenant.id, "+18095551234", "¿Cuánto cuesta un tinte?")

    assert result.escalated is False
    assert result.tool_calls_used == 1
    assert "1,500" in result.reply_text
    assert "3,500" in result.reply_text
    tool_entries = _tool_messages(llm, 1)
    assert len(tool_entries) == 1
    payload = tool_entries[0]["content"]
    assert isinstance(payload, str)
    assert '"price_min": "1500.00"' in payload
    assert '"price_max": "3500.00"' in payload
    assert CHEMICAL_DISCLAIMER in payload


def test_client_agent_books_lavado_and_blower_and_persists_appointment(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_avail",
                        name="check_availability",
                        arguments={"date_str": BOOKING_DATE, "service_code": "lavado-blower"},
                    )
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_book",
                        name="book_appointment",
                        arguments={
                            "client_phone": "+18095555678",
                            "client_name": "Ana Rodríguez",
                            "service_code": "lavado-blower",
                            "starts_at_iso": BOOKING_ISO,
                            "notes": "Pelo rizado",
                        },
                    )
                ]
            ),
            LLMResponse(content="¡Listo! Te espero el 15 de marzo a las 2:00 p.m."),
        ]
    )
    agent = ClientAgent(session, llm)

    result = agent.handle_message(
        tenant.id, "+18095555678", "Quiero lavado y blower el 15 de marzo a las 2"
    )
    session.commit()

    assert result.tool_calls_used == 2
    assert result.escalated is False
    assert "Listo" in result.reply_text
    availability_payload = _tool_messages(llm, 1)[0]["content"]
    assert isinstance(availability_payload, str)
    assert BOOKING_ISO in availability_payload
    booking_payload = _tool_messages(llm, 2)[0]["content"]
    assert isinstance(booking_payload, str)
    assert '"ok": true' in booking_payload

    rows = session.execute(
        text("SELECT * FROM appointments WHERE tenant_id = :tid"),
        {"tid": tenant.id},
    ).mappings().all()
    assert len(rows) == 1
    row = rows[0]
    assert row["client_name"] == "Ana Rodríguez"
    assert row["client_phone_e164"] == "+18095555678"
    assert row["service_id"] == salon["lavado"].id  # type: ignore[union-attr]
    assert row["starts_at"] == BOOKING_UTC
    assert row["ends_at"] == BOOKING_UTC + timedelta(hours=1)
    assert row["status"] == "PENDING"
    assert row["notes"] == "Pelo rizado"


def test_client_agent_handles_double_booking_conflict_without_crashing(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    booking_call = ToolCall(
        id="call_book_1",
        name="book_appointment",
        arguments={
            "client_phone": "+18095551111",
            "client_name": "Cliente Uno",
            "service_code": "lavado-blower",
            "starts_at_iso": BOOKING_ISO,
        },
    )
    first_agent = ClientAgent(
        session,
        MockLLMClient(
            [
                LLMResponse(tool_calls=[booking_call]),
                LLMResponse(content="¡Cita confirmada para Cliente Uno!"),
            ]
        ),
    )
    first_result = first_agent.handle_message(tenant.id, "+18095551111", "Reserva 2pm")
    session.commit()
    assert first_result.tool_calls_used == 1

    second_llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_book_2",
                        name="book_appointment",
                        arguments={
                            "client_phone": "+18095552222",
                            "client_name": "Cliente Dos",
                            "service_code": "lavado-blower",
                            "starts_at_iso": BOOKING_ISO,
                        },
                    )
                ]
            ),
            LLMResponse(
                content="Ese horario ya está ocupado. ¿Te late a las 3:00 p.m.?"
            ),
        ]
    )
    second_agent = ClientAgent(session, second_llm)

    second_result = second_agent.handle_message(
        tenant.id, "+18095552222", "Quiero la misma hora"
    )
    session.commit()

    assert second_result.escalated is False
    assert second_result.tool_calls_used == 1
    assert "ocupado" in second_result.reply_text
    conflict_payload = _tool_messages(second_llm, 1)[0]["content"]
    assert isinstance(conflict_payload, str)
    assert '"error": "schedule_conflict"' in conflict_payload
    assert '"ok": false' in conflict_payload

    count = session.execute(
        text("SELECT COUNT(*) FROM appointments WHERE tenant_id = :tid"),
        {"tid": tenant.id},
    ).scalar_one()
    assert count == 1
    remaining = AppointmentRepository(session).list_in_range(
        tenant.id,
        salon["staff"].id,  # type: ignore[union-attr]
        BOOKING_UTC - timedelta(hours=1),
        BOOKING_UTC + timedelta(hours=2),
    )
    assert [appt.client_name for appt in remaining] == ["Cliente Uno"]


def test_client_agent_escalates_to_human(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_human",
                        name="escalate_to_human",
                        arguments={"reason": "La clienta pide hablar con una persona"},
                    )
                ]
            ),
            LLMResponse(content="Claro, ya le aviso a una compañera del salón."),
        ]
    )
    agent = ClientAgent(session, llm)

    result = agent.handle_message(
        tenant.id, "+18095559999", "Quiero hablar con una persona"
    )

    assert result.escalated is True
    assert result.tool_calls_used == 1
    assert "compañera" in result.reply_text
    payload = _tool_messages(llm, 1)[0]["content"]
    assert isinstance(payload, str)
    assert '"escalated": true' in payload


def test_message_router_sends_client_agent_reply_and_logs_outbound_service(
    session: Session, salon: dict[str, object]
) -> None:
    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_price",
                        name="estimate_price",
                        arguments={"service_code": "tinte"},
                    )
                ]
            ),
            LLMResponse(content="El Tinte va de RD$1,500 a RD$3,500. Se evalúa en el salón."),
        ]
    )
    gateway = MockWhatsAppAdapter()
    router = MessageRouter(
        session, gateway=gateway, client_agent=ClientAgent(session, llm)
    )
    meta_id = f"wamid.agent.{uuid4()}"

    result = router.route_inbound(
        InboundMessage(
            tenant_id=tenant.id,
            meta_message_id=meta_id,
            from_phone="+18095553333",
            message_type="text",
            text="¿Cuánto cuesta el tinte?",
        )
    )
    session.commit()

    assert result["lane"] == "CARRIL_A_CLIENT"
    assert result["reply"] == "El Tinte va de RD$1,500 a RD$3,500. Se evalúa en el salón."
    assert result["escalated"] is False
    assert result["tool_calls_used"] == 1
    assert len(gateway.sent_messages) == 1
    sent = gateway.sent_messages[0]
    assert sent.to_phone == "+18095553333"
    assert sent.category == MessageCategory.SERVICE

    outbound = session.execute(
        text(
            "SELECT direction, category, estimated_cost_usd, recipient_phone_e164 "
            "FROM wa_message_log WHERE tenant_id = :tid AND direction = 'OUTBOUND' "
            "AND recipient_phone_e164 = :phone"
        ),
        {"tid": tenant.id, "phone": "+18095553333"},
    ).mappings().all()
    assert len(outbound) == 1
    assert outbound[0]["category"] == "SERVICE"
    assert outbound[0]["estimated_cost_usd"] == Decimal("0.0000")


def test_availability_after_booking_removes_taken_slot(
    session: Session, salon: dict[str, object]
) -> None:
    from salon_agente.application.client_tools import ClientToolExecutor

    tenant: Tenant = salon["tenant"]  # type: ignore[assignment]
    executor = ClientToolExecutor(tenant.id, session)
    before = executor.check_availability(BOOKING_DATE, "lavado-blower")
    assert BOOKING_ISO in before["available_slots"]

    created = executor.book_appointment(
        client_phone="+18095554444",
        client_name="Cliente Prueba",
        service_code="lavado-blower",
        starts_at_iso=BOOKING_ISO,
    )
    session.commit()
    assert created["ok"] is True

    after = executor.check_availability(BOOKING_DATE, "lavado-blower")
    assert BOOKING_ISO not in after["available_slots"]
    assert all(slot.endswith("-04:00") for slot in after["available_slots"])
    assert AST.utcoffset(None) == timedelta(hours=-4)
