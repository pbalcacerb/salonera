"""Pruebas unitarias de parseo de webhooks de Meta y reglas de cuota."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from salon_agente.application.message_router import (
    MARKETING_COST_USD,
    SERVICE_COST_USD,
    UTILITY_COST_USD,
    QuotaExceededError,
    QuotaGuard,
)
from salon_agente.domain.messaging import MessageCategory
from salon_agente.domain.models import Tenant
from salon_agente.infrastructure.messaging.meta_parser import parse_meta_webhook


def _webhook_payload(message: dict[str, object], phone_number_id: str = "PNID-1") -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "18292972020",
                                "phone_number_id": phone_number_id,
                            },
                            "messages": [message],
                        },
                    }
                ],
            }
        ],
    }


def test_parse_text_message() -> None:
    payload = _webhook_payload(
        {
            "from": "18095551234",
            "id": "wamid.text.1",
            "timestamp": "1700000000",
            "type": "text",
            "text": {"body": "Hola, quiero cita"},
        }
    )

    parsed = parse_meta_webhook(payload)

    assert len(parsed) == 1
    message = parsed[0]
    assert message.phone_number_id == "PNID-1"
    assert message.meta_message_id == "wamid.text.1"
    assert message.from_phone == "18095551234"
    assert message.message_type == "text"
    assert message.text == "Hola, quiero cita"
    assert message.media_id is None
    assert message.received_at == datetime.fromtimestamp(1700000000, tz=UTC)


def test_parse_audio_message() -> None:
    payload = _webhook_payload(
        {
            "from": "18095551234",
            "id": "wamid.audio.1",
            "timestamp": "1700000001",
            "type": "audio",
            "audio": {"id": "MEDIA-AUDIO-1", "mime_type": "audio/ogg"},
        }
    )

    parsed = parse_meta_webhook(payload)

    assert len(parsed) == 1
    assert parsed[0].message_type == "audio"
    assert parsed[0].media_id == "MEDIA-AUDIO-1"
    assert parsed[0].text is None


def test_parse_image_message() -> None:
    payload = _webhook_payload(
        {
            "from": "18095551234",
            "id": "wamid.image.1",
            "timestamp": "1700000002",
            "type": "image",
            "image": {"id": "MEDIA-IMG-1", "mime_type": "image/jpeg"},
        },
        phone_number_id="PNID-2",
    )

    parsed = parse_meta_webhook(payload)

    assert len(parsed) == 1
    assert parsed[0].phone_number_id == "PNID-2"
    assert parsed[0].message_type == "image"
    assert parsed[0].media_id == "MEDIA-IMG-1"
    assert parsed[0].text is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        None,
        {"entry": []},
        {"entry": [{"changes": [{"value": {"statuses": [{"id": "status-1"}]}}]}]},
        {"entry": [{"changes": [{"value": {"messages": []}}]}]},
        {"object": "whatsapp_business_account"},
    ],
)
def test_parse_empty_and_status_payloads_do_not_explode(payload: dict | None) -> None:
    assert parse_meta_webhook(payload) == []


def test_parse_ignores_unsupported_message_types() -> None:
    payload = _webhook_payload(
        {"from": "18095551234", "id": "wamid.loc.1", "type": "location"}
    )
    assert parse_meta_webhook(payload) == []


class FakeMessageLogRepository:
    def __init__(self, count: int) -> None:
        self.count = count
        self.calls: list[tuple] = []

    def count_monthly_outbound(
        self, tenant_id: object, category: str, year: int, month: int
    ) -> int:
        self.calls.append((tenant_id, category, year, month))
        return self.count


def _tenant(utility_quota: int = 250, marketing_quota: int = 15) -> Tenant:
    return Tenant(
        name="Salón Unit",
        phone_number_id=f"pnid-{uuid4()}",
        monthly_wa_utility_quota=utility_quota,
        monthly_wa_marketing_quota=marketing_quota,
    )


def test_unit_costs_are_decimal_with_expected_values() -> None:
    assert SERVICE_COST_USD == Decimal("0.0000")
    assert UTILITY_COST_USD == Decimal("0.0113")
    assert MARKETING_COST_USD == Decimal("0.0740")
    for cost in (SERVICE_COST_USD, UTILITY_COST_USD, MARKETING_COST_USD):
        assert isinstance(cost, Decimal)


def test_quota_guard_blocks_marketing_at_limit() -> None:
    tenant = _tenant(marketing_quota=15)
    guard_at_limit = QuotaGuard(FakeMessageLogRepository(15))

    with pytest.raises(QuotaExceededError):
        guard_at_limit.check(tenant, MessageCategory.MARKETING)

    guard_below = QuotaGuard(FakeMessageLogRepository(14))
    guard_below.check(tenant, MessageCategory.MARKETING)


def test_quota_guard_blocks_utility_over_quota() -> None:
    tenant = _tenant(utility_quota=2)
    guard = QuotaGuard(FakeMessageLogRepository(2))

    with pytest.raises(QuotaExceededError):
        guard.check(tenant, MessageCategory.UTILITY)

    guard_zero = QuotaGuard(FakeMessageLogRepository(0))
    guard_zero.check(tenant, MessageCategory.UTILITY)


def test_quota_guard_allows_service_without_checking_quota() -> None:
    tenant = _tenant(utility_quota=0, marketing_quota=0)
    repo = FakeMessageLogRepository(999)
    QuotaGuard(repo).check(tenant, MessageCategory.SERVICE)
    assert repo.calls == []


def test_quota_guard_uses_requested_year_and_month() -> None:
    tenant = _tenant(marketing_quota=5)
    repo = FakeMessageLogRepository(0)
    moment = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)

    QuotaGuard(repo).check(tenant, MessageCategory.MARKETING, now=moment)

    assert repo.calls == [(tenant.id, "MARKETING", 2026, 12)]
