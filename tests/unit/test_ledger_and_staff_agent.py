"""Pruebas unitarias del ledger, cierre diario y reglas del Carril B."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from salon_agente.application.staff_agent import StaffAgent
from salon_agente.domain.ledger import (
    DailyCloseSummary,
    format_daily_close_message,
    validate_payment_splits,
)
from salon_agente.domain.models import (
    Commission,
    PaymentMethod,
    PaymentSplit,
    ProductSource,
    Staff,
    StaffRole,
    Transaction,
    TransactionStatus,
)
from salon_agente.infrastructure.llm.mock_llm import MockLLMClient

TENANT_ID = uuid4()


def _split(method: PaymentMethod, amount: object) -> PaymentSplit:
    return PaymentSplit(
        tenant_id=TENANT_ID,
        transaction_id=uuid4(),
        method=method,
        amount=amount,  # type: ignore[arg-type]
    )


def test_validate_payment_splits_accepts_exact_mixed_sum() -> None:
    splits = [
        _split(PaymentMethod.TRANSFER_BHD, Decimal("1500.00")),
        _split(PaymentMethod.CASH, Decimal("500.00")),
    ]
    validate_payment_splits(Decimal("2000.00"), splits)


def test_validate_payment_splits_rejects_mismatch() -> None:
    splits = [
        _split(PaymentMethod.TRANSFER_BHD, Decimal("1500.00")),
        _split(PaymentMethod.CASH, Decimal("400.00")),
    ]
    with pytest.raises(ValueError):
        validate_payment_splits(Decimal("2000.00"), splits)


def test_validate_payment_splits_rejects_negative_or_zero_amounts() -> None:
    with pytest.raises(ValueError):
        validate_payment_splits(
            Decimal("100.00"), [_split(PaymentMethod.CASH, Decimal("-100.00"))]
        )
    with pytest.raises(ValueError):
        validate_payment_splits(
            Decimal("100.00"),
            [
                _split(PaymentMethod.CASH, Decimal("100.00")),
                _split(PaymentMethod.CARD, Decimal("0.00")),
            ],
        )


def test_validate_payment_splits_rejects_float_and_empty() -> None:
    with pytest.raises(ValueError):
        validate_payment_splits(2000.0, [_split(PaymentMethod.CASH, Decimal("2000.00"))])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        validate_payment_splits(
            Decimal("2000.00"), [_split(PaymentMethod.CASH, 2000.0)]  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        validate_payment_splits(Decimal("2000.00"), [])


def test_format_daily_close_message_includes_totals_fiado_and_staff() -> None:
    staff_id = uuid4()
    summary = DailyCloseSummary(
        date=date(2026, 12, 28),
        total_sales=Decimal("2000.00"),
        totals_by_method={
            PaymentMethod.CASH: Decimal("500.00"),
            PaymentMethod.TRANSFER_BHD: Decimal("1500.00"),
            PaymentMethod.CREDIT_FIADO: Decimal("0.00"),
        },
        pending_fiado_total=Decimal("0.00"),
        commissions_by_staff={staff_id: Decimal("1000.00")},
    )

    message = format_daily_close_message(summary, {staff_id: "Yolanda Pérez"})

    assert "2026-12-28" in message
    assert "RD$2,000.00" in message
    assert "Efectivo" in message
    assert "Transferencia BHD" in message
    assert "Fiado pendiente: RD$0.00" in message
    assert "Yolanda Pérez" in message
    assert "RD$1,000.00" in message


class _FakeTransactionRepository:
    def __init__(self, pending: Transaction | None) -> None:
        self.pending = pending
        self.confirmed: list[tuple[Transaction, Decimal]] = []
        self.voided: list[Transaction] = []

    def get_latest_pending_for_staff(
        self, tenant_id: object, staff_id: object
    ) -> Transaction | None:
        if self.pending is None or self.confirmed or self.voided:
            return None
        return self.pending

    def confirm_transaction(
        self,
        tenant_id: object,
        transaction_id: object,
        commission_amount: Decimal,
        staff_id: object,
        *,
        rate: Decimal | None = None,
    ) -> tuple[Transaction, Commission]:
        assert self.pending is not None
        confirmed = replace(self.pending, status=TransactionStatus.CONFIRMED)
        self.confirmed.append((confirmed, commission_amount))
        commission = Commission(
            tenant_id=self.pending.tenant_id,
            transaction_id=self.pending.id,
            staff_id=staff_id,  # type: ignore[arg-type]
            base_amount=self.pending.total_amount,
            rate=rate or Decimal("0.6000"),
            amount=commission_amount,
        )
        return confirmed, commission

    def void_transaction(self, tenant_id: object, transaction_id: object) -> Transaction:
        assert self.pending is not None
        voided = replace(self.pending, status=TransactionStatus.VOIDED)
        self.voided.append(voided)
        return voided


class _FakeServices:
    def list_active(self, tenant_id: object) -> list[object]:
        return []


class _FakeStaff:
    def list_active(self, tenant_id: object) -> list[Staff]:
        return []


def _agent_with_pending(
    pending: Transaction | None,
) -> tuple[StaffAgent, _FakeTransactionRepository]:
    llm = MockLLMClient()
    agent = StaffAgent(object(), llm)  # type: ignore[arg-type]
    fake_repo = _FakeTransactionRepository(pending)
    agent._transactions = fake_repo  # type: ignore[assignment]
    agent._services = _FakeServices()  # type: ignore[assignment]
    agent._staff = _FakeStaff()  # type: ignore[assignment]
    return agent, fake_repo


def _pending(staff: Staff) -> Transaction:
    return Transaction(
        tenant_id=TENANT_ID,
        staff_id=staff.id,
        client_name="María",
        description="Tinte",
        total_amount=Decimal("1000.00"),
        product_source=ProductSource.STYLIST,
    )


def _staff() -> Staff:
    return Staff(
        tenant_id=TENANT_ID,
        full_name="Yolanda Pérez",
        phone_e164="+18095550001",
        role=StaffRole.STYLIST,
    )


def test_quick_confirmation_confirms_pending_and_recomputes_commission() -> None:
    staff = _staff()
    agent, repo = _agent_with_pending(_pending(staff))

    result = agent.handle_message(TENANT_ID, staff, "sí")

    assert "Confirmado" in result.reply_text
    assert len(repo.confirmed) == 1
    assert repo.confirmed[0][1] == Decimal("600.00")
    assert len(repo.voided) == 0


def test_cancellation_voids_pending_transaction() -> None:
    staff = _staff()
    agent, repo = _agent_with_pending(_pending(staff))

    result = agent.handle_message(TENANT_ID, staff, "cancela")

    assert "anulada" in result.reply_text
    assert len(repo.voided) == 1
    assert repo.voided[0].status is TransactionStatus.VOIDED
    assert len(repo.confirmed) == 0


def test_confirmation_without_pending_is_reported() -> None:
    staff = _staff()
    agent, _ = _agent_with_pending(None)

    result = agent.handle_message(TENANT_ID, staff, "ok")

    assert "ninguna venta pendiente" in result.reply_text
