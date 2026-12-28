"""Adaptador mock en memoria de WhatsApp para desarrollo y pruebas."""

from uuid import uuid4

from salon_agente.domain.messaging import OutboundMessage


class MockWhatsAppAdapter:
    """Implementación de MessagingGateway que retiene los envíos en memoria."""

    def __init__(self) -> None:
        self.sent_messages: list[OutboundMessage] = []

    def send_message(self, msg: OutboundMessage) -> str:
        """Registra el mensaje en memoria y devuelve un meta_message_id único."""
        self.sent_messages.append(msg)
        return f"wamid.mock.{uuid4().hex}"
