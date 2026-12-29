"""Adaptador real de WhatsApp Cloud API (Meta Graph API) usando httpx."""

from typing import Any
from uuid import uuid4

import httpx

from salon_agente.domain.messaging import OutboundMessage
from salon_agente.infrastructure.config import get_settings

DEFAULT_TIMEOUT_SECONDS = 30.0


class MetaAPIError(Exception):
    """Error de comunicación o respuesta inválida de Meta Graph API.

    Nunca incluye tokens ni cabeceras de autorización en su mensaje.
    """


class MetaWhatsAppAdapter:
    """Implementación de MessagingGateway contra la API de WhatsApp Cloud."""

    def __init__(
        self,
        access_token: str | None = None,
        phone_number_id: str | None = None,
        api_version: str | None = None,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        http_client: httpx.Client | None = None,
    ) -> None:
        settings = get_settings()
        self._access_token = settings.meta_access_token if access_token is None else access_token
        self._phone_number_id = (
            settings.meta_phone_number_id if phone_number_id is None else phone_number_id
        )
        version = api_version or settings.meta_graph_api_version
        base = base_url or settings.meta_graph_base_url
        self._api_version = version.strip("/")
        self._base_url = base.rstrip("/")
        self._timeout = timeout
        self._http = http_client or httpx.Client(timeout=httpx.Timeout(timeout))
        self._owns_client = http_client is None

    def close(self) -> None:
        """Cierra el cliente HTTP si fue creado internamente."""
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> "MetaWhatsAppAdapter":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token}"}

    def _graph_url(self, path: str) -> str:
        return f"{self._base_url}/{self._api_version}/{path.lstrip('/')}"

    def send_message(self, msg: OutboundMessage) -> str:
        """Envía un mensaje de texto y devuelve el id asignado por Meta."""
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": msg.to_phone,
            "type": "text",
            "text": {"body": msg.text},
        }
        return self._send_payload(payload)

    def send_template(
        self,
        to_phone: str,
        template_name: str,
        language_code: str,
        body_params: list[str],
        idempotency_key: str | None = None,
    ) -> str:
        """Envía un mensaje de plantilla (p. ej. UTILITY fuera de la ventana de 24 h)."""
        template: dict[str, Any] = {
            "name": template_name,
            "language": {"code": language_code},
        }
        if body_params:
            template["components"] = [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": param} for param in body_params],
                }
            ]
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": to_phone,
            "type": "template",
            "template": template,
        }
        return self._send_payload(payload, idempotency_key)

    def check_token_health(self) -> dict[str, Any]:
        """Consulta /me/permissions y devuelve los permisos activos sin exponer el token."""
        url = self._graph_url("me/permissions")
        try:
            response = self._request("GET", url, headers=self._auth_headers())
            data = self._json_object(response)
        except MetaAPIError as exc:
            return {
                "ok": False,
                "permissions": [],
                "error": self._sanitize_error(str(exc)),
            }
        except Exception:
            return {
                "ok": False,
                "permissions": [],
                "error": "Error inesperado al consultar permisos de Meta",
            }
        return {"ok": True, "permissions": self._extract_granted_permissions(data)}

    def _send_payload(self, payload: dict[str, Any], idempotency_key: str | None = None) -> str:
        url = self._graph_url(f"{self._phone_number_id}/messages")
        headers = {
            **self._auth_headers(),
            "Content-Type": "application/json",
            "X-FB-Idempotency-Key": idempotency_key or str(uuid4()),
        }
        response = self._request("POST", url, headers=headers, json=payload)
        data = self._json_object(response)
        message_id = self._extract_message_id(data)
        if not message_id:
            raise MetaAPIError("Respuesta de Meta sin messages[0].id")
        return message_id

    def _sanitize_error(self, message: str) -> str:
        if self._access_token:
            return message.replace(self._access_token, "***")
        return message

    @staticmethod
    def _extract_granted_permissions(data: dict[str, Any]) -> list[str]:
        entries = data.get("data")
        if not isinstance(entries, list):
            return []
        permissions: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("status") != "granted":
                continue
            permission = entry.get("permission")
            if isinstance(permission, str) and permission:
                permissions.append(permission)
        return permissions

    def download_media(self, media_id: str) -> tuple[bytes, str]:
        """Obtiene la URL temporal de un medio y descarga sus bytes con su MIME type."""
        metadata_url = self._graph_url(media_id)
        metadata_response = self._request("GET", metadata_url, headers=self._auth_headers())
        metadata = self._json_object(metadata_response)
        media_url = metadata.get("url")
        mime_type = metadata.get("mime_type")
        if not isinstance(media_url, str) or not media_url:
            raise MetaAPIError("Respuesta de Meta sin url de medio")
        if not isinstance(mime_type, str) or not mime_type:
            raise MetaAPIError("Respuesta de Meta sin mime_type de medio")
        media_response = self._request("GET", media_url, headers=self._auth_headers())
        return media_response.content, mime_type

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._http.request(method, url, timeout=self._timeout, **kwargs)
            response.raise_for_status()
        except httpx.TimeoutException:
            raise MetaAPIError("Meta Graph API excedió el tiempo de espera") from None
        except httpx.HTTPStatusError as exc:
            raise MetaAPIError(
                f"Meta Graph API respondió con estado {exc.response.status_code}"
            ) from None
        except httpx.HTTPError:
            raise MetaAPIError("Fallo de red al consultar Meta Graph API") from None
        return response

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError:
            raise MetaAPIError("Respuesta de Meta no es JSON válido") from None
        if not isinstance(data, dict):
            raise MetaAPIError("Respuesta de Meta con formato inválido")
        return data

    @staticmethod
    def _extract_message_id(data: dict[str, Any]) -> str:
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages:
            return ""
        first = messages[0]
        if not isinstance(first, dict):
            return ""
        message_id = first.get("id")
        return message_id if isinstance(message_id, str) else ""
