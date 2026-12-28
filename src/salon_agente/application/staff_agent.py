"""Orquestador del Carril B: caja por voz, pagos mixtos, fiados y comisiones."""

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from salon_agente.application.client_agent import AgentResult
from salon_agente.domain.agent import LLMClient
from salon_agente.domain.commissions import calculate_commission
from salon_agente.domain.ledger import (
    METHOD_LABELS,
    format_daily_close_message,
    summarize_daily_close,
    validate_payment_splits,
)
from salon_agente.domain.models import (
    PaymentMethod,
    PaymentSplit,
    ProductSource,
    Service,
    Staff,
    StaffRole,
    Transaction,
    TransactionStatus,
)
from salon_agente.infrastructure.db.repositories import (
    ServiceRepository,
    StaffRepository,
    TransactionRepository,
)

AST = timezone(timedelta(hours=-4), "AST")
DEFAULT_RATES = {
    ProductSource.SALON: Decimal("0.5000"),
    ProductSource.STYLIST: Decimal("0.6000"),
}
CONFIRM_TOKENS = frozenset({"si", "ok", "dale", "confirmo", "confirma", "confirmar"})
CANCEL_TOKENS = frozenset({"no", "cancela", "cancelar", "borra"})
CLOSE_TOKENS = frozenset({"cierre", "cuadre"})
INVALID_SALE_REPLY = (
    "No pude entender la venta. Envíame cliente, servicio, método y monto "
    "(o confirma con 'sí' / cancela con 'no')."
)

STAFF_SYSTEM_PROMPT = """\
Eres el asistente de caja de un salón de belleza en República Dominicana.
Recibes texto o la transcripción de una nota de voz de una estilista o de la dueña.
Extrae la venta y responde ÚNICAMENTE con un JSON estricto, sin markdown ni texto extra:
{
  "client_name": "Nombre de la clienta o null",
  "service_codes": ["corte", "tinte"],
  "payments": [{"method": "CASH", "amount": "1500.00"}],
  "product_source": "SALON"
}
Reglas:
- method debe ser uno de: CASH, TRANSFER_BANRESERVAS, TRANSFER_POPULAR,
  TRANSFER_BHD, CARD, CREDIT_FIADO.
- amount siempre como texto decimal con dos decimales, nunca con float.
- Si hay pago mixto, incluye un elemento por método en "payments".
- product_source es "SALON" si el producto es del salón o "STYLIST" si es de la estilista.
- Entiende modismos dominicanos: "tranferencia" = transferencia, "efectivo" = CASH,
  "fiado" o "a crédito" = CREDIT_FIADO, "al contado" = efectivo.
- Si el mensaje no describe una venta, devuelve {"error": "intencion_no_reconocida"}.
- No inventes montos ni métodos: si faltan datos, usa {"error": "datos_incompletos"}.
"""


def _strip_accents(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    return normalized.encode("ascii", "ignore").decode("ascii").lower()


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _strip_accents(text)))


def _is_confirmation(text: str) -> bool:
    if "👍" in text:
        return True
    words = _tokens(text)
    return bool(words) and bool(words & CONFIRM_TOKENS)


def _is_cancellation(text: str) -> bool:
    words = _tokens(text)
    return bool(words) and bool(words & CANCEL_TOKENS)


def _is_close_request(text: str) -> bool:
    return bool(_tokens(text) & CLOSE_TOKENS)


def _money(amount: Decimal) -> str:
    return f"RD${amount:,.2f}"


