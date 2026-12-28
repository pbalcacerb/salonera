"""Configuración de la aplicación cargada desde variables de entorno."""

from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DATABASE_URL = "postgresql+psycopg://salon:salon_dev@localhost:5433/salonera"


class Settings(BaseSettings):
    """Ajustes de SalónAgente RD, con valores por defecto para desarrollo local."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: str = "local"
    database_url: str = DEFAULT_DATABASE_URL
    messaging_provider: str = "mock"
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4.1-flash-1017"
    deepseek_timeout_seconds: float = 30.0
    deepseek_asr_model: str = "deepseek-asr"
    llm_provider: str = "mock"
    asr_provider: Literal["mock", "deepseek"] = "mock"
    meta_verify_token: str = ""
    meta_access_token: str = ""
    meta_phone_number_id: str = ""
    meta_graph_api_version: str = "v21.0"
    meta_graph_base_url: str = "https://graph.facebook.com"
    admin_api_key: str = ""

    @model_validator(mode="after")
    def _validate_production_and_meta(self) -> "Settings":
        if self.app_env == "production" and not self.admin_api_key:
            raise ValueError("ADMIN_API_KEY es obligatorio cuando APP_ENV=production")
        if self.messaging_provider == "meta":
            if not self.meta_access_token:
                raise ValueError("META_ACCESS_TOKEN es obligatorio cuando MESSAGING_PROVIDER=meta")
            if not self.meta_phone_number_id:
                raise ValueError(
                    "META_PHONE_NUMBER_ID es obligatorio cuando MESSAGING_PROVIDER=meta"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    """Devuelve una instancia cacheada de Settings."""
    return Settings()
