"""Pruebas unitarias determinísticas del cálculo de comisiones."""

from decimal import Decimal

import pytest

from salon_agente.domain.commissions import calculate_commission


@pytest.mark.parametrize(
    ("total", "rate", "expected"),
    [
        ("1000.00", "0.50", "500.00"),
        ("2000.00", "0.50", "1000.00"),
        ("1500.00", "0.60", "900.00"),
        ("2000.00", "0.60", "1200.00"),
        ("0.00", "0.50", "0.00"),
        ("99.99", "0.50", "50.00"),
    ],
)
def test_calculate_commission_50_50_and_60_40(
    total: str, rate: str, expected: str
) -> None:
    result = calculate_commission(Decimal(total), Decimal(rate))
    assert result == Decimal(expected)
    assert isinstance(result, Decimal)


@pytest.mark.parametrize(
    ("total", "rate", "expected"),
    [
        ("100.01", "0.50", "50.01"),  # 50.005 -> half up
        ("33.33", "0.50", "16.67"),  # 16.665 -> half up
        ("0.05", "0.50", "0.03"),  # 0.025 -> half up
        ("10.05", "0.60", "6.03"),
        ("16.67", "0.60", "10.00"),  # 10.002 -> down
        ("33.35", "0.40", "13.34"),  # 13.34 exact
        ("33.34", "0.50", "16.67"),  # 16.67 exact
    ],
)
def test_calculate_commission_rounds_half_up_to_cents(
    total: str, rate: str, expected: str
) -> None:
    assert calculate_commission(Decimal(total), Decimal(rate)) == Decimal(expected)


def test_calculate_commission_rejects_float_inputs() -> None:
    with pytest.raises(TypeError):
        calculate_commission(100.0, Decimal("0.5"))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        calculate_commission(Decimal("100"), 0.5)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("total", "rate"),
    [("-1.00", "0.50"), ("100.00", "-0.10"), ("100.00", "1.10")],
)
def test_calculate_commission_rejects_out_of_range_values(total: str, rate: str) -> None:
    with pytest.raises(ValueError):
        calculate_commission(Decimal(total), Decimal(rate))


def test_calculate_commission_is_exact_for_large_amount() -> None:
    result = calculate_commission(Decimal("99999999.99"), Decimal("0.50"))
    assert result == Decimal("50000000.00")
