"""Pruebas unitarias de adaptadores reales de mensajería Meta y ASR DeepSeek."""

from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from salon_agente.domain.messaging import MessageCategory, OutboundMessage
from salon_agente.infrastructure.config import Settings
from salon_agente.infrastructure.llm.asr import (
    ASRError,
    ASRTimeoutError,
    DeepSeekASRAdapter,
    MockAudioTranscriber,
)
from salon_agente.infrastructure.messaging.factory import (
    build_audio_transcriber,
    build_messaging_gateway,
)
from salon_agente.infrastructure.messaging.meta_adapter import (
    MetaAPIError,
    MetaWhatsAppAdapter,
)
from salon_agente.infrastructure.messaging.mock_adapter import MockWhatsAppAdapter

SECRET_META_TOKEN = "EAAG-token-ultra-secreto-123"
SECRET_DEEPSEEK_KEY = "sk-deepseek-ultra-secreto-456"


def _outbound() -> OutboundMessage:
    return OutboundMessage(
        tenant_id=uuid4(),
        to_phone="+18095551234",
        text="Hola, tu cita es a las 10:00",
        category=MessageCategory.SERVICE,
    )


def _meta_adapter(handler: object, token: str = SECRET_META_TOKEN) -> MetaWhatsAppAdapter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return MetaWhatsAppAdapter(
        access_token=token,
        phone_number_id="PNID-1",
        api_version="v21.0",
        base_url="https://graph.facebook.com",
        http_client=client,
    )


def test_meta_send_message_posts_exact_url_payload_and_headers() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.real.123"}]})

    adapter = _meta_adapter(handler)
    message = _outbound()

    result = adapter.send_message(message)

    assert result == "wamid.real.123"
    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert str(request.url) == "https://graph.facebook.com/v21.0/PNID-1/messages"
    assert request.headers["authorization"] == f"Bearer {SECRET_META_TOKEN}"
    assert request.headers["content-type"] == "application/json"
    assert request.read().decode() == (
        "{"
        '"messaging_product":"whatsapp",'
        '"to":"+18095551234",'
        '"type":"text",'
        '"text":{"body":"Hola, tu cita es a las 10:00"}'
        "}"
    )


def test_meta_send_message_sets_unique_idempotency_key_header() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})

    adapter = _meta_adapter(handler)
    message = _outbound()

    adapter.send_message(message)
    adapter.send_message(message)

    keys = [request.headers["x-fb-idempotency-key"] for request in captured]
    assert all(keys)
    assert keys[0] != keys[1]
    for key in keys:
        assert uuid4_from_str(key)


def uuid4_from_str(value: str) -> bool:
    try:
        return UUID(value).version == 4
    except ValueError:
        return False


def test_meta_send_template_posts_template_payload_and_idempotency_key() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.tpl.1"}]})

    adapter = _meta_adapter(handler)

    result = adapter.send_template(
        to_phone="+18095551234",
        template_name="recordatorio_cita",
        language_code="es",
        body_params=["Ana", "10:00"],
        idempotency_key="recordatorio-cita-123",
    )

    assert result == "wamid.tpl.1"
    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert str(request.url) == "https://graph.facebook.com/v21.0/PNID-1/messages"
    assert request.headers["authorization"] == f"Bearer {SECRET_META_TOKEN}"
    assert request.headers["x-fb-idempotency-key"] == "recordatorio-cita-123"
    assert request.read().decode() == (
        "{"
        '"messaging_product":"whatsapp",'
        '"to":"+18095551234",'
        '"type":"template",'
        '"template":{'
        '"name":"recordatorio_cita",'
        '"language":{"code":"es"},'
        '"components":[{"type":"body","parameters":['
        '{"type":"text","text":"Ana"},'
        '{"type":"text","text":"10:00"}'
        "]}]"
        "}"
        "}"
    )


def test_meta_send_template_generates_idempotency_key_when_omitted() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.tpl.2"}]})

    adapter = _meta_adapter(handler)

    adapter.send_template("+18095551234", "recordatorio_cita", "es", [])

    key = captured[0].headers["x-fb-idempotency-key"]
    assert uuid4_from_str(key)
    body = captured[0].read().decode()
    assert '"template":{"name":"recordatorio_cita","language":{"code":"es"}}' in body


