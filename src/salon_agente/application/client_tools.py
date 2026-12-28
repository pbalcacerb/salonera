"""Catálogo de herramientas del Carril A (clientes) y su ejecutor multi-tenant."""

import re
import unicodedata
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any
from uuid import UUID

from psycopg.errors import ExclusionViolation
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from salon_agente.domain.agent import ToolCall
from salon_agente.domain.models import (
    Appointment,
    AppointmentStatus,
    Service,
    Staff,
)
from salon_agente.infrastructure.db.repositories import (
    AppointmentRepository,
    ServiceRepository,
    StaffRepository,
)

AST = timezone(timedelta(hours=-4), "AST")
OPEN_HOUR = 9
CLOSE_HOUR = 19
SLOT_MINUTES = 60
APPOINTMENT_MINUTES = 60
CHEMICAL_DISCLAIMER = "El precio final se confirma evaluando el cabello en el salón."
CONFLICT_MESSAGE = "Ese horario ya está ocupado. ¿Te gustaría probar otro horario?"
_STOPWORDS = frozenset({"y", "e", "and", "de", "del", "el", "la", "los", "las", "un", "una"})


CLIENT_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "check_availability",
            "description": (
                "Consulta los horarios libres del salón para una fecha y servicio "
                "(horario de atención 9:00 a 19:00 hora dominicana)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date_str": {
                        "type": "string",
                        "description": "Fecha en formato YYYY-MM-DD.",
                    },
                    "service_code": {
                        "type": "string",
                        "description": "Código o nombre del servicio, por ejemplo 'tinte'.",
                    },
                },
                "required": ["date_str", "service_code"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "estimate_price",
            "description": (
                "Devuelve el rango de precios del servicio. Si es un proceso químico "
                "incluye el aviso de que el precio final se confirma en el salón."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_code": {
                        "type": "string",
                        "description": "Código o nombre del servicio, por ejemplo 'tinte'.",
                    }
                },
                "required": ["service_code"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Reserva una cita en el salón para el cliente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "client_phone": {
                        "type": "string",
                        "description": "Teléfono del cliente en formato E.164.",
                    },
                    "client_name": {
                        "type": "string",
                        "description": "Nombre con el que se identificó el cliente.",
                    },
                    "service_code": {
                        "type": "string",
                        "description": "Código o nombre del servicio a reservar.",
                    },
                    "starts_at_iso": {
                        "type": "string",
                        "description": "Inicio de la cita en formato ISO 8601.",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Notas opcionales para el estilista.",
                    },
                },
                "required": [
                    "client_phone",
                    "client_name",
                    "service_code",
                    "starts_at_iso",
                ],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "escalate_to_human",
            "description": (
                "Escala la conversación a una persona del salón cuando el cliente lo pide "
                "o el caso requiere atención humana."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Motivo breve de la escalación.",
                    }
                },
                "required": ["reason"],
                "additionalProperties": False,
            },
        },
    },
]


def _tokenize(value: str) -> set[str]:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    words = re.findall(r"[a-z0-9]+", ascii_text)
    return {word for word in words if word not in _STOPWORDS}


def _matches_service(service: Service, service_code: str) -> bool:
    if service_code == str(service.id):
        return True
    code_tokens = _tokenize(service_code)
    if not code_tokens:
        return False
    name_tokens = _tokenize(service.name)
    if code_tokens == name_tokens:
        return True
    return code_tokens <= name_tokens


def _parse_iso_datetime(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=AST)
    return parsed


def _is_exclusion_violation(exc: IntegrityError) -> bool:
    return isinstance(getattr(exc, "orig", None), ExclusionViolation)


