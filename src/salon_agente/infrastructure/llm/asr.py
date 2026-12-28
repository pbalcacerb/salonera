"""Adaptadores de transcripción de audio (ASR) para SalónAgente RD."""

import httpx

from salon_agente.infrastructure.config import get_settings

DEFAULT_ASR_TIMEOUT_SECONDS = 30.0
DEFAULT_MOCK_TRANSCRIPT = "Transcripción simulada de nota de voz"
_MIME_EXTENSIONS: dict[str, str] = {
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
}


class ASRError(Exception):
    """Error base al consultar el servicio de transcripción."""


class ASRTimeoutError(ASRError):
    """El proveedor ASR no respondió dentro del tiempo configurado."""


class MockAudioTranscriber:
    """Transcripción determinística en memoria para desarrollo y pruebas."""

    def __init__(self, transcript: str = DEFAULT_MOCK_TRANSCRIPT) -> None:
        self._transcript = transcript
        self.calls: list[tuple[int, str]] = []

    def transcribe(self, audio_bytes: bytes, mime_type: str) -> str:
        """Registra la llamada y devuelve siempre un texto determinístico."""
        self.calls.append((len(audio_bytes), mime_type))
        return self._transcript


class DeepSeekASRAdapter:
    """Implementación de AudioTranscriber contra el endpoint ASR de DeepSeek."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        settings = get_settings()
        self._api_key = settings.deepseek_api_key if api_key is None else api_key
        self._base_url = (base_url or settings.deepseek_base_url).rstrip("/")
        self._model = model or settings.deepseek_asr_model
        resolved_timeout = timeout if timeout is not None else settings.deepseek_timeout_seconds
        self._timeout = resolved_timeout or DEFAULT_ASR_TIMEOUT_SECONDS
        self._http = http_client or httpx.Client(timeout=httpx.Timeout(self._timeout))
        self._owns_client = http_client is None

    @property
    def endpoint(self) -> str:
        """URL final del endpoint de transcripciones."""
        if self._base_url.endswith("/v1"):
            return f"{self._base_url}/audio/transcriptions"
        return f"{self._base_url}/v1/audio/transcriptions"

    def close(self) -> None:
        """Cierra el cliente HTTP si fue creado internamente."""
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> "DeepSeekASRAdapter":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise ASRError("DEEPSEEK_API_KEY no está configurada")
        return {"Authorization": f"Bearer {self._api_key}"}

    def _filename(self, mime_type: str) -> str:
        clean_mime = mime_type.split(";", 1)[0].strip().lower()
        extension = _MIME_EXTENSIONS.get(clean_mime, "ogg")
        return f"audio.{extension}"

    def transcribe(self, audio_bytes: bytes, mime_type: str) -> str:
        """Envía el audio como multipart/form-data y devuelve el texto transcrito."""
        headers = self._headers()
        files = {"file": (self._filename(mime_type), audio_bytes, mime_type)}
        data = {"model": self._model, "language": "es"}
        try:
            response = self._http.post(
                self.endpoint,
                headers=headers,
                files=files,
                data=data,
                timeout=self._timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.TimeoutException:
            raise ASRTimeoutError("DeepSeek ASR excedió el tiempo de espera") from None
        except httpx.HTTPStatusError as exc:
            raise ASRError(
                f"DeepSeek ASR respondió con estado {exc.response.status_code}"
            ) from None
        except httpx.HTTPError:
            raise ASRError("Fallo de red al consultar DeepSeek ASR") from None
        except ValueError:
            raise ASRError("Respuesta de DeepSeek ASR no es JSON válido") from None
        return self._extract_text(payload)

    @staticmethod
    def _extract_text(payload: object) -> str:
        if not isinstance(payload, dict):
            raise ASRError("Respuesta de DeepSeek ASR con formato inválido")
        text = payload.get("text")
        if not isinstance(text, str):
            raise ASRError("Respuesta de DeepSeek ASR sin campo text")
        return text