def test_meta_check_token_health_returns_active_permissions() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"permission": "whatsapp_business_messaging", "status": "granted"},
                    {"permission": "business_management", "status": "declined"},
                    {"permission": "whatsapp_business_management", "status": "granted"},
                ]
            },
        )

    adapter = _meta_adapter(handler)

    result = adapter.check_token_health()

    assert result == {
        "ok": True,
        "permissions": ["whatsapp_business_messaging", "whatsapp_business_management"],
    }
    assert len(captured) == 1
    request = captured[0]
    assert request.method == "GET"
    assert str(request.url) == "https://graph.facebook.com/v21.0/me/permissions"
    assert request.headers["authorization"] == f"Bearer {SECRET_META_TOKEN}"


def test_meta_check_token_health_sanitizes_errors_without_token() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "token inválido"}})

    adapter = _meta_adapter(handler)

    result = adapter.check_token_health()

    assert result["ok"] is False
    assert result["permissions"] == []
    assert "401" in result["error"]
    assert SECRET_META_TOKEN not in str(result)


def test_meta_check_token_health_sanitizes_network_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"fallo con {SECRET_META_TOKEN}", request=request)

    adapter = _meta_adapter(handler)

    result = adapter.check_token_health()

    assert result["ok"] is False
    assert result["permissions"] == []
    assert SECRET_META_TOKEN not in str(result)


@pytest.mark.parametrize("status_code", [401, 500])
def test_meta_send_message_errors_do_not_leak_access_token(status_code: int) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": {"message": "fallo"}})

    adapter = _meta_adapter(handler)

    with pytest.raises(MetaAPIError) as exc_info:
        adapter.send_message(_outbound())

    text = str(exc_info.value)
    assert str(status_code) in text
    assert SECRET_META_TOKEN not in text
    assert SECRET_META_TOKEN not in repr(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_meta_send_message_invalid_response_raises_meta_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"messages": []})

    adapter = _meta_adapter(handler)

    with pytest.raises(MetaAPIError, match="messages"):
        adapter.send_message(_outbound())


def test_meta_download_media_performs_two_gets_and_returns_bytes_and_mime() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/v21.0/MEDIA-AUDIO-1":
            return httpx.Response(
                200,
                json={
                    "url": "https://lookaside.fbsbx.com/whatsapp/media/abc",
                    "mime_type": "audio/ogg",
                },
            )
        if str(request.url) == "https://lookaside.fbsbx.com/whatsapp/media/abc":
            return httpx.Response(200, content=b"OGG-AUDIO-BYTES")
        return httpx.Response(404)

    adapter = _meta_adapter(handler)

    audio_bytes, mime_type = adapter.download_media("MEDIA-AUDIO-1")

    assert audio_bytes == b"OGG-AUDIO-BYTES"
    assert mime_type == "audio/ogg"
    assert [request.method for request in captured] == ["GET", "GET"]
    assert str(captured[0].url) == "https://graph.facebook.com/v21.0/MEDIA-AUDIO-1"
    assert str(captured[1].url) == "https://lookaside.fbsbx.com/whatsapp/media/abc"
    for request in captured:
        assert request.headers["authorization"] == f"Bearer {SECRET_META_TOKEN}"


def test_meta_download_media_http_error_is_sanitized() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"message": "denegado"}})

    adapter = _meta_adapter(handler)

    with pytest.raises(MetaAPIError) as exc_info:
        adapter.download_media("MEDIA-AUDIO-1")

    assert SECRET_META_TOKEN not in str(exc_info.value)
    assert "403" in str(exc_info.value)


def _asr_adapter(handler: object) -> DeepSeekASRAdapter:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return DeepSeekASRAdapter(
        api_key=SECRET_DEEPSEEK_KEY,
        base_url="https://api.deepseek.com",
        model="deepseek-asr",
        timeout=5.0,
        http_client=client,
    )


def test_deepseek_asr_transcribe_sends_multipart_with_spanish_language() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"text": "Hola, quiero agendar una cita"})

    adapter = _asr_adapter(handler)

    text = adapter.transcribe(b"RIFF-AUDIO", "audio/ogg")

    assert text == "Hola, quiero agendar una cita"
    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.deepseek.com/v1/audio/transcriptions"
    assert request.headers["authorization"] == f"Bearer {SECRET_DEEPSEEK_KEY}"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    body = request.read()
    assert b'name="language"' in body
    assert b"\r\n\r\nes\r\n" in body
    assert b'name="model"' in body
    assert b"deepseek-asr" in body
    assert b'name="file"' in body
    assert b"audio/ogg" in body
    assert b"RIFF-AUDIO" in body


