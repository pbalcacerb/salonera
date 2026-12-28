"""Cálculo determinístico de comisiones con dinero en Decimal."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0")
ONE = Decimal("1")


def _require_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} debe ser Decimal, no {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} debe ser un número finito")
    return value


def calculate_commission(total_amount: Decimal, rate: Decimal) -> Decimal:
    """Calcula comisión = monto * tasa, redondeada a centavos con ROUND_HALF_UP."""
    amount = _require_decimal(total_amount, "total_amount")
    commission_rate = _require_decimal(rate, "rate")
    if amount < ZERO:
        raise ValueError("total_amount no puede ser negativo")
    if commission_rate < ZERO or commission_rate > ONE:
        raise ValueError("rate debe estar entre 0 y 1")
    try:
        result = (amount * commission_rate).quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("Cálculo de comisión inválido") from exc
    return result
