"""Repositorios base con aislamiento multi-tenant obligatorio."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.orm import Session

from salon_agente.domain.commissions import ZERO
from salon_agente.domain.ledger import LedgerEntry
from salon_agente.domain.models import (
    Appointment,
    AppointmentStatus,
    Commission,
    PaymentMethod,
    PaymentSplit,
    ProductSource,
    Service,
    Staff,
    StaffRole,
    Tenant,
    Transaction,
    TransactionStatus,
    WaCategory,
    WaMessageLog,
)

AST = timezone(timedelta(hours=-4), "AST")
RATE_QUANTUM = Decimal("0.0001")

TENANT_COLUMNS = (
    "id, name, phone_number_id, owner_phone_e164, monthly_wa_utility_quota, "
    "monthly_wa_marketing_quota, is_active, created_at"
)


def _map_tenant(row: RowMapping) -> Tenant:
    return Tenant(
        id=row["id"],
        name=row["name"],
        phone_number_id=row["phone_number_id"],
        owner_phone_e164=row["owner_phone_e164"],
        monthly_wa_utility_quota=row["monthly_wa_utility_quota"],
        monthly_wa_marketing_quota=row["monthly_wa_marketing_quota"],
        is_active=row["is_active"],
        created_at=row["created_at"],
    )


def _map_staff(row: RowMapping) -> Staff:
    return Staff(
        id=row["id"],
        tenant_id=row["tenant_id"],
        full_name=row["full_name"],
        phone_e164=row["phone_e164"],
        role=StaffRole(row["role"]),
        is_active=row["is_active"],
        created_at=row["created_at"],
    )


def _map_service(row: RowMapping) -> Service:
    return Service(
        id=row["id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        description=row["description"],
        price_min=Decimal(row["price_min"]),
        price_max=Decimal(row["price_max"]),
        is_chemical=row["is_chemical"],
        commission_rate_salon_product=Decimal(row["commission_rate_salon_product"]),
        commission_rate_stylist_product=Decimal(row["commission_rate_stylist_product"]),
        is_active=row["is_active"],
        created_at=row["created_at"],
    )


def _map_appointment(row: RowMapping) -> Appointment:
    return Appointment(
        id=row["id"],
        tenant_id=row["tenant_id"],
        staff_id=row["staff_id"],
        service_id=row["service_id"],
        client_name=row["client_name"],
        client_phone_e164=row["client_phone_e164"],
        starts_at=row["starts_at"],
        ends_at=row["ends_at"],
        status=AppointmentStatus(row["status"]),
        notes=row["notes"],
        created_at=row["created_at"],
    )


def _map_transaction(row: RowMapping) -> Transaction:
    return Transaction(
        id=row["id"],
        tenant_id=row["tenant_id"],
        staff_id=row["staff_id"],
        appointment_id=row["appointment_id"],
        client_name=row["client_name"],
        description=row["description"],
        total_amount=Decimal(row["total_amount"]),
        status=TransactionStatus(row["status"]),
        product_source=ProductSource(row["product_source"]),
        created_at=row["created_at"],
    )


def _map_payment_split(row: RowMapping) -> PaymentSplit:
    return PaymentSplit(
        id=row["id"],
        tenant_id=row["tenant_id"],
        transaction_id=row["transaction_id"],
        method=PaymentMethod(row["method"]),
        amount=Decimal(row["amount"]),
        reference=row["reference"],
        created_at=row["created_at"],
    )


def _map_commission(row: RowMapping) -> Commission:
    return Commission(
        id=row["id"],
        tenant_id=row["tenant_id"],
        transaction_id=row["transaction_id"],
        staff_id=row["staff_id"],
        base_amount=Decimal(row["base_amount"]),
        rate=Decimal(row["rate"]),
        amount=Decimal(row["amount"]),
        created_at=row["created_at"],
    )


class TenantRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, tenant: Tenant) -> Tenant:
        row = self._session.execute(
            text(
                "INSERT INTO tenants (id, name, phone_number_id, owner_phone_e164, "
                "monthly_wa_utility_quota, monthly_wa_marketing_quota, is_active, created_at) "
                "VALUES (:id, :name, :phone_number_id, :owner_phone_e164, "
                ":monthly_wa_utility_quota, :monthly_wa_marketing_quota, :is_active, :created_at) "
                f"RETURNING {TENANT_COLUMNS}"
            ),
            _tenant_params(tenant),
        ).mappings().one()
        return _map_tenant(row)

    def get_by_id(self, tenant_id: UUID) -> Tenant | None:
        row = self._session.execute(
            text(f"SELECT {TENANT_COLUMNS} FROM tenants WHERE id = :tenant_id"),
            {"tenant_id": tenant_id},
        ).mappings().first()
        return _map_tenant(row) if row else None

    def get_by_phone_number_id(self, phone_number_id: str) -> Tenant | None:
        row = self._session.execute(
            text(f"SELECT {TENANT_COLUMNS} FROM tenants WHERE phone_number_id = :phone_number_id"),
            {"phone_number_id": phone_number_id},
        ).mappings().first()
        return _map_tenant(row) if row else None

    def list_active(self) -> list[Tenant]:
        rows = self._session.execute(
            text(
                f"SELECT {TENANT_COLUMNS} FROM tenants WHERE is_active = TRUE "
                "ORDER BY created_at, id"
            )
        ).mappings().all()
        return [_map_tenant(row) for row in rows]


def _tenant_params(tenant: Tenant) -> dict[str, Any]:
    return {
        "id": tenant.id,
        "name": tenant.name,
        "phone_number_id": tenant.phone_number_id,
        "owner_phone_e164": tenant.owner_phone_e164,
        "monthly_wa_utility_quota": tenant.monthly_wa_utility_quota,
        "monthly_wa_marketing_quota": tenant.monthly_wa_marketing_quota,
        "is_active": tenant.is_active,
        "created_at": tenant.created_at,
    }


class StaffRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, staff: Staff) -> Staff:
        row = self._session.execute(
            text(
                "INSERT INTO staff (id, tenant_id, full_name, phone_e164, role, is_active, "
                "created_at) VALUES (:id, :tenant_id, :full_name, :phone_e164, :role, "
                ":is_active, :created_at) RETURNING *"
            ),
            {
                "id": staff.id,
                "tenant_id": staff.tenant_id,
                "full_name": staff.full_name,
                "phone_e164": staff.phone_e164,
                "role": staff.role.value,
                "is_active": staff.is_active,
                "created_at": staff.created_at,
            },
        ).mappings().one()
        return _map_staff(row)

    def get_by_phone(self, tenant_id: UUID, phone_e164: str) -> Staff | None:
        row = self._session.execute(
            text(
                "SELECT * FROM staff WHERE tenant_id = :tenant_id AND phone_e164 = :phone_e164"
            ),
            {"tenant_id": tenant_id, "phone_e164": phone_e164},
        ).mappings().first()
        return _map_staff(row) if row else None

    def list_active(self, tenant_id: UUID) -> list[Staff]:
        rows = self._session.execute(
            text(
                "SELECT * FROM staff WHERE tenant_id = :tenant_id AND is_active = TRUE "
                "ORDER BY full_name, id"
            ),
            {"tenant_id": tenant_id},
        ).mappings().all()
        return [_map_staff(row) for row in rows]

    def get_owner(self, tenant_id: UUID) -> Staff | None:
        row = self._session.execute(
            text(
                "SELECT * FROM staff WHERE tenant_id = :tenant_id AND role = 'OWNER' "
                "AND is_active = TRUE ORDER BY created_at, id LIMIT 1"
            ),
            {"tenant_id": tenant_id},
        ).mappings().first()
        return _map_staff(row) if row else None


class ServiceRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, service: Service) -> Service:
        row = self._session.execute(
            text(
                "INSERT INTO services (id, tenant_id, name, description, price_min, price_max, "
                "is_chemical, commission_rate_salon_product, commission_rate_stylist_product, "
                "is_active, created_at) VALUES (:id, :tenant_id, :name, :description, "
                ":price_min, :price_max, :is_chemical, :rate_salon, :rate_stylist, "
                ":is_active, :created_at) RETURNING *"
            ),
            {
                "id": service.id,
                "tenant_id": service.tenant_id,
                "name": service.name,
                "description": service.description,
                "price_min": service.price_min,
                "price_max": service.price_max,
                "is_chemical": service.is_chemical,
                "rate_salon": service.commission_rate_salon_product,
                "rate_stylist": service.commission_rate_stylist_product,
                "is_active": service.is_active,
                "created_at": service.created_at,
            },
        ).mappings().one()
        return _map_service(row)

    def list_active(self, tenant_id: UUID) -> list[Service]:
        rows = self._session.execute(
            text(
                "SELECT * FROM services WHERE tenant_id = :tenant_id AND is_active = TRUE "
                "ORDER BY name"
            ),
            {"tenant_id": tenant_id},
        ).mappings().all()
        return [_map_service(row) for row in rows]


class AppointmentRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, appointment: Appointment) -> Appointment:
        row = self._session.execute(
            text(
                "INSERT INTO appointments (id, tenant_id, staff_id, service_id, client_name, "
                "client_phone_e164, starts_at, ends_at, status, notes, created_at) VALUES "
                "(:id, :tenant_id, :staff_id, :service_id, :client_name, :client_phone_e164, "
                ":starts_at, :ends_at, :status, :notes, :created_at) RETURNING *"
            ),
            {
                "id": appointment.id,
                "tenant_id": appointment.tenant_id,
                "staff_id": appointment.staff_id,
                "service_id": appointment.service_id,
                "client_name": appointment.client_name,
                "client_phone_e164": appointment.client_phone_e164,
                "starts_at": appointment.starts_at,
                "ends_at": appointment.ends_at,
                "status": appointment.status.value,
                "notes": appointment.notes,
                "created_at": appointment.created_at,
            },
        ).mappings().one()
        return _map_appointment(row)

    def list_in_range(
        self, tenant_id: UUID, staff_id: UUID, range_start: datetime, range_end: datetime
    ) -> list[Appointment]:
        rows = self._session.execute(
            text(
                "SELECT * FROM appointments WHERE tenant_id = :tenant_id "
                "AND staff_id = :staff_id AND starts_at >= :range_start "
                "AND starts_at < :range_end ORDER BY starts_at"
            ),
            {
                "tenant_id": tenant_id,
                "staff_id": staff_id,
                "range_start": range_start,
                "range_end": range_end,
            },
        ).mappings().all()
        return [_map_appointment(row) for row in rows]

    def list_confirmed_in_range(
        self, tenant_id: UUID, range_start: datetime, range_end: datetime
    ) -> list[Appointment]:
        rows = self._session.execute(
            text(
                "SELECT * FROM appointments WHERE tenant_id = :tenant_id "
                "AND status = 'CONFIRMED' AND starts_at >= :range_start "
                "AND starts_at <= :range_end ORDER BY starts_at, id"
            ),
            {
                "tenant_id": tenant_id,
                "range_start": range_start,
                "range_end": range_end,
            },
        ).mappings().all()
        return [_map_appointment(row) for row in rows]

    def list_overlapping(
        self, tenant_id: UUID, staff_id: UUID, starts_at: datetime, ends_at: datetime
    ) -> list[Appointment]:
        rows = self._session.execute(
            text(
                "SELECT * FROM appointments WHERE tenant_id = :tenant_id "
                "AND staff_id = :staff_id AND status IN ('PENDING', 'CONFIRMED') "
                "AND starts_at < :ends_at AND ends_at > :starts_at ORDER BY starts_at"
            ),
            {
                "tenant_id": tenant_id,
                "staff_id": staff_id,
                "starts_at": starts_at,
                "ends_at": ends_at,
            },
        ).mappings().all()
        return [_map_appointment(row) for row in rows]


class TransactionRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create_with_splits(
        self, transaction: Transaction, splits: list[PaymentSplit]
    ) -> tuple[Transaction, list[PaymentSplit]]:
        if any(split.tenant_id != transaction.tenant_id for split in splits):
            raise ValueError("Todos los payment_splits deben pertenecer al mismo tenant")
        self._session.execute(
            text(
                "INSERT INTO transactions (id, tenant_id, staff_id, appointment_id, client_name, "
                "description, total_amount, status, product_source, created_at) VALUES "
                "(:id, :tenant_id, :staff_id, :appointment_id, :client_name, :description, "
                ":total_amount, :status, :product_source, :created_at)"
            ),
            {
                "id": transaction.id,
                "tenant_id": transaction.tenant_id,
                "staff_id": transaction.staff_id,
                "appointment_id": transaction.appointment_id,
                "client_name": transaction.client_name,
                "description": transaction.description,
                "total_amount": transaction.total_amount,
                "status": transaction.status.value,
                "product_source": transaction.product_source.value,
                "created_at": transaction.created_at,
            },
        )
        for split in splits:
            self._session.execute(
                text(
                    "INSERT INTO payment_splits (id, tenant_id, transaction_id, method, amount, "
                    "reference, created_at) VALUES (:id, :tenant_id, :transaction_id, :method, "
                    ":amount, :reference, :created_at)"
                ),
                {
                    "id": split.id,
                    "tenant_id": split.tenant_id,
                    "transaction_id": split.transaction_id,
                    "method": split.method.value,
                    "amount": split.amount,
                    "reference": split.reference,
                    "created_at": split.created_at,
                },
            )
        self._session.flush()
        return transaction, splits

    def get_with_splits(
        self, tenant_id: UUID, transaction_id: UUID
    ) -> tuple[Transaction, list[PaymentSplit]] | None:
        tx_row = self._session.execute(
            text(
                "SELECT * FROM transactions WHERE tenant_id = :tenant_id AND id = :transaction_id"
            ),
            {"tenant_id": tenant_id, "transaction_id": transaction_id},
        ).mappings().first()
        if tx_row is None:
            return None
        split_rows = self._session.execute(
            text(
                "SELECT * FROM payment_splits WHERE tenant_id = :tenant_id "
                "AND transaction_id = :transaction_id ORDER BY created_at"
            ),
            {"tenant_id": tenant_id, "transaction_id": transaction_id},
        ).mappings().all()
        return _map_transaction(tx_row), [_map_payment_split(row) for row in split_rows]

    def get_latest_pending_for_staff(
        self, tenant_id: UUID, staff_id: UUID
    ) -> Transaction | None:
        row = self._session.execute(
            text(
                "SELECT * FROM transactions WHERE tenant_id = :tenant_id "
                "AND staff_id = :staff_id AND status = 'PENDING_CONFIRM' "
                "ORDER BY created_at DESC, id DESC LIMIT 1"
            ),
            {"tenant_id": tenant_id, "staff_id": staff_id},
        ).mappings().first()
        return _map_transaction(row) if row else None

    def confirm_transaction(
        self,
        tenant_id: UUID,
        transaction_id: UUID,
        commission_amount: Decimal,
        staff_id: UUID,
        *,
        rate: Decimal | None = None,
    ) -> tuple[Transaction, Commission]:
        if not isinstance(commission_amount, Decimal):
            raise ValueError("commission_amount debe ser Decimal")
        with self._session.begin_nested():
            tx_row = self._session.execute(
                text(
                    "UPDATE transactions SET status = 'CONFIRMED', updated_at = now() "
                    "WHERE tenant_id = :tenant_id AND id = :transaction_id "
                    "AND status = 'PENDING_CONFIRM' RETURNING *"
                ),
                {"tenant_id": tenant_id, "transaction_id": transaction_id},
            ).mappings().first()
            if tx_row is None:
                raise ValueError("Transacción pendiente no encontrada para confirmar")
            transaction = _map_transaction(tx_row)
            resolved_rate = _resolve_commission_rate(
                transaction.total_amount, commission_amount, rate
            )
            commission_row = self._session.execute(
                text(
                    "INSERT INTO commissions (tenant_id, transaction_id, staff_id, "
                    "base_amount, rate, amount) VALUES (:tenant_id, :transaction_id, "
                    ":staff_id, :base_amount, :rate, :amount) RETURNING *"
                ),
                {
                    "tenant_id": tenant_id,
                    "transaction_id": transaction_id,
                    "staff_id": staff_id,
                    "base_amount": transaction.total_amount,
                    "rate": resolved_rate,
                    "amount": commission_amount,
                },
            ).mappings().one()
            commission = _map_commission(commission_row)
        return transaction, commission

    def void_transaction(self, tenant_id: UUID, transaction_id: UUID) -> Transaction:
        row = self._session.execute(
            text(
                "UPDATE transactions SET status = 'VOIDED', updated_at = now() "
                "WHERE tenant_id = :tenant_id AND id = :transaction_id "
                "AND status = 'PENDING_CONFIRM' RETURNING *"
            ),
            {"tenant_id": tenant_id, "transaction_id": transaction_id},
        ).mappings().first()
        if row is None:
            raise ValueError("Transacción pendiente no encontrada para anular")
        self._session.flush()
        return _map_transaction(row)

    def list_confirmed_for_date(
        self, tenant_id: UUID, target_date: date | datetime
    ) -> list[LedgerEntry]:
        day = target_date.date() if isinstance(target_date, datetime) else target_date
        start = datetime.combine(day, time(0, 0), tzinfo=AST).astimezone(UTC)
        end = start + timedelta(days=1)
        tx_rows = self._session.execute(
            text(
                "SELECT * FROM transactions WHERE tenant_id = :tenant_id "
                "AND status = 'CONFIRMED' AND created_at >= :start AND created_at < :end "
                "ORDER BY created_at, id"
            ),
            {"tenant_id": tenant_id, "start": start, "end": end},
        ).mappings().all()
        entries: list[LedgerEntry] = []
        for tx_row in tx_rows:
            transaction = _map_transaction(tx_row)
            split_rows = self._session.execute(
                text(
                    "SELECT * FROM payment_splits WHERE tenant_id = :tenant_id "
                    "AND transaction_id = :transaction_id ORDER BY created_at, id"
                ),
                {"tenant_id": tenant_id, "transaction_id": transaction.id},
            ).mappings().all()
            commission_rows = self._session.execute(
                text(
                    "SELECT * FROM commissions WHERE tenant_id = :tenant_id "
                    "AND transaction_id = :transaction_id ORDER BY created_at, id"
                ),
                {"tenant_id": tenant_id, "transaction_id": transaction.id},
            ).mappings().all()
            entries.append(
                LedgerEntry(
                    transaction=transaction,
                    splits=tuple(_map_payment_split(row) for row in split_rows),
                    commissions=tuple(_map_commission(row) for row in commission_rows),
                )
            )
        return entries


def _resolve_commission_rate(
    base_amount: Decimal, commission_amount: Decimal, rate: Decimal | None
) -> Decimal:
    if rate is not None:
        return Decimal(rate)
    if base_amount == ZERO:
        return Decimal("0.0000")
    return (commission_amount / base_amount).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)


def _map_wa_message_log(row: RowMapping) -> WaMessageLog:
    return WaMessageLog(
        id=row["id"],
        tenant_id=row["tenant_id"],
        meta_message_id=row["meta_message_id"],
        direction=row["direction"],
        recipient_phone_e164=row["recipient_phone_e164"],
        category=WaCategory(row["category"]),
        status=row["status"],
        estimated_cost_usd=Decimal(row["estimated_cost_usd"]),
        created_at=row["created_at"],
    )


class WaMessageLogRepository:
    """Persistencia de mensajes de WhatsApp con aislamiento por tenant."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def exists_by_meta_id(self, tenant_id: UUID, meta_message_id: str) -> bool:
        row = self._session.execute(
            text(
                "SELECT 1 FROM wa_message_log WHERE tenant_id = :tenant_id "
                "AND meta_message_id = :meta_message_id LIMIT 1"
            ),
            {"tenant_id": tenant_id, "meta_message_id": meta_message_id},
        ).first()
        return row is not None

    def record_message(
        self,
        tenant_id: UUID,
        meta_message_id: str,
        direction: str,
        category: str,
        estimated_cost_usd: Decimal,
        recipient_phone_e164: str | None = None,
        status: str | None = None,
    ) -> WaMessageLog:
        if not isinstance(estimated_cost_usd, Decimal):
            raise TypeError("estimated_cost_usd debe ser Decimal")
        normalized_category = WaCategory(category)
        row = self._session.execute(
            text(
                "INSERT INTO wa_message_log (tenant_id, meta_message_id, direction, "
                "recipient_phone_e164, category, status, estimated_cost_usd) VALUES "
                "(:tenant_id, :meta_message_id, :direction, :recipient_phone_e164, "
                ":category, :status, :estimated_cost_usd) RETURNING *"
            ),
            {
                "tenant_id": tenant_id,
                "meta_message_id": meta_message_id,
                "direction": direction,
                "recipient_phone_e164": recipient_phone_e164,
                "category": normalized_category.value,
                "status": status,
                "estimated_cost_usd": estimated_cost_usd,
            },
        ).mappings().one()
        return _map_wa_message_log(row)

    def count_monthly_outbound(
        self, tenant_id: UUID, category: str, year: int, month: int
    ) -> int:
        normalized_category = WaCategory(category)
        start = datetime(year, month, 1, tzinfo=UTC)
        next_year = year + 1 if month == 12 else year
        next_month = 1 if month == 12 else month + 1
        end = datetime(next_year, next_month, 1, tzinfo=UTC)
        total = self._session.execute(
            text(
                "SELECT COUNT(*) FROM wa_message_log WHERE tenant_id = :tenant_id "
                "AND direction = 'OUTBOUND' AND category = :category "
                "AND created_at >= :start AND created_at < :end"
            ),
            {
                "tenant_id": tenant_id,
                "category": normalized_category.value,
                "start": start,
                "end": end,
            },
        ).scalar_one()
        return int(total)

    def counts_monthly_outbound(
        self, tenant_id: UUID, year: int, month: int
    ) -> dict[str, int]:
        start, end = _month_bounds(year, month)
        rows = self._session.execute(
            text(
                "SELECT category, COUNT(*) AS total FROM wa_message_log "
                "WHERE tenant_id = :tenant_id AND direction = 'OUTBOUND' "
                "AND created_at >= :start AND created_at < :end GROUP BY category"
            ),
            {"tenant_id": tenant_id, "start": start, "end": end},
        ).mappings().all()
        counts = {category.value: 0 for category in WaCategory}
        for row in rows:
            counts[row["category"]] = int(row["total"])
        return counts

    def total_monthly_cost_usd(self, tenant_id: UUID, year: int, month: int) -> Decimal:
        start, end = _month_bounds(year, month)
        total = self._session.execute(
            text(
                "SELECT COALESCE(SUM(estimated_cost_usd), 0) FROM wa_message_log "
                "WHERE tenant_id = :tenant_id AND direction = 'OUTBOUND' "
                "AND created_at >= :start AND created_at < :end"
            ),
            {"tenant_id": tenant_id, "start": start, "end": end},
        ).scalar_one()
        return Decimal(total).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)

    def has_inbound_from_phone_since(
        self, tenant_id: UUID, phone_e164: str, since: datetime
    ) -> bool:
        row = self._session.execute(
            text(
                "SELECT 1 FROM wa_message_log WHERE tenant_id = :tenant_id "
                "AND direction = 'INBOUND' AND recipient_phone_e164 = :phone "
                "AND created_at >= :since LIMIT 1"
            ),
            {"tenant_id": tenant_id, "phone": phone_e164, "since": since},
        ).first()
        return row is not None


def _month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    start = datetime(year, month, 1, tzinfo=UTC)
    next_year = year + 1 if month == 12 else year
    next_month = 1 if month == 12 else month + 1
    return start, datetime(next_year, next_month, 1, tzinfo=UTC)
