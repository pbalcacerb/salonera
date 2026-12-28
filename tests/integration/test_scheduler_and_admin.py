"""Pruebas de integración de scheduler, cierre diario y endpoint admin de uso."""

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from salon_agente.api.main import app
from salon_agente.application.scheduler import (
    send_daily_close_to_owners,
    send_upcoming_reminders,
)
from salon_agente.domain.ledger import format_daily_close_message, summarize_daily_close
from salon_agente.domain.messaging import MessageCategory
from salon_agente.domain.models import (
    Appointment,
    AppointmentStatus,
    PaymentMethod,
    PaymentSplit,
    Staff,
    StaffRole,
    Tenant,
    Transaction,
    TransactionStatus,
)
from salon_agente.infrastructure.config import get_settings
from salon_agente.infrastructure.db.connection import get_engine
from salon_agente.infrastructure.db.migrate import apply_pending_migrations
from salon_agente.infrastructure.db.repositories import (
    AppointmentRepository,
    StaffRepository,
    TenantRepository,
    TransactionRepository,
    WaMessageLogRepository,
)
from salon_agente.infrastructure.messaging.mock_adapter import MockWhatsAppAdapter

AST = timezone(timedelta(hours=-4), "AST")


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
        name: str = "Salón Scheduler",
        *,
        utility_quota: int = 250,
        marketing_quota: int = 15,
        owner_phone: str | None = "+18292972020",
        is_active: bool = True,
    ) -> Tenant:
        tenant = TenantRepository(session).create(
            Tenant(
                name=name,
                phone_number_id=f"pnid-sched-{uuid4()}",
                owner_phone_e164=owner_phone,
                monthly_wa_utility_quota=utility_quota,
                monthly_wa_marketing_quota=marketing_quota,
                is_active=is_active,
            )
        )
        session.commit()
        created.append(tenant.id)
        return tenant

    yield _create

    with engine.begin() as conn:
        for tenant_id in created:
            conn.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant_id})


def _add_staff(
    session: Session, tenant: Tenant, name: str, phone: str, role: StaffRole
) -> Staff:
    staff = StaffRepository(session).create(
        Staff(
            tenant_id=tenant.id,
            full_name=name,
            phone_e164=phone,
            role=role,
        )
    )
    session.commit()
    return staff


def _add_appointment(
    session: Session,
    tenant: Tenant,
    staff: Staff,
    starts_at: datetime,
    *,
    status: AppointmentStatus = AppointmentStatus.CONFIRMED,
    phone: str = "+18095550001",
) -> Appointment:
    appointment = AppointmentRepository(session).create(
        Appointment(
            tenant_id=tenant.id,
            staff_id=staff.id,
            client_name="Ana",
            client_phone_e164=phone,
            starts_at=starts_at,
            ends_at=starts_at + timedelta(hours=1),
            status=status,
        )
    )
    session.commit()
    return appointment


