"""Endpoints HTTP de webhooks de WhatsApp y simulador local."""

import hmac
import logging
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from salon_agente.application.client_agent import ClientAgent
from salon_agente.application.message_router import MessageRouter
from salon_agente.domain.messaging import InboundMessage
from salon_agente.infrastructure.config import Settings, get_settings
from salon_agente.infrastructure.db.connection import session_scope
from salon_agente.infrastructure.db.repositories import TenantRepository
from salon_agente.infrastructure.llm.deepseek_client import DeepSeekClient
from salon_agente.infrastructure.llm.mock_llm import MockLLMClient
from salon_agente.infrastructure.messaging.factory import (
    build_audio_transcriber,
    build_messaging_gateway,
)
from salon_agente.infrastructure.messaging.meta_parser import (
    ParsedInboundMessage,
    parse_meta_webhook,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def verify_whatsapp_webhook(
    hub_mode: str = Query("", alias="hub.mode"),
    hub_verify_token: str = Query("", alias="hub.verify_token"),
    hub_challenge: str = Query("", alias="hub.challenge"),
) -> PlainTextResponse:
    """Verificación estándar de Meta para suscribir el webhook."""
    expected_token = get_settings().meta_verify_token
    token_matches = bool(expected_token) and hmac.compare_digest(hub_verify_token, expected_token)
    if hub_mode == "subscribe" and token_matches:
        return PlainTextResponse(hub_challenge, status_code=200)
    raise HTTPException(status_code=403, detail="Verificación de webhook fallida")


def _transcribe_audio(parsed: ParsedInboundMessage, settings: Settings) -> str | None:
    """Descarga y transcribe una nota de voz si el gateway soporta medios."""
    if parsed.message_type != "audio" or not parsed.media_id:
        return parsed.text
    gateway = build_messaging_gateway(settings)
    download_media = getattr(gateway, "download_media", None)
    if not callable(download_media):
        return parsed.text
    try:
        audio_bytes, mime_type = download_media(parsed.media_id)
        transcriber = build_audio_transcriber(settings)
        return transcriber.transcribe(audio_bytes, mime_type)
    finally:
        close_gateway = getattr(gateway, "close", None)
        if callable(close_gateway):
            close_gateway()


def _process_parsed_message(
    parsed: ParsedInboundMessage, settings: Settings | None = None
) -> bool:
    resolved_settings = settings or get_settings()
    with session_scope() as session:
        tenant = TenantRepository(session).get_by_phone_number_id(parsed.phone_number_id)
        if tenant is None:
            return False
        text = _transcribe_audio(parsed, resolved_settings)
        inbound = InboundMessage(
            tenant_id=tenant.id,
            meta_message_id=parsed.meta_message_id,
            from_phone=parsed.from_phone,
            message_type=parsed.message_type,
            text=text,
            media_id=parsed.media_id,
            received_at=parsed.received_at or datetime.now(UTC),
        )
        MessageRouter(session).route_inbound(inbound)
        return True


@router.post("/webhooks/whatsapp")
def receive_whatsapp_webhook(
    payload: Annotated[Any, Body()] = None,
) -> dict[str, Any]:
    """Recibe eventos de Meta, delega el enrutamiento y responde 200 rápido."""
    try:
        parsed_messages = parse_meta_webhook(payload)
    except Exception:
        logger.exception("Payload de webhook de WhatsApp inválido")
        return {"status": "ignored", "processed": 0}

    processed = 0
    for parsed in parsed_messages:
        try:
            if _process_parsed_message(parsed):
                processed += 1
        except Exception:
            logger.exception("Error procesando mensaje entrante %s", parsed.meta_message_id)
    return {"status": "ok", "processed": processed}


class SimulateMessageRequest(BaseModel):
    """Payload simplificado para simular mensajes sin cuenta de Meta."""

    phone_number_id: str
    from_phone: str
    text: str | None = None
    message_type: Literal["text", "audio", "image"] = "text"
    media_id: str | None = None
    meta_message_id: str | None = None


@router.post("/dev/simulate-message")
def simulate_message(request: SimulateMessageRequest) -> dict[str, Any]:
    """Simula un mensaje entrante; solo disponible cuando app_env == 'local'."""
    if get_settings().app_env != "local":
        raise HTTPException(status_code=404, detail="Not Found")

    with session_scope() as session:
        tenant = TenantRepository(session).get_by_phone_number_id(request.phone_number_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="Tenant no encontrado")
        inbound = InboundMessage(
            tenant_id=tenant.id,
            meta_message_id=request.meta_message_id or f"wamid.sim.{uuid4().hex}",
            from_phone=request.from_phone,
            message_type=request.message_type,
            text=request.text,
            media_id=request.media_id,
            received_at=datetime.now(UTC),
        )
        settings = get_settings()
        use_deepseek = settings.llm_provider == "deepseek" and bool(settings.deepseek_api_key)
        if use_deepseek:
            with DeepSeekClient() as llm:
                router = MessageRouter(session, client_agent=ClientAgent(session, llm))
                result = router.route_inbound(inbound)
        else:
            router = MessageRouter(session, client_agent=ClientAgent(session, MockLLMClient()))
            result = router.route_inbound(inbound)
    return result