def test_deepseek_asr_timeout_raises_asr_timeout_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    adapter = _asr_adapter(handler)

    with pytest.raises(ASRTimeoutError) as exc_info:
        adapter.transcribe(b"RIFF-AUDIO", "audio/ogg")

    assert SECRET_DEEPSEEK_KEY not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize("status_code", [401, 500])
def test_deepseek_asr_http_error_raises_asr_error_without_key(status_code: int) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": "fallo"})

    adapter = _asr_adapter(handler)

    with pytest.raises(ASRError) as exc_info:
        adapter.transcribe(b"RIFF-AUDIO", "audio/ogg")

    assert not isinstance(exc_info.value, ASRTimeoutError)
    assert str(status_code) in str(exc_info.value)
    assert SECRET_DEEPSEEK_KEY not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_deepseek_asr_network_error_raises_asr_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin red", request=request)

    adapter = _asr_adapter(handler)

    with pytest.raises(ASRError) as exc_info:
        adapter.transcribe(b"RIFF-AUDIO", "audio/ogg")

    assert SECRET_DEEPSEEK_KEY not in str(exc_info.value)


def test_mock_audio_transcriber_is_deterministic() -> None:
    transcriber = MockAudioTranscriber()

    first = transcriber.transcribe(b"abc", "audio/ogg")
    second = transcriber.transcribe(b"abc", "audio/ogg")

    assert first == second
    assert first
    assert transcriber.calls == [(3, "audio/ogg"), (3, "audio/ogg")]


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "app_env": "local",
        "messaging_provider": "mock",
        "asr_provider": "mock",
        "meta_access_token": "",
        "meta_phone_number_id": "",
        "deepseek_api_key": "",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_settings_defaults_for_graph_and_asr() -> None:
    settings = _settings()

    assert settings.meta_graph_api_version == "v21.0"
    assert settings.meta_graph_base_url == "https://graph.facebook.com"
    assert settings.asr_provider == "mock"
    assert settings.deepseek_asr_model == "deepseek-asr"


def test_settings_require_meta_fields_when_provider_is_meta() -> None:
    with pytest.raises(ValueError, match="META_ACCESS_TOKEN"):
        _settings(messaging_provider="meta", meta_phone_number_id="PNID-1")
    with pytest.raises(ValueError, match="META_PHONE_NUMBER_ID"):
        _settings(messaging_provider="meta", meta_access_token="token")
    valid = _settings(
        messaging_provider="meta",
        meta_access_token="token",
        meta_phone_number_id="PNID-1",
    )
    assert valid.messaging_provider == "meta"


def test_build_messaging_gateway_respects_configuration() -> None:
    mock_gateway = build_messaging_gateway(_settings(messaging_provider="mock"))
    assert isinstance(mock_gateway, MockWhatsAppAdapter)

    meta_settings = _settings(
        messaging_provider="meta",
        meta_access_token=SECRET_META_TOKEN,
        meta_phone_number_id="PNID-1",
    )
    meta_gateway = build_messaging_gateway(meta_settings)
    assert isinstance(meta_gateway, MetaWhatsAppAdapter)
    assert isinstance(meta_gateway, object)
    meta_gateway.close()  # type: ignore[union-attr]

    with pytest.raises(ValueError, match="META_ACCESS_TOKEN"):
        build_messaging_gateway(
            SimpleNamespace(
                messaging_provider="meta",
                meta_access_token="",
                meta_phone_number_id="PNID-1",
            )
        )
    with pytest.raises(ValueError, match="META_PHONE_NUMBER_ID"):
        build_messaging_gateway(
            SimpleNamespace(
                messaging_provider="meta",
                meta_access_token="token",
                meta_phone_number_id="",
            )
        )


def test_build_audio_transcriber_respects_configuration() -> None:
    mock_transcriber = build_audio_transcriber(_settings(asr_provider="mock"))
    assert isinstance(mock_transcriber, MockAudioTranscriber)

    deepseek_transcriber = build_audio_transcriber(
        _settings(asr_provider="deepseek", deepseek_api_key=SECRET_DEEPSEEK_KEY)
    )
    assert isinstance(deepseek_transcriber, DeepSeekASRAdapter)
    deepseek_transcriber.close()  # type: ignore[union-attr]

    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        build_audio_transcriber(_settings(asr_provider="deepseek", deepseek_api_key=""))
