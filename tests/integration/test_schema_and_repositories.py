"""Pruebas de integración contra PostgreSQL 17 real (Docker localhost:5433)."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from psycopg.errors import ExclusionViolation
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from salon_agente.domain.models import (
    Appointment,
    PaymentMethod,
    PaymentSplit,
    Service,
    Staff,
    StaffRole,
    Tenant,
    Transaction,
)
from salon_agente.infrastructure.db.connection import get_engine
from salon_agente.infrastructure.db.migrate import (
    MIGRATIONS_DIR,
    apply_pending_migrations,
    list_migration_files,
)
from salon_agente.infrastructure.db.repositories import (
    AppointmentRepository,
    ServiceRepository,
    StaffRepository,
    TenantRepository,
    TransactionRepository,
)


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
def make_tenant(session: Session, engine: Engine) -> Iterator[Callable[[str], Tenant]]:
    created: list[UUID] = []

    def _create(name: str) -> Tenant:
        tenant = TenantRepository(session).create(
            Tenant(name=name, phone_number_id=f"pnid-{uuid4()}")
        )
        session.commit()
        created.append(tenant.id)
        return tenant

    yield _create

    with engine.begin() as conn:
        for tenant_id in created:
            conn.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant_id})


def _seed_staff(session: Session, tenant_id: UUID, phone: str = "+18095550001") -> Staff:
    staff = StaffRepository(session).create(
        Staff(
            tenant_id=tenant_id,
            full_name="Yolanda Pérez",
            phone_e164=phone,
            role=StaffRole.STYLIST,
        )
    )
    session.commit()
    return staff


def _seed_service(session: Session, tenant_id: UUID, name: str = "Alisado") -> Service:
    service = ServiceRepository(session).create(
        Service(
            tenant_id=tenant_id,
            name=name,
            price_min=Decimal("1500.00"),
            price_max=Decimal("2500.00"),
            is_chemical=True,
        )
    )
    session.commit()
    return service


def test_migrations_are_idempotent(engine: Engine) -> None:
    assert apply_pending_migrations(engine) == []

    with engine.connect() as conn:
        versions = conn.execute(
            text("SELECT version FROM schema_migrations ORDER BY version")
        ).scalars().all()
        tables = conn.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            )
        ).scalars().all()

    expected_versions = [path.name for path in list_migration_files(MIGRATIONS_DIR)]
    assert versions == expected_versions
    expected_tables = {
        "tenants",
        "staff",
        "services",
        "appointments",
        "transactions",
        "payment_splits",
        "commissions",
        "wa_message_log",
        "schema_migrations",
    }
    assert expected_tables.issubset(set(tables))


def test_tenant_defaults_and_lookup(session: Session, make_tenant: Callable[[str], Tenant]) -> None:
    tenant = make_tenant("Salón A")
    repo = TenantRepository(session)

    loaded_by_id = repo.get_by_id(tenant.id)
    loaded_by_phone = repo.get_by_phone_number_id(tenant.phone_number_id)

    assert loaded_by_id is not None
    assert loaded_by_id.monthly_wa_utility_quota == 250
    assert loaded_by_id.monthly_wa_marketing_quota == 15
    assert loaded_by_phone == loaded_by_id


def test_strict_multi_tenant_isolation(
    session: Session, make_tenant: Callable[[str], Tenant]
) -> None:
    salon_a = make_tenant("Salón A")
    salon_b = make_tenant("Salón B")
    staff_a = _seed_staff(session, salon_a.id, "+18095551001")
    service_a = _seed_service(session, salon_a.id, "Alisado A")
    _seed_service(session, salon_b.id, "Alisado B")

    start = datetime(2027, 1, 10, 14, 0, tzinfo=UTC)
    AppointmentRepository(session).create(
        Appointment(
            tenant_id=salon_a.id,
            staff_id=staff_a.id,
            service_id=service_a.id,
            starts_at=start,
            ends_at=start + timedelta(hours=1),
        )
    )
    tx_repo = TransactionRepository(session)
    tx_a = Transaction(
        tenant_id=salon_a.id, staff_id=staff_a.id, total_amount=Decimal("2000.00")
    )
    tx_repo.create_with_splits(
        tx_a,
        [
            PaymentSplit(
                tenant_id=salon_a.id,
                transaction_id=tx_a.id,
                method=PaymentMethod.CASH,
                amount=Decimal("2000.00"),
            )
        ],
    )
    session.commit()

    assert StaffRepository(session).get_by_phone(salon_b.id, "+18095551001") is None
    assert StaffRepository(session).get_by_phone(salon_a.id, "+18095551001") is not None

    services_b = ServiceRepository(session).list_active(salon_b.id)
    assert [service.name for service in services_b] == ["Alisado B"]

    appointments_b = AppointmentRepository(session).list_in_range(
        salon_b.id, staff_a.id, start - timedelta(hours=1), start + timedelta(hours=2)
    )
    assert appointments_b == []
    appointments_a = AppointmentRepository(session).list_in_range(
        salon_a.id, staff_a.id, start - timedelta(hours=1), start + timedelta(hours=2)
    )
    assert len(appointments_a) == 1
    assert appointments_a[0].tenant_id == salon_a.id
    assert appointments_a[0].staff_id == staff_a.id

    assert tx_repo.get_with_splits(salon_b.id, tx_a.id) is None
    assert tx_repo.get_with_splits(salon_a.id, tx_a.id) is not None


def test_prevents_overlapping_appointments_but_allows_contiguous_and_other_stylist(
    session: Session, make_tenant: Callable[[str], Tenant]
) -> None:
    salon = make_tenant("Salón Reservas")
    staff = _seed_staff(session, salon.id, "+18095552001")
    other_staff = _seed_staff(session, salon.id, "+18095552002")
    repo = AppointmentRepository(session)
    start = datetime(2027, 2, 1, 15, 0, tzinfo=UTC)

    repo.create(
        Appointment(
            tenant_id=salon.id,
            staff_id=staff.id,
            starts_at=start,
            ends_at=start + timedelta(hours=1),
        )
    )
    session.commit()

    overlapping = Appointment(
        tenant_id=salon.id,
        staff_id=staff.id,
        starts_at=start + timedelta(minutes=30),
        ends_at=start + timedelta(hours=2),
    )
    with pytest.raises(IntegrityError) as exc_info:
        repo.create(overlapping)
        session.commit()
    assert isinstance(exc_info.value.orig, ExclusionViolation)
    session.rollback()

    contiguous = repo.create(
        Appointment(
            tenant_id=salon.id,
            staff_id=staff.id,
            starts_at=start + timedelta(hours=1),
            ends_at=start + timedelta(hours=2),
        )
    )
    other = repo.create(
        Appointment(
            tenant_id=salon.id,
            staff_id=other_staff.id,
            starts_at=start,
            ends_at=start + timedelta(hours=1),
        )
    )
    session.commit()

    assert contiguous.id != other.id
    assert len(repo.list_in_range(salon.id, staff.id, start, start + timedelta(hours=3))) == 2
    assert (
        len(repo.list_in_range(salon.id, other_staff.id, start, start + timedelta(hours=3)))
        == 1
    )


def test_transaction_with_mixed_payment_splits_roundtrip(
    session: Session, make_tenant: Callable[[str], Tenant]
) -> None:
    salon = make_tenant("Salón Caja")
    staff = _seed_staff(session, salon.id, "+18095553001")
    repo = TransactionRepository(session)
    tx = Transaction(
        tenant_id=salon.id,
        staff_id=staff.id,
        client_name="María",
        description="Alisado + tratamiento",
        total_amount=Decimal("2000.00"),
    )
    splits = [
        PaymentSplit(
            tenant_id=salon.id,
            transaction_id=tx.id,
            method=PaymentMethod.TRANSFER_BHD,
            amount=Decimal("1500.00"),
            reference="BHD-REF-001",
        ),
        PaymentSplit(
            tenant_id=salon.id,
            transaction_id=tx.id,
            method=PaymentMethod.CASH,
            amount=Decimal("500.00"),
        ),
    ]
    repo.create_with_splits(tx, splits)
    session.commit()

    loaded = repo.get_with_splits(salon.id, tx.id)
    assert loaded is not None
    loaded_tx, loaded_splits = loaded
    assert loaded_tx.total_amount == Decimal("2000.00")
    assert isinstance(loaded_tx.total_amount, Decimal)
    assert sum(split.amount for split in loaded_splits) == Decimal("2000.00")
    assert {split.method for split in loaded_splits} == {
        PaymentMethod.TRANSFER_BHD,
        PaymentMethod.CASH,
    }
