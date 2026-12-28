"""Cliente ligero de DeepSeek compatible con el protocolo OpenAI /chat/completions."""

import json
from typing import Any
from uuid import uuid4

import httpx

from salon_agente.domain.agent import LLMResponse, ToolCall
from salon_agente.infrastructure.config import get_settings

DEFAULT_TIMEOUT_SECONDS = 30.0


class LLMError(Exception):
    """Error base del cliente LLM."""


class LLMConfigurationError(LLMError):
    """Configuración incompleta, por ejemplo API key ausente."""


class LLMTimeoutError(LLMError):
    """El proveedor LLM no respondió dentro del tiempo configurado."""


class LLMRequestError(LLMError):
    """Error de transporte o respuesta inválida del proveedor LLM."""


class DeepSeekClient:
    """Implementación de LLMClient contra DeepSeek usando httpx."""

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
        self._model = model or settings.deepseek_model
        self._timeout = timeout or settings.deepseek_timeout_seconds
        self._http = http_client or httpx.Client(timeout=httpx.Timeout(self._timeout))
        self._owns_client = http_client is None

    @property
    def endpoint(self) -> str:
        """URL final del endpoint de chat completions."""
        if self._base_url.endswith("/v1"):
            return f"{self._base_url}/chat/completions"
        return f"{self._base_url}/v1/chat/completions"

    def close(self) -> None:
        """Cierra el cliente HTTP si fue creado internamente."""
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> "DeepSeekClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _build_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.2,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        return payload

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise LLMConfigurationError("DEEPSEEK_API_KEY no está configurada")
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Envía una solicitud síncrona de chat completions a DeepSeek."""
        headers = self._headers()
        payload = self._build_payload(messages, tools)
        try:
            response = self._http.post(self.endpoint, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError("DeepSeek excedió el tiempo de espera") from exc
        except httpx.HTTPStatusError as exc:
            raise LLMRequestError(
                f"DeepSeek respondió con estado {exc.response.status_code}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMRequestError(f"Fallo al consultar DeepSeek: {exc}") from exc
        return parse_chat_completion(data)

    async def achat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Versión asíncrona ligera de chat completions."""
        headers = self._headers()
        payload = self._build_payload(messages, tools)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout)) as client:
                response = await client.post(self.endpoint, json=payload, headers=headers)
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError("DeepSeek excedió el tiempo de espera") from exc
        except httpx.HTTPStatusError as exc:
            raise LLMRequestError(
                f"DeepSeek respondió con estado {exc.response.status_code}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMRequestError(f"Fallo al consultar DeepSeek: {exc}") from exc
        return parse_chat_completion(data)


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_tool_call(raw: dict[str, Any]) -> ToolCall:
    function = raw.get("function") or {}
    return ToolCall(
        id=str(raw.get("id") or f"call_{uuid4().hex}"),
        name=str(function.get("name") or ""),
        arguments=_parse_arguments(function.get("arguments")),
    )


def parse_chat_completion(data: dict[str, Any]) -> LLMResponse:
    """Convierte la respuesta JSON de DeepSeek en LLMResponse."""
    choices = data.get("choices") or []
    if not choices:
        return LLMResponse(content=None, tool_calls=[])
    message = choices[0].get("message") or {}
    tool_calls = [_parse_tool_call(raw) for raw in message.get("tool_calls") or []]
    return LLMResponse(content=message.get("content"), tool_calls=tool_calls)