class ClientToolExecutor:
    """Ejecuta exclusivamente las 4 herramientas permitidas del Carril A."""

    def __init__(
        self,
        tenant_id: UUID,
        session: Session | None = None,
        *,
        services: Any | None = None,
        appointments: Any | None = None,
        staff: Any | None = None,
        default_client_phone: str | None = None,
    ) -> None:
        if session is None and (services is None or appointments is None or staff is None):
            raise ValueError("Se requiere session o los repositorios inyectados")
        self._tenant_id = tenant_id
        self._session = session
        self._services = services or ServiceRepository(session)
        self._appointments = appointments or AppointmentRepository(session)
        self._staff = staff or StaffRepository(session)
        self._default_client_phone = default_client_phone
        self._handlers = {
            "check_availability": self.check_availability,
            "estimate_price": self.estimate_price,
            "book_appointment": self.book_appointment,
            "escalate_to_human": self.escalate_to_human,
        }

    @property
    def allowed_tools(self) -> tuple[str, ...]:
        return tuple(self._handlers)

    def execute(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Despacha una herramienta; rechaza cualquier herramienta fuera del catálogo."""
        handler = self._handlers.get(name)
        if handler is None:
            return {
                "ok": False,
                "error": "unknown_tool",
                "message": f"Herramienta no permitida en el Carril A: {name}",
            }
        try:
            return handler(**(arguments or {}))
        except TypeError as exc:
            return {"ok": False, "error": "invalid_arguments", "message": str(exc)}

    def execute_tool_call(self, tool_call: ToolCall) -> dict[str, Any]:
        return self.execute(tool_call.name, tool_call.arguments)

    def _find_service(self, service_code: str) -> Service | None:
        if not service_code:
            return None
        for service in self._services.list_active(self._tenant_id):
            if _matches_service(service, service_code):
                return service
        return None

    def _service_not_found(self, service_code: str) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "service_not_found",
            "message": f"No encontré el servicio '{service_code}'. ¿Me confirmas cuál deseas?",
        }

    def estimate_price(self, service_code: str) -> dict[str, Any]:
        """Devuelve price_min/price_max como str y disclaimer si es químico."""
        service = self._find_service(service_code)
        if service is None:
            return self._service_not_found(service_code)
        result: dict[str, Any] = {
            "ok": True,
            "service_code": service_code,
            "service_name": service.name,
            "price_min": str(service.price_min),
            "price_max": str(service.price_max),
            "is_chemical": bool(service.is_chemical),
        }
        if service.is_chemical:
            result["disclaimer"] = CHEMICAL_DISCLAIMER
        return result

    def check_availability(self, date_str: str, service_code: str) -> dict[str, Any]:
        """Calcula slots libres entre 9:00 y 19:00 AST para al menos un estilista."""
        service = self._find_service(service_code)
        if service is None:
            return self._service_not_found(service_code)
        try:
            target_day = date.fromisoformat(date_str)
        except ValueError:
            return {
                "ok": False,
                "error": "invalid_date",
                "message": "La fecha debe tener el formato YYYY-MM-DD.",
            }
        slots = self._available_slots(target_day)
        return {
            "ok": True,
            "date": target_day.isoformat(),
            "timezone": "AST",
            "service_code": service_code,
            "service_name": service.name,
            "available_slots": slots,
            "slots": slots,
        }

    def _active_staff(self) -> list[Staff]:
        return [member for member in self._staff.list_active(self._tenant_id) if member.is_active]

    def _is_staff_free(self, staff_id: UUID, starts_at: datetime, ends_at: datetime) -> bool:
        if hasattr(self._appointments, "list_overlapping"):
            overlapping = self._appointments.list_overlapping(
                self._tenant_id, staff_id, starts_at, ends_at
            )
        else:
            overlapping = self._appointments.list_in_range(
                self._tenant_id, staff_id, starts_at, ends_at
            )
        blocking = {AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED}
        return not any(
            item.status in blocking and item.starts_at < ends_at and item.ends_at > starts_at
            for item in overlapping
        )

    def _available_slots(self, target_day: date) -> list[str]:
        staff_members = self._active_staff()
        if not staff_members:
            return []
        cursor = datetime.combine(target_day, time(OPEN_HOUR, 0), tzinfo=AST)
        closing = datetime.combine(target_day, time(CLOSE_HOUR, 0), tzinfo=AST)
        duration = timedelta(minutes=APPOINTMENT_MINUTES)
        step = timedelta(minutes=SLOT_MINUTES)
        slots: list[str] = []
        while cursor + duration <= closing:
            end = cursor + duration
            if any(self._is_staff_free(member.id, cursor, end) for member in staff_members):
                slots.append(cursor.isoformat())
            cursor += step
        return slots

    def _choose_staff(self, starts_at: datetime, ends_at: datetime) -> Staff | None:
        staff_members = self._active_staff()
        if not staff_members:
            return None
        for member in staff_members:
            if self._is_staff_free(member.id, starts_at, ends_at):
                return member
        # Si todos parecen ocupados, intentamos igualmente para que la BD confirme el choque.
        return staff_members[0]

    def _persist(self, appointment: Appointment) -> Appointment:
        if self._session is None or not hasattr(self._session, "begin_nested"):
            return self._appointments.create(appointment)
        with self._session.begin_nested():
            return self._appointments.create(appointment)

    def book_appointment(
        self,
        client_phone: str,
        client_name: str,
        service_code: str,
        starts_at_iso: str,
        notes: str = "",
    ) -> dict[str, Any]:
        """Crea la cita y traduce ExclusionViolation en un mensaje amigable."""
        phone = client_phone or self._default_client_phone or ""
        if not phone or not client_name:
            return {
                "ok": False,
                "error": "missing_client_info",
                "message": "Necesito tu nombre y teléfono para reservar la cita.",
            }
        service = self._find_service(service_code)
        if service is None:
            return self._service_not_found(service_code)
        try:
            starts_local = _parse_iso_datetime(starts_at_iso).astimezone(AST)
        except (ValueError, AttributeError):
            return {
                "ok": False,
                "error": "invalid_datetime",
                "message": "La fecha y hora de la cita no son válidas.",
            }
        starts_utc = starts_local.astimezone(UTC)
        ends_utc = starts_utc + timedelta(minutes=APPOINTMENT_MINUTES)
        member = self._choose_staff(starts_utc, ends_utc)
        if member is None:
            return {
                "ok": False,
                "error": "no_staff_available",
                "message": "En este momento no hay estilistas disponibles para reservar.",
            }
        appointment = Appointment(
            tenant_id=self._tenant_id,
            staff_id=member.id,
            service_id=service.id,
            client_name=client_name,
            client_phone_e164=phone,
            starts_at=starts_utc,
            ends_at=ends_utc,
            status=AppointmentStatus.PENDING,
            notes=notes or None,
        )
        try:
            created = self._persist(appointment)
        except IntegrityError as exc:
            if _is_exclusion_violation(exc):
                return {
                    "ok": False,
                    "error": "schedule_conflict",
                    "conflict": True,
                    "message": CONFLICT_MESSAGE,
                }
            return {
                "ok": False,
                "error": "booking_failed",
                "message": "No pude guardar la cita. ¿Intentamos con otro horario?",
            }
        return {
            "ok": True,
            "appointment_id": str(created.id),
            "staff_id": str(created.staff_id),
            "service_code": service_code,
            "service_name": service.name,
            "client_name": created.client_name,
            "client_phone": created.client_phone_e164,
            "starts_at": starts_local.isoformat(),
            "ends_at": (starts_utc + timedelta(minutes=APPOINTMENT_MINUTES))
            .astimezone(AST)
            .isoformat(),
            "status": created.status.value,
            "notes": created.notes,
        }

    def escalate_to_human(self, reason: str) -> dict[str, Any]:
        """Marca la conversación para atención humana."""
        return {"escalated": True, "reason": reason}
