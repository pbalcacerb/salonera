"""Reglas de dominio para validación de pagos y cierre diario de caja."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from salon_agente.domain.models import (
    Commission,
    PaymentMethod,
    PaymentSplit,
    Transaction,
)

ZERO = Decimal("0.00")

METHOD_LABELS: dict[PaymentMethod, str] = {
    PaymentMethod.CASH: "Efectivo",
    PaymentMethod.TRANSFER_BANRESERVAS: "Transferencia Banreservas",
    PaymentMethod.TRANSFER_POPULAR: "Transferencia Popular",
    PaymentMethod.TRANSFER_BHD: "Transferencia BHD",
    PaymentMethod.CARD: "Tarjeta",
    PaymentMethod.CREDIT_FIADO: "Fiado",
}


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """Transacción confirmada junto a sus splits y comisiones persistidas."""

    transaction: Transaction
    splits: tuple[PaymentSplit, ...]
    commissions: tuple[Commission, ...]

    def __iter__(self) -> Iterator[object]:
        yield self.transaction
        yield self.splits
        yield self.commissions


@dataclass(frozen=True, slots=True)
class DailyCloseSummary:
    """Resumen inmutable del cierre diario de caja."""

    date: date
    total_sales: Decimal
    totals_by_method: dict[PaymentMethod, Decimal]
    pending_fiado_total: Decimal
    commissions_by_staff: dict[UUID, Decimal]


def _require_positive_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal) or isinstance(value, bool):
        raise ValueError(f"{name} debe ser Decimal, no {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} debe ser un número finito")
    if value <= 0:
        raise ValueError(f"{name} debe ser mayor que cero")
    return value


def validate_payment_splits(total_amount: Decimal, splits: list[PaymentSplit]) -> None:
    """Valida que los splits sean Decimal positivos y sumen exactamente el total."""
    total = _require_positive_decimal(total_amount, "total_amount")
    if not splits:
        raise ValueError("Debe existir al menos un payment_split")
    accumulated = Decimal("0")
    for split in splits:
        accumulated += _require_positive_decimal(split.amount, "split.amount")
    if accumulated != total:
        raise ValueError(
            f"Los payment_splits suman {accumulated} y no coinciden con el total {total}"
        )


def summarize_daily_close(
    target_date: date, entries: Iterable[LedgerEntry]
) -> DailyCloseSummary:
    """Agrega los movimientos confirmados del día en un DailyCloseSummary."""
    totals_by_method: dict[PaymentMethod, Decimal] = {
        method: ZERO for method in PaymentMethod
    }
    commissions_by_staff: dict[UUID, Decimal] = {}
    for entry in entries:
        for split in entry.splits:
            totals_by_method[split.method] += split.amount
        for commission in entry.commissions:
            current = commissions_by_staff.get(commission.staff_id, ZERO)
            commissions_by_staff[commission.staff_id] = current + commission.amount
    total_sales = sum(totals_by_method.values(), Decimal("0.00"))
    return DailyCloseSummary(
        date=target_date,
        total_sales=total_sales,
        totals_by_method=totals_by_method,
        pending_fiado_total=totals_by_method[PaymentMethod.CREDIT_FIADO],
        commissions_by_staff=commissions_by_staff,
    )


def _money(value: Decimal) -> str:
    return f"RD${value:,.2f}"


def format_daily_close_message(
    summary: DailyCloseSummary, staff_names: Mapping[UUID, str]
) -> str:
    """Genera el mensaje corto de WhatsApp para el cierre diario de la dueña."""
    lines = [
        f"📊 Cierre diario {summary.date.isoformat()}",
        f"Ventas totales: {_money(summary.total_sales)}",
    ]
    for method in PaymentMethod:
        amount = summary.totals_by_method.get(method, ZERO)
        if amount > 0:
            lines.append(f"- {METHOD_LABELS[method]}: {_money(amount)}")
    lines.append(f"Fiado pendiente: {_money(summary.pending_fiado_total)}")
    if summary.commissions_by_staff:
        lines.append("Comisiones por estilista:")
        ordered = sorted(
            summary.commissions_by_staff.items(),
            key=lambda item: (staff_names.get(item[0], str(item[0])), str(item[0])),
        )
        for staff_id, amount in ordered:
            name = staff_names.get(staff_id, str(staff_id))
            lines.append(f"- {name}: {_money(amount)}")
    else:
        lines.append("Comisiones por estilista: RD$0.00")
    return "\n".join(lines)
