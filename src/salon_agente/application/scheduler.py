"""Casos de uso programados: recordatorios de citas y cierre diario a dueñas."""

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from salon_agente.application.message_router import MessageRouter, QuotaExceededError
from salon_agente.domain.ledger import format_daily_close_message, summarize_daily_close
from salon_agente.domain.messaging import MessageCategory, MessagingGateway, OutboundMessage
from salon_agente.domain.models import Appointment, Tenant
from salon_agente.infrastructure.db.repositories import (
    AppointmentRepository,
    StaffRepository,
    TenantRepository,
    TransactionRepository,
    WaMessageLogRepository,
)

AST = timezone(timedelta(hours=-4), "AST")
REMINDER_START_OFFSET = timedelta(minutes=105)
REMINDER_END_OFFSET = timedelta(minutes=135)
SERVICE_WINDOW = timedelta(hours=24)


def _reminder_text(tenant: Tenant, appointment: Appointment) -> str:
    local_start = appointment.starts_at.astimezone(AST)
    client = appointment.client_name or "Hola"
    return (
        f"Hola {client}, te recordamos tu cita en {tenant.name} hoy a las "
        f"{local_start:%H:%M}. ¡Te esperamos!"
    )


def send_upcoming_reminders(
    now: datetime,
    tenant_id: UUID,
    session: Session,
    gateway: MessagingGateway | None = None,
) -> dict[str, Any]:
    """Envía recordatorios UTILITY a citas CONFIRMED entre now+105m y now+135m."""
    result: dict[str, Any] = {"sent": [], "skipped_quota": [], "skipped_no_phone": []}
    tenant = TenantRepository(session).get_by_id(tenant_id)
    if tenant is None:
        return result

    appointments = AppointmentRepository(session).list_confirmed_in_range(
        tenant_id, now + REMINDER_START_OFFSET, now + REMINDER_END_OFFSET
    )
    router = MessageRouter(session, gateway=gateway)
    for appointment in appointments:
        if not appointment.client_phone_e164:
            result["skipped_no_phone"].append(str(appointment.id))
            continue
        outbound = OutboundMessage(
            tenant_id=tenant.id,
            to_phone=appointment.client_phone_e164,
            text=_reminder_text(tenant, appointment),
            category=MessageCategory.UTILITY,
        )
        try:
            router.send_message(tenant, outbound, now=now)
        except QuotaExceededError:
            result["skipped_quota"].append(str(appointment.id))
            continue
        result["sent"].append(str(appointment.id))
    return result


def _owner_has_open_window(
    messages: WaMessageLogRepository, tenant_id: UUID, phone: str, moment: datetime
) -> bool:
    return messages.has_inbound_from_phone_since(
        tenant_id, phone, moment - SERVICE_WINDOW
    )


def send_daily_close_to_owners(
    target_date: date,
    session: Session,
    gateway: MessagingGateway | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Envía el cierre diario a la dueña (OWNER) de cada tenant activo."""
    moment = now or datetime.now(UTC)
    result: dict[str, Any] = {"sent": [], "skipped_quota": [], "skipped_no_owner": []}
    tenants = TenantRepository(session).list_active()
    staff = StaffRepository(session)
    transactions = TransactionRepository(session)
    messages = WaMessageLogRepository(session)
    router = MessageRouter(session, gateway=gateway)

    for tenant in tenants:
        owner = staff.get_owner(tenant.id)
        if owner is None:
            result["skipped_no_owner"].append(str(tenant.id))
            continue
        entries = transactions.list_confirmed_for_date(tenant.id, target_date)
        summary = summarize_daily_close(target_date, entries)
        names = {member.id: member.full_name for member in staff.list_active(tenant.id)}
        category = (
            MessageCategory.SERVICE
            if _owner_has_open_window(messages, tenant.id, owner.phone_e164, moment)
            else MessageCategory.UTILITY
        )
        outbound = OutboundMessage(
            tenant_id=tenant.id,
            to_phone=owner.phone_e164,
            text=format_daily_close_message(summary, names),
            category=category,
        )
        try:
            router.send_message(tenant, outbound, now=moment)
        except QuotaExceededError:
            result["skipped_quota"].append(str(tenant.id))
            continue
        result["sent"].append(str(tenant.id))
    return result
