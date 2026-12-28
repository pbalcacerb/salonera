"""Enrutamiento de mensajes entrantes, cuotas salientes y registro de mensajes."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from salon_agente.application.client_agent import ClientAgent
from salon_agente.application.staff_agent import StaffAgent
from salon_agente.domain.messaging import (
    InboundMessage,
    Lane,
    MessageCategory,
    MessagingGateway,
    OutboundMessage,
)
from salon_agente.domain.models import Tenant
from salon_agente.infrastructure.db.repositories import (
    StaffRepository,
    TenantRepository,
    WaMessageLogRepository,
)
from salon_agente.infrastructure.messaging.mock_adapter import MockWhatsAppAdapter

UNIT_COSTS_USD: dict[MessageCategory, Decimal] = {
    MessageCategory.SERVICE: Decimal("0.0000"),
    MessageCategory.UTILITY: Decimal("0.0113"),
    MessageCategory.MARKETING: Decimal("0.0740"),
}

DEFAULT_UNIT_COSTS = UNIT_COSTS_USD
UNIT_COSTS = UNIT_COSTS_USD
SERVICE_COST_USD = UNIT_COSTS_USD[MessageCategory.SERVICE]
UTILITY_COST_USD = UNIT_COSTS_USD[MessageCategory.UTILITY]
MARKETING_COST_USD = UNIT_COSTS_USD[MessageCategory.MARKETING]


class QuotaExceededError(Exception):
    """Se lanza cuando un envío supera la cuota mensual configurada del tenant."""


class QuotaGuard:
    """Valida cuotas mensuales de mensajes UTILITY y MARKETING."""

    def __init__(self, message_log_repository: Any) -> None:
        self._messages = message_log_repository

    def check(
        self,
        tenant: Tenant,
        category: MessageCategory | str,
        now: datetime | None = None,
    ) -> None:
        normalized = MessageCategory(category)
        limit = _quota_limit(tenant, normalized)
        if limit is None:
            return
        moment = now or datetime.now(UTC)
        used = self._messages.count_monthly_outbound(
            tenant.id, normalized.value, moment.year, moment.month
        )
        if used >= limit:
            raise QuotaExceededError(
                f"Cuota mensual de {normalized.value} alcanzada para el tenant "
                f"{tenant.id}: {used}/{limit}"
            )


def _quota_limit(tenant: Tenant, category: MessageCategory) -> int | None:
    if category is MessageCategory.UTILITY:
        return tenant.monthly_wa_utility_quota
    if category is MessageCategory.MARKETING:
        return tenant.monthly_wa_marketing_quota
    return None


class MessageRouter:
    """Orquesta idempotencia, registro de entrantes y enrutamiento por carril."""

    def __init__(
        self,
        session: Session,
        gateway: MessagingGateway | None = None,
        client_agent: ClientAgent | None = None,
        staff_agent: StaffAgent | None = None,
    ) -> None:
        self._session = session
        self._staff = StaffRepository(session)
        self._tenants = TenantRepository(session)
        self._messages = WaMessageLogRepository(session)
        self._gateway: MessagingGateway = gateway or MockWhatsAppAdapter()
        self._quota_guard = QuotaGuard(self._messages)
        self._client_agent = client_agent
        self._staff_agent = staff_agent

    @property
    def gateway(self) -> MessagingGateway:
        return self._gateway

    def route_inbound(self, inbound: InboundMessage) -> dict[str, Any]:
        """Procesa un mensaje entrante de forma idempotente y determina su carril."""
        if self._messages.exists_by_meta_id(inbound.tenant_id, inbound.meta_message_id):
            return {"status": "duplicate", "lane": None}

        self._messages.record_message(
            tenant_id=inbound.tenant_id,
            meta_message_id=inbound.meta_message_id,
            direction="INBOUND",
            category=MessageCategory.SERVICE.value,
            estimated_cost_usd=SERVICE_COST_USD,
            recipient_phone_e164=inbound.from_phone,
        )
        lane = self._resolve_lane(inbound.tenant_id, inbound.from_phone)
        result: dict[str, Any] = {
            "status": "routed",
            "lane": lane,
            "meta_message_id": inbound.meta_message_id,
            "message_type": inbound.message_type,
            "from_phone": inbound.from_phone,
            "text": inbound.text,
            "media_id": inbound.media_id,
        }
        if lane is Lane.CARRIL_A_CLIENT and self._client_agent is not None:
            self._handle_client_message(inbound, result)
        if lane is Lane.CARRIL_B_STAFF and self._staff_agent is not None:
            self._handle_staff_message(inbound, result)
        return result

    # Alias corto para consumidores que lo prefieran.
    route = route_inbound

    def _handle_client_message(
        self, inbound: InboundMessage, result: dict[str, Any]
    ) -> None:
        if not inbound.text:
            return
        agent_result = self._client_agent.handle_message(
            inbound.tenant_id, inbound.from_phone, inbound.text
        )
        result["reply"] = agent_result.reply_text
        result["escalated"] = agent_result.escalated
        result["tool_calls_used"] = agent_result.tool_calls_used
        if not agent_result.reply_text:
            return
        tenant = self._tenants.get_by_id(inbound.tenant_id)
        if tenant is None:
            return
        outbound = OutboundMessage(
            tenant_id=inbound.tenant_id,
            to_phone=inbound.from_phone,
            text=agent_result.reply_text,
            category=MessageCategory.SERVICE,
        )
        self.send_message(tenant, outbound)

    def _handle_staff_message(
        self, inbound: InboundMessage, result: dict[str, Any]
    ) -> None:
        if not inbound.text:
            return
        staff = self._staff.get_by_phone(inbound.tenant_id, inbound.from_phone)
        if staff is None or not staff.is_active:
            return
        agent_result = self._staff_agent.handle_message(
            inbound.tenant_id, staff, inbound.text
        )
        result["reply"] = agent_result.reply_text
        if agent_result.summary is not None:
            result["summary"] = agent_result.summary
        if not agent_result.reply_text:
            return
        tenant = self._tenants.get_by_id(inbound.tenant_id)
        if tenant is None:
            return
        outbound = OutboundMessage(
            tenant_id=inbound.tenant_id,
            to_phone=inbound.from_phone,
            text=agent_result.reply_text,
            category=MessageCategory.SERVICE,
        )
        self.send_message(tenant, outbound)

    def _resolve_lane(self, tenant_id: Any, phone: str) -> Lane:
        staff = self._staff.get_by_phone(tenant_id, phone)
        if staff is not None and staff.is_active:
            return Lane.CARRIL_B_STAFF
        return Lane.CARRIL_A_CLIENT

    def send_message(
        self,
        tenant: Tenant,
        message: OutboundMessage,
        now: datetime | None = None,
    ) -> str:
        """Envía un mensaje saliente respetando cuota y registra su costo."""
        category = MessageCategory(message.category)
        self._quota_guard.check(tenant, category, now=now)
        meta_message_id = self._gateway.send_message(message)
        self._messages.record_message(
            tenant_id=message.tenant_id,
            meta_message_id=meta_message_id,
            direction="OUTBOUND",
            category=category.value,
            estimated_cost_usd=UNIT_COSTS_USD[category],
            recipient_phone_e164=message.to_phone,
        )
        return meta_message_id

    send_outbound = send_message
