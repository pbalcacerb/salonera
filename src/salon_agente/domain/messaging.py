"""Modelos y puerto de mensajería del dominio de SalónAgente RD."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID


class MessageCategory(StrEnum):
    """Categorías de facturación de mensajes de WhatsApp Cloud API."""

    SERVICE = "SERVICE"
    UTILITY = "UTILITY"
    MARKETING = "MARKETING"


class Lane(StrEnum):
    """Carriles de enrutamiento de mensajes entrantes."""

    CARRIL_A_CLIENT = "CARRIL_A_CLIENT"
    CARRIL_B_STAFF = "CARRIL_B_STAFF"


MessageType = Literal["text", "audio", "image"]


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """Mensaje entrante normalizado proveniente de un canal de mensajería."""

    tenant_id: UUID
    meta_message_id: str
    from_phone: str
    message_type: MessageType
    text: str | None = None
    media_id: str | None = None
    received_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    """Mensaje saliente a enviar por el gateway de mensajería."""

    tenant_id: UUID
    to_phone: str
    text: str
    category: MessageCategory = MessageCategory.SERVICE


class MessagingGateway(Protocol):
    """Puerto de salida para enviar mensajes por el proveedor configurado."""

    def send_message(self, msg: OutboundMessage) -> str:
        """Envía el mensaje y devuelve el meta_message_id asignado por el proveedor."""
        ...
