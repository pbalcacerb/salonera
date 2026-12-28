"""Puertos y modelos puros del motor agéntico de SalónAgente RD."""

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Invocación de herramienta solicitada por el modelo."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """Respuesta normalizada de un proveedor LLM."""

    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLMClient(Protocol):
    """Puerto de chat con soporte de tool calling."""

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Envía la conversación y devuelve texto y/o tool calls."""
        ...


class AudioTranscriber(Protocol):
    """Puerto de transcripción de notas de voz a texto."""

    def transcribe(self, audio_bytes: bytes, mime_type: str) -> str:
        """Transcribe un audio y devuelve el texto reconocido."""
        ...
