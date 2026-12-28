"""Fábricas de adaptadores reales o mock según la configuración."""

from salon_agente.domain.agent import AudioTranscriber
from salon_agente.domain.messaging import MessagingGateway
from salon_agente.infrastructure.config import Settings
from salon_agente.infrastructure.llm.asr import DeepSeekASRAdapter, MockAudioTranscriber
from salon_agente.infrastructure.messaging.meta_adapter import MetaWhatsAppAdapter
from salon_agente.infrastructure.messaging.mock_adapter import MockWhatsAppAdapter


def build_messaging_gateway(settings: Settings) -> MessagingGateway:
    """Construye el gateway de mensajería configurado."""
    provider = settings.messaging_provider
    if provider == "mock":
        return MockWhatsAppAdapter()
    if provider == "meta":
        _require_meta_settings(settings)
        return MetaWhatsAppAdapter(
            access_token=settings.meta_access_token,
            phone_number_id=settings.meta_phone_number_id,
            api_version=settings.meta_graph_api_version,
            base_url=settings.meta_graph_base_url,
        )
    raise ValueError(f"MESSAGING_PROVIDER no soportado: {provider}")


def build_audio_transcriber(settings: Settings) -> AudioTranscriber:
    """Construye el transcriptor de audio configurado."""
    provider = settings.asr_provider
    if provider == "mock":
        return MockAudioTranscriber()
    if provider == "deepseek":
        if not settings.deepseek_api_key:
            raise ValueError("DEEPSEEK_API_KEY es obligatoria cuando ASR_PROVIDER=deepseek")
        return DeepSeekASRAdapter(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            model=settings.deepseek_asr_model,
            timeout=settings.deepseek_timeout_seconds,
        )
    raise ValueError(f"ASR_PROVIDER no soportado: {provider}")


def _require_meta_settings(settings: Settings) -> None:
    if not settings.meta_access_token:
        raise ValueError("META_ACCESS_TOKEN es obligatorio cuando MESSAGING_PROVIDER=meta")
    if not settings.meta_phone_number_id:
        raise ValueError("META_PHONE_NUMBER_ID es obligatorio cuando MESSAGING_PROVIDER=meta")