def _extract_json(content: str | None) -> dict[str, Any]:
    if not content:
        raise ValueError("Respuesta del LLM vacía")
    start = content.find("{")
    end = content.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("Respuesta del LLM sin JSON")
    try:
        parsed = json.loads(content[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError("JSON inválido del LLM") from exc
    if not isinstance(parsed, dict):
        raise ValueError("El JSON del LLM debe ser un objeto")
    if parsed.get("error"):
        raise ValueError(str(parsed["error"]))
    return parsed


def _parse_amount(raw: Any) -> Decimal:
    if isinstance(raw, bool) or raw is None:
        raise ValueError("Monto inválido")
    try:
        amount = Decimal(str(raw))
    except InvalidOperation as exc:
        raise ValueError("Monto inválido") from exc
    if not amount.is_finite():
        raise ValueError("Monto inválido")
    return amount


def _parse_payments(
    tenant_id: UUID, transaction_id: UUID, raw_payments: Any
) -> list[PaymentSplit]:
    if not isinstance(raw_payments, list) or not raw_payments:
        raise ValueError("La venta requiere al menos un pago")
    splits: list[PaymentSplit] = []
    for raw in raw_payments:
        if not isinstance(raw, dict):
            raise ValueError("Pago con formato inválido")
        try:
            method = PaymentMethod(str(raw.get("method", "")).upper())
        except ValueError as exc:
            raise ValueError(f"Método de pago inválido: {raw.get('method')}") from exc
        splits.append(
            PaymentSplit(
                tenant_id=tenant_id,
                transaction_id=transaction_id,
                method=method,
                amount=_parse_amount(raw.get("amount")),
            )
        )
    return splits


def _parse_service_codes(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str) and raw.strip():
        return [part.strip() for part in raw.split(",") if part.strip()]
    return []


def _parse_product_source(raw: Any) -> ProductSource:
    try:
        return ProductSource(str(raw or ProductSource.SALON).upper())
    except ValueError:
        return ProductSource.SALON


def _matches_service(service: Service, code: str) -> bool:
    if code.strip().lower() == str(service.id):
        return True
    code_tokens = _tokens(code)
    return bool(code_tokens) and code_tokens <= _tokens(service.name)


def _resolve_rate(
    services: list[Service], product_source: ProductSource, codes: list[str]
) -> Decimal:
    for code in codes:
        for service in services:
            if _matches_service(service, code):
                if product_source is ProductSource.STYLIST:
                    return service.commission_rate_stylist_product
                return service.commission_rate_salon_product
    return DEFAULT_RATES[product_source]


class StaffAgent:
    """Agente del Carril B con confirmación de caja en dos pasos."""

    def __init__(self, session: Session, llm: LLMClient) -> None:
        self._session = session
        self._llm = llm
        self._transactions = TransactionRepository(session)
        self._services = ServiceRepository(session)
        self._staff = StaffRepository(session)

    def handle_message(self, tenant_id: UUID, staff: Staff, text: str) -> AgentResult:
        """Procesa un mensaje de staff: cierre, confirmación, cancelación o venta."""
        if _is_close_request(text):
            return self._handle_close(tenant_id, staff)
        if _is_confirmation(text):
            return self._handle_confirm(tenant_id, staff)
        if _is_cancellation(text):
            return self._handle_cancel(tenant_id, staff)
        return self._handle_sale(tenant_id, staff, text)

    def _handle_close(self, tenant_id: UUID, staff: Staff) -> AgentResult:
        if staff.role is not StaffRole.OWNER:
            return AgentResult("Solo la dueña puede consultar el cierre diario.")
        today = datetime.now(AST).date()
        entries = self._transactions.list_confirmed_for_date(tenant_id, today)
        summary = summarize_daily_close(today, entries)
        names = {member.id: member.full_name for member in self._staff.list_active(tenant_id)}
        return AgentResult(format_daily_close_message(summary, names), summary=summary)

    def _handle_confirm(self, tenant_id: UUID, staff: Staff) -> AgentResult:
        pending = self._transactions.get_latest_pending_for_staff(tenant_id, staff.id)
        if pending is None:
            return AgentResult("No tienes ninguna venta pendiente por confirmar.")
        services = self._services.list_active(tenant_id)
        codes = _parse_service_codes(pending.description)
        rate = _resolve_rate(services, pending.product_source, codes)
        commission_amount = calculate_commission(pending.total_amount, rate)
        _, commission = self._transactions.confirm_transaction(
            tenant_id, pending.id, commission_amount, staff.id, rate=rate
        )
        reply = (
            f"✅ Confirmado: {pending.client_name or 'Cliente'} — "
            f"{_money(pending.total_amount)}. "
            f"Comisión: {_money(commission.amount)}."
        )
        return AgentResult(reply)

    def _handle_cancel(self, tenant_id: UUID, staff: Staff) -> AgentResult:
        pending = self._transactions.get_latest_pending_for_staff(tenant_id, staff.id)
        if pending is None:
            return AgentResult("No tienes ninguna venta pendiente por anular.")
        voided = self._transactions.void_transaction(tenant_id, pending.id)
        return AgentResult(
            f"🗑️ Venta anulada: {voided.client_name or 'Cliente'} — "
            f"{_money(voided.total_amount)}."
        )

    def _handle_sale(self, tenant_id: UUID, staff: Staff, text: str) -> AgentResult:
        messages = [
            {"role": "system", "content": STAFF_SYSTEM_PROMPT},
            {
                "role": "system",
                "content": f"Estilista actual: {staff.full_name} ({staff.role.value}).",
            },
            {"role": "user", "content": text},
        ]
        response = self._llm.chat(messages)
        try:
            parsed = _extract_json(response.content)
            transaction, splits = self._build_pending(tenant_id, staff, parsed)
        except ValueError:
            return AgentResult(INVALID_SALE_REPLY)
        self._transactions.create_with_splits(transaction, splits)
        return AgentResult(self._sale_summary(transaction, splits))

    def _build_pending(
        self, tenant_id: UUID, staff: Staff, parsed: dict[str, Any]
    ) -> tuple[Transaction, list[PaymentSplit]]:
        transaction_id = uuid4()
        splits = _parse_payments(tenant_id, transaction_id, parsed.get("payments"))
        total_amount = sum((split.amount for split in splits), Decimal("0.00"))
        validate_payment_splits(total_amount, splits)
        codes = _parse_service_codes(parsed.get("service_codes"))
        product_source = _parse_product_source(parsed.get("product_source"))
        client_name = str(parsed.get("client_name") or "").strip() or None
        description = ", ".join(codes) if codes else (client_name or "Venta")
        transaction = Transaction(
            id=transaction_id,
            tenant_id=tenant_id,
            staff_id=staff.id,
            client_name=client_name,
            description=description,
            total_amount=total_amount,
            status=TransactionStatus.PENDING_CONFIRM,
            product_source=product_source,
        )
        services = self._services.list_active(tenant_id)
        rate = _resolve_rate(services, product_source, codes)
        calculate_commission(total_amount, rate)
        return transaction, splits

    def _sale_summary(
        self, transaction: Transaction, splits: list[PaymentSplit]
    ) -> str:
        parts = [
            f"{METHOD_LABELS[split.method]} {_money(split.amount)}"
            for split in splits
        ]
        first_line = (
            f"Venta de {transaction.client_name or 'Cliente'}: "
            f"{_money(transaction.total_amount)} ({', '.join(parts)})."
        )
        return (
            f"{first_line}\n"
            "Responde *sí* o 👍 para confirmar, o *cancela* para anular."
        )
