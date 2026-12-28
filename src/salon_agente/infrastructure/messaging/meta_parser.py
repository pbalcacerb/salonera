"""Parser puro de payloads de webhook de WhatsApp Cloud API."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from salon_agente.domain.messaging import MessageType

SUPPORTED_TYPES: frozenset[str] = frozenset({"text", "audio", "image"})


@dataclass(frozen=True, slots=True)
class ParsedInboundMessage:
    """Estructura intermedia limpia extraída de un webhook de Meta."""

    phone_number_id: str
    meta_message_id: str
    from_phone: str
    message_type: MessageType
    text: str | None = None
    media_id: str | None = None
    received_at: datetime | None = None


# Alias de compatibilidad para consumidores que prefieran un nombre corto.
ParsedMessage = ParsedInboundMessage


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _parse_timestamp(raw: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(raw), tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _extract_content(message: Mapping[str, Any]) -> tuple[str | None, str | None]:
    msg_type = message.get("type")
    if msg_type == "text":
        body = _as_mapping(message.get("text")).get("body")
        return (body if isinstance(body, str) else None), None
    if msg_type in {"audio", "image"}:
        media_id = _as_mapping(message.get(msg_type)).get("id")
        return None, (media_id if isinstance(media_id, str) else None)
    return None, None


def _parse_message(
    message: Mapping[str, Any], phone_number_id: str
) -> ParsedInboundMessage | None:
    msg_type = message.get("type")
    if msg_type not in SUPPORTED_TYPES:
        return None
    meta_message_id = message.get("id")
    from_phone = message.get("from")
    if not isinstance(meta_message_id, str) or not isinstance(from_phone, str):
        return None
    text, media_id = _extract_content(message)
    return ParsedInboundMessage(
        phone_number_id=phone_number_id,
        meta_message_id=meta_message_id,
        from_phone=from_phone,
        message_type=msg_type,
        text=text,
        media_id=media_id,
        received_at=_parse_timestamp(message.get("timestamp")),
    )


def _iter_change_values(payload: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    for entry in _as_list(payload.get("entry")):
        for change in _as_list(_as_mapping(entry).get("changes")):
            value = _as_mapping(_as_mapping(change).get("value"))
            if value:
                yield value


def parse_meta_webhook(payload: Mapping[str, Any] | None) -> list[ParsedInboundMessage]:
    """Extrae los mensajes soportados de un webhook; ignora status updates y vacíos."""
    if not isinstance(payload, Mapping):
        return []
    parsed: list[ParsedInboundMessage] = []
    for value in _iter_change_values(payload):
        phone_number_id = _as_mapping(value.get("metadata")).get("phone_number_id", "")
        if not isinstance(phone_number_id, str):
            phone_number_id = ""
        for raw_message in _as_list(value.get("messages")):
            message = _parse_message(_as_mapping(raw_message), phone_number_id)
            if message is not None:
                parsed.append(message)
    return parsed


# Alias descriptivo usado por algunos consumidores y pruebas.
parse_webhook_payload = parse_meta_webhook