def test_upcoming_reminders_only_send_inside_window_and_record_utility_cost(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant()
    staff = _add_staff(session, tenant, "Estilista", "+18095551001", StaffRole.STYLIST)
    now = datetime.now(UTC).replace(microsecond=0)
    inside = _add_appointment(
        session, tenant, staff, now + timedelta(minutes=120), phone="+18095552001"
    )
    _add_appointment(session, tenant, staff, now + timedelta(minutes=60), phone="+18095552002")
    _add_appointment(session, tenant, staff, now + timedelta(minutes=180), phone="+18095552003")
    gateway = MockWhatsAppAdapter()

    result = send_upcoming_reminders(now, tenant.id, session, gateway=gateway)
    session.commit()

    assert result["sent"] == [str(inside.id)]
    assert result["skipped_quota"] == []
    assert len(gateway.sent_messages) == 1
    message = gateway.sent_messages[0]
    assert message.to_phone == "+18095552001"
    assert message.category is MessageCategory.UTILITY
    assert "Ana" in message.text

    row = session.execute(
        text(
            "SELECT direction, category, estimated_cost_usd FROM wa_message_log "
            "WHERE tenant_id = :tid AND recipient_phone_e164 = :phone"
        ),
        {"tid": tenant.id, "phone": "+18095552001"},
    ).one()
    assert row.direction == "OUTBOUND"
    assert row.category == "UTILITY"
    assert row.estimated_cost_usd == Decimal("0.0113")


def test_upcoming_reminders_skip_when_utility_quota_exhausted(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant(utility_quota=1)
    staff_one = _add_staff(session, tenant, "Estilista 1", "+18095551011", StaffRole.STYLIST)
    staff_two = _add_staff(session, tenant, "Estilista 2", "+18095551012", StaffRole.STYLIST)
    now = datetime.now(UTC).replace(microsecond=0)
    first = _add_appointment(
        session, tenant, staff_one, now + timedelta(minutes=118), phone="+18095552011"
    )
    second = _add_appointment(
        session, tenant, staff_two, now + timedelta(minutes=122), phone="+18095552012"
    )
    gateway = MockWhatsAppAdapter()

    result = send_upcoming_reminders(now, tenant.id, session, gateway=gateway)
    session.commit()

    assert result["sent"] == [str(first.id)]
    assert result["skipped_quota"] == [str(second.id)]
    assert len(gateway.sent_messages) == 1
    repo = WaMessageLogRepository(session)
    assert repo.count_monthly_outbound(tenant.id, "UTILITY", now.year, now.month) == 1


def _seed_confirmed_sale(session: Session, tenant: Tenant, staff: Staff, target_date: date) -> None:
    created_at = datetime.combine(target_date, time(15, 0), tzinfo=AST).astimezone(UTC)
    tx = Transaction(
        tenant_id=tenant.id,
        staff_id=staff.id,
        client_name="Carla",
        description="Corte",
        total_amount=Decimal("1500.00"),
        status=TransactionStatus.CONFIRMED,
        created_at=created_at,
    )
    split = PaymentSplit(
        tenant_id=tenant.id,
        transaction_id=tx.id,
        method=PaymentMethod.CASH,
        amount=Decimal("1500.00"),
        created_at=created_at,
    )
    TransactionRepository(session).create_with_splits(tx, [split])
    session.commit()


def test_daily_close_sends_exact_summary_to_owner(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant(name="Salón Cierre", owner_phone="+18095550099")
    owner = _add_staff(session, tenant, "Dueña", "+18095550099", StaffRole.OWNER)
    stylist = _add_staff(session, tenant, "Estilista", "+18095550098", StaffRole.STYLIST)
    target_date = datetime.now(AST).date() - timedelta(days=1)
    _seed_confirmed_sale(session, tenant, stylist, target_date)
    gateway = MockWhatsAppAdapter()

    result = send_daily_close_to_owners(target_date, session, gateway=gateway)
    session.commit()

    assert str(tenant.id) in result["sent"]
    sent = [msg for msg in gateway.sent_messages if msg.to_phone == owner.phone_e164]
    assert len(sent) == 1
    entries = TransactionRepository(session).list_confirmed_for_date(tenant.id, target_date)
    summary = summarize_daily_close(target_date, entries)
    expected = format_daily_close_message(summary, {stylist.id: stylist.full_name})
    assert sent[0].text == expected
    assert "1,500.00" in sent[0].text


def test_admin_usage_requires_key_and_returns_counts_and_cost(
    session: Session, make_tenant: Callable[..., Tenant]
) -> None:
    tenant = make_tenant(utility_quota=9, marketing_quota=4)
    logs = WaMessageLogRepository(session)
    for _ in range(2):
        logs.record_message(tenant.id, f"wamid.svc.{uuid4()}", "OUTBOUND", "SERVICE",
                            Decimal("0.0000"), "+18095550100")
    for _ in range(3):
        logs.record_message(tenant.id, f"wamid.utl.{uuid4()}", "OUTBOUND", "UTILITY",
                            Decimal("0.0113"), "+18095550100")
    logs.record_message(tenant.id, f"wamid.mkt.{uuid4()}", "OUTBOUND", "MARKETING",
                        Decimal("0.0740"), "+18095550100")
    session.commit()
    now = datetime.now(UTC)
    url = f"/admin/tenants/{tenant.id}/usage?year={now.year}&month={now.month}"
    client = TestClient(app)
    settings = get_settings()
    original = settings.admin_api_key
    settings.admin_api_key = "admin-secret-test"
    try:
        missing = client.get(url)
        wrong = client.get(url, headers={"X-Admin-Api-Key": "otra"})
        ok = client.get(url, headers={"X-Admin-Api-Key": "admin-secret-test"})
    finally:
        settings.admin_api_key = original

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert ok.status_code == 200
    body = ok.json()
    assert body["counts"] == {"SERVICE": 2, "UTILITY": 3, "MARKETING": 1}
    assert body["quotas"] == {"utility": 9, "marketing": 4}
    assert body["estimated_cost_usd"] == "0.1079"
    assert isinstance(body["estimated_cost_usd"], str)
