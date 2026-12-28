"""Entidades y value objects puros del dominio de SalónAgente RD."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid() -> UUID:
    return uuid4()


class StaffRole(StrEnum):
    OWNER = "OWNER"
    STYLIST = "STYLIST"


class AppointmentStatus(StrEnum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    NO_SHOW = "NO_SHOW"


class TransactionStatus(StrEnum):
    PENDING_CONFIRM = "PENDING_CONFIRM"
    CONFIRMED = "CONFIRMED"
    VOIDED = "VOIDED"


class ProductSource(StrEnum):
    SALON = "SALON"
    STYLIST = "STYLIST"


class PaymentMethod(StrEnum):
    CASH = "CASH"
    TRANSFER_BANRESERVAS = "TRANSFER_BANRESERVAS"
    TRANSFER_POPULAR = "TRANSFER_POPULAR"
    TRANSFER_BHD = "TRANSFER_BHD"
    CARD = "CARD"
    CREDIT_FIADO = "CREDIT_FIADO"


class WaCategory(StrEnum):
    SERVICE = "SERVICE"
    UTILITY = "UTILITY"
    MARKETING = "MARKETING"


@dataclass(frozen=True, slots=True)
class Tenant:
    name: str
    phone_number_id: str
    id: UUID = field(default_factory=_uuid)
    owner_phone_e164: str | None = None
    monthly_wa_utility_quota: int = 250
    monthly_wa_marketing_quota: int = 15
    is_active: bool = True
    created_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class Staff:
    tenant_id: UUID
    full_name: str
    phone_e164: str
    role: StaffRole = StaffRole.STYLIST
    id: UUID = field(default_factory=_uuid)
    is_active: bool = True
    created_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class Service:
    tenant_id: UUID
    name: str
    price_min: Decimal
    price_max: Decimal
    id: UUID = field(default_factory=_uuid)
    description: str | None = None
    is_chemical: bool = False
    commission_rate_salon_product: Decimal = Decimal("0.5000")
    commission_rate_stylist_product: Decimal = Decimal("0.6000")
    is_active: bool = True
    created_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class Appointment:
    tenant_id: UUID
    staff_id: UUID
    starts_at: datetime
    ends_at: datetime
    id: UUID = field(default_factory=_uuid)
    service_id: UUID | None = None
    client_name: str | None = None
    client_phone_e164: str | None = None
    status: AppointmentStatus = AppointmentStatus.PENDING
    notes: str | None = None
    created_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class Transaction:
    tenant_id: UUID
    total_amount: Decimal
    id: UUID = field(default_factory=_uuid)
    staff_id: UUID | None = None
    appointment_id: UUID | None = None
    client_name: str | None = None
    description: str | None = None
    status: TransactionStatus = TransactionStatus.PENDING_CONFIRM
    product_source: ProductSource = ProductSource.SALON
    created_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class PaymentSplit:
    tenant_id: UUID
    transaction_id: UUID
    method: PaymentMethod
    amount: Decimal
    id: UUID = field(default_factory=_uuid)
    reference: str | None = None
    created_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class Commission:
    tenant_id: UUID
    transaction_id: UUID
    staff_id: UUID
    base_amount: Decimal
    rate: Decimal
    amount: Decimal
    id: UUID = field(default_factory=_uuid)
    created_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class WaMessageLog:
    tenant_id: UUID
    meta_message_id: str
    category: WaCategory
    id: UUID = field(default_factory=_uuid)
    direction: str = "OUTBOUND"
    recipient_phone_e164: str | None = None
    status: str | None = None
    estimated_cost_usd: Decimal = Decimal("0.0000")
    created_at: datetime = field(default_factory=_now)
