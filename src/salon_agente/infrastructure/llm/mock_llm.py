"""Cliente LLM determinístico en memoria para desarrollo y pruebas locales."""

from collections.abc import Sequence
from copy import deepcopy
from typing import Any

from salon_agente.domain.agent import LLMResponse

DEFAULT_MOCK_REPLY = "¡Hola! ¿En qué te puedo ayudar hoy?"


class MockLLMClient:
    """Implementación de LLMClient que devuelve respuestas inyectadas en orden."""

    def __init__(
        self,
        responses: Sequence[LLMResponse] | None = None,
        *,
        default_response: LLMResponse | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._default = default_response or LLMResponse(content=DEFAULT_MOCK_REPLY)
        self._index = 0
        self.calls: list[dict[str, Any]] = []

    @property
    def call_count(self) -> int:
        """Cantidad de invocaciones realizadas al cliente."""
        return len(self.calls)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Registra la llamada y devuelve la siguiente respuesta de la secuencia."""
        self.calls.append({"messages": deepcopy(messages), "tools": deepcopy(tools)})
        if not self._responses:
            return self._default
        index = min(self._index, len(self._responses) - 1)
        self._index += 1
        return self._responses[index]
