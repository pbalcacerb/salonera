"""Pruebas unitarias del catálogo de tools, agente y clientes LLM del Carril A."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
from psycopg.errors import ExclusionViolation
from sqlalchemy.exc import IntegrityError

from salon_agente.application.client_agent import (
    CLIENT_SYSTEM_PROMPT,
    FALLBACK_REPLY,
    ClientAgent,
)
from salon_agente.application.client_tools import (
    AST,
    CHEMICAL_DISCLAIMER,
    CLIENT_TOOL_SCHEMAS,
    ClientToolExecutor,
)
from salon_agente.domain.agent import LLMResponse, ToolCall
from salon_agente.domain.models import (
    Appointment,
    AppointmentStatus,
    Service,
    Staff,
    StaffRole,
)
from salon_agente.infrastructure.llm.deepseek_client import (
    DeepSeekClient,
    LLMConfigurationError,
    LLMTimeoutError,
)
from salon_agente.infrastructure.llm.mock_llm import MockLLMClient

TENANT_ID = UUID("11111111-1111-1111-1111-111111111111")


class FakeServiceRepository:
    def __init__(self, services: list[Service]) -> None:
        self._services = services

    def list_active(self, tenant_id: UUID) -> list[Service]:
        assert tenant_id == TENANT_ID
        return [service for service in self._services if service.is_active]


class FakeStaffRepository:
    def __init__(self, staff: list[Staff]) -> None:
        self._staff = staff

    def list_active(self, tenant_id: UUID) -> list[Staff]:
        assert tenant_id == TENANT_ID
        return [member for member in self._staff if member.is_active]


class FakeAppointmentRepository:
    def __init__(self, existing: list[Appointment] | None = None) -> None:
        self.items = list(existing or [])
        self.raise_conflict = False

    def list_overlapping(
        self, tenant_id: UUID, staff_id: UUID, starts_at: datetime, ends_at: datetime
    ) -> list[Appointment]:
        return [
            item
            for item in self.items
            if item.tenant_id == tenant_id
            and item.staff_id == staff_id
            and item.starts_at < ends_at
            and item.ends_at > starts_at
        ]

    def create(self, appointment: Appointment) -> Appointment:
        if self.raise_conflict:
            raise IntegrityError("INSERT", {}, ExclusionViolation("overlap"))
        self.items.append(appointment)
        return appointment


def _services() -> list[Service]:
    return [
        Service(
            tenant_id=TENANT_ID,
            name="Tinte",
            price_min=Decimal("1500.00"),
            price_max=Decimal("3500.00"),
            is_chemical=True,
        ),
        Service(
            tenant_id=TENANT_ID,
            name="Lavado & Blower",
            price_min=Decimal("500.00"),
            price_max=Decimal("800.00"),
            is_chemical=False,
        ),
    ]


def _executor(
    appointments: FakeAppointmentRepository | None = None,
    staff: Staff | None = None,
) -> tuple[ClientToolExecutor, FakeAppointmentRepository]:
    appt_repo = appointments or FakeAppointmentRepository()
    member = staff or Staff(
        tenant_id=TENANT_ID,
        full_name="Yolanda Pérez",
        phone_e164="+18095550001",
        role=StaffRole.STYLIST,
    )
    executor = ClientToolExecutor(
        TENANT_ID,
        services=FakeServiceRepository(_services()),
        appointments=appt_repo,
        staff=FakeStaffRepository([member]),
    )
    return executor, appt_repo


def test_client_tool_schemas_only_expose_four_authorized_tools() -> None:
    names = [schema["function"]["name"] for schema in CLIENT_TOOL_SCHEMAS]

    assert names == [
        "check_availability",
        "estimate_price",
        "book_appointment",
        "escalate_to_human",
    ]
    serialized = json.dumps(CLIENT_TOOL_SCHEMAS).lower()
    forbidden = (
        "commission",
        "comision",
        "comisión",
        "transaction",
        "payment",
        "caja",
        "checkout",
        "void",
        "refund",
    )
    assert all(word not in serialized for word in forbidden)


def test_estimate_price_returns_range_as_strings_and_chemical_disclaimer() -> None:
    executor, _ = _executor()

    chemical = executor.execute("estimate_price", {"service_code": "tinte"})
    assert chemical["ok"] is True
    assert chemical["price_min"] == "1500.00"
    assert chemical["price_max"] == "3500.00"
    assert isinstance(chemical["price_min"], str)
    assert isinstance(chemical["price_max"], str)
    assert chemical["is_chemical"] is True
    assert chemical["disclaimer"] == CHEMICAL_DISCLAIMER
    assert chemical["disclaimer"] == (
        "El precio final se confirma evaluando el cabello en el salón."
    )

    simple = executor.execute("estimate_price", {"service_code": "lavado-blower"})
    assert simple["ok"] is True
    assert simple["price_min"] == "500.00"
    assert simple["price_max"] == "800.00"
    assert simple["is_chemical"] is False
    assert "disclaimer" not in simple


def test_estimate_price_unknown_service_returns_friendly_error() -> None:
    executor, _ = _executor()

    result = executor.estimate_price("keratina-inexistente")

    assert result["ok"] is False
    assert result["error"] == "service_not_found"


def test_unknown_and_forbidden_tools_are_rejected() -> None:
    executor, _ = _executor()

    result = executor.execute("create_transaction", {"amount": "100"})

    assert result["ok"] is False
    assert result["error"] == "unknown_tool"
    assert set(executor.allowed_tools) == {
        "check_availability",
        "estimate_price",
        "book_appointment",
        "escalate_to_human",
    }


def test_check_availability_returns_slots_between_9_and_19_ast() -> None:
    executor, _ = _executor()

    result = executor.check_availability("2027-03-15", "lavado-blower")

    assert result["ok"] is True
    slots = result["available_slots"]
    assert len(slots) == 10
    assert slots[0] == "2027-03-15T09:00:00-04:00"
    assert slots[-1] == "2027-03-15T18:00:00-04:00"
    assert all(dt.endswith("-04:00") for dt in slots)


def test_check_availability_excludes_slot_with_existing_appointment() -> None:
    staff = Staff(
        tenant_id=TENANT_ID,
        full_name="Yolanda Pérez",
        phone_e164="+18095550001",
        role=StaffRole.STYLIST,
    )
    start = datetime(2027, 3, 15, 14, 0, tzinfo=AST)
    existing = Appointment(
        tenant_id=TENANT_ID,
        staff_id=staff.id,
        starts_at=start,
        ends_at=start + timedelta(hours=1),
        status=AppointmentStatus.CONFIRMED,
    )
    appt_repo = FakeAppointmentRepository([existing])
    executor, _ = _executor(appt_repo, staff)

    result = executor.check_availability("2027-03-15", "lavado-blower")

    assert "2027-03-15T14:00:00-04:00" not in result["available_slots"]
    assert "2027-03-15T13:00:00-04:00" in result["available_slots"]
    assert "2027-03-15T15:00:00-04:00" in result["available_slots"]


def test_book_appointment_persists_appointment() -> None:
    executor, appt_repo = _executor()

    result = executor.book_appointment(
        client_phone="+18095551234",
        client_name="María Gómez",
        service_code="lavado-blower",
        starts_at_iso="2027-03-15T14:00:00-04:00",
        notes="Pelo largo",
    )

    assert result["ok"] is True
    assert result["starts_at"] == "2027-03-15T14:00:00-04:00"
    assert result["ends_at"] == "2027-03-15T15:00:00-04:00"
    assert result["client_phone"] == "+18095551234"
    assert len(appt_repo.items) == 1
    assert appt_repo.items[0].starts_at == datetime(2027, 3, 15, 18, 0, tzinfo=UTC)


def test_book_appointment_converts_exclusion_violation_to_friendly_error() -> None:
    appt_repo = FakeAppointmentRepository()
    appt_repo.raise_conflict = True
    executor, _ = _executor(appt_repo)

    result = executor.book_appointment(
        client_phone="+18095551234",
        client_name="María Gómez",
        service_code="lavado-blower",
        starts_at_iso="2027-03-15T14:00:00-04:00",
    )

    assert result["ok"] is False
    assert result["error"] == "schedule_conflict"
    assert "ocupado" in result["message"]


def test_escalate_to_human_returns_flag_and_reason() -> None:
    executor, _ = _executor()

    result = executor.escalate_to_human("El cliente quiere hablar con una persona")

    assert result == {
        "escalated": True,
        "reason": "El cliente quiere hablar con una persona",
    }


def test_system_prompt_covers_dominican_modisms_and_safety_rules() -> None:
    for phrase in (
        "lavado y blower",
        "tubi",
        "gotero",
        "sacar la raíz",
        "hacerme las manos",
        "un chin de tinte",
        "2 o 3 líneas",
        "procesos químicos",
        "comisiones",
        "caja",
    ):
        assert phrase in CLIENT_SYSTEM_PROMPT


def test_client_agent_stops_at_max_iterations_anti_loop() -> None:
    repeated_call = LLMResponse(
        tool_calls=[
            ToolCall(
                id="call_loop",
                name="estimate_price",
                arguments={"service_code": "tinte"},
            )
        ]
    )
    llm = MockLLMClient([repeated_call])

    class FakeExecutor:
        def execute_tool_call(self, tool_call: ToolCall) -> dict[str, Any]:
            return {"ok": True, "tool": tool_call.name}

    agent = ClientAgent(
        None,
        llm,
        tool_executor_factory=lambda _tenant_id, _phone: FakeExecutor(),  # type: ignore[arg-type]
    )

    result = agent.handle_message(TENANT_ID, "+18095550000", "¿Precio del tinte?")

    assert llm.call_count == 4
    assert result.reply_text == FALLBACK_REPLY
    assert result.tool_calls_used == 4
    assert result.escalated is False
    first_messages = llm.calls[0]["messages"]
    assert first_messages[0] == {"role": "system", "content": CLIENT_SYSTEM_PROMPT}
    assert [call["function"]["name"] for call in llm.calls[0]["tools"]] == [
        "check_availability",
        "estimate_price",
        "book_appointment",
        "escalate_to_human",
    ]


def test_client_agent_escalates_when_tool_called() -> None:
    llm = MockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call_esc",
                        name="escalate_to_human",
                        arguments={"reason": "Quiere hablar con una persona"},
                    )
                ]
            ),
            LLMResponse(content="Listo, ya le aviso a una compañera del salón."),
        ]
    )

    class FakeExecutor:
        def execute_tool_call(self, tool_call: ToolCall) -> dict[str, Any]:
            return {"escalated": True, "reason": tool_call.arguments["reason"]}

    agent = ClientAgent(
        None,
        llm,
        tool_executor_factory=lambda _tenant_id, _phone: FakeExecutor(),  # type: ignore[arg-type]
    )

    result = agent.handle_message(TENANT_ID, "+18095550000", "Quiero hablar con alguien")

    assert result.reply_text == "Listo, ya le aviso a una compañera del salón."
    assert result.escalated is True
    assert result.tool_calls_used == 1


def test_mock_llm_client_is_deterministic_and_records_calls() -> None:
    first = LLMResponse(content="Primera")
    second = LLMResponse(
        tool_calls=[ToolCall(id="c1", name="estimate_price", arguments={"service_code": "tinte"})]
    )
    llm = MockLLMClient([first, second])

    assert llm.chat([{"role": "user", "content": "hola"}], CLIENT_TOOL_SCHEMAS) == first
    assert llm.chat([{"role": "user", "content": "hola"}], CLIENT_TOOL_SCHEMAS) == second
    assert llm.chat([{"role": "user", "content": "hola"}], CLIENT_TOOL_SCHEMAS) == second
    assert llm.call_count == 3
    assert len(llm.calls[0]["messages"]) == 1


def _make_deepseek_client(handler: Any) -> DeepSeekClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    return DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.test",
        model="deepseek-v4.1-flash-1017",
        timeout=5.0,
        http_client=http_client,
    )


def test_deepseek_client_parses_tool_calls_and_text() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_abc",
                                    "type": "function",
                                    "function": {
                                        "name": "estimate_price",
                                        "arguments": '{"service_code": "tinte"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    client = _make_deepseek_client(handler)
    response = client.chat([{"role": "user", "content": "precio"}], CLIENT_TOOL_SCHEMAS)
    client.close()

    assert captured["url"] == "https://api.deepseek.test/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test"
    assert captured["payload"]["model"] == "deepseek-v4.1-flash-1017"
    assert captured["payload"]["tools"] == CLIENT_TOOL_SCHEMAS
    assert response.content is None
    assert response.tool_calls == [
        ToolCall(id="call_abc", name="estimate_price", arguments={"service_code": "tinte"})
    ]


def test_deepseek_client_handles_timeout_cleanly() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    client = _make_deepseek_client(handler)
    with pytest.raises(LLMTimeoutError):
        client.chat([{"role": "user", "content": "hola"}])
    client.close()


def test_deepseek_client_requires_api_key() -> None:
    client = DeepSeekClient(
        api_key="",
        base_url="https://api.deepseek.test",
        model="deepseek-v4.1-flash-1017",
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200))),
    )
    with pytest.raises(LLMConfigurationError):
        client.chat([{"role": "user", "content": "hola"}])
    client.close()
