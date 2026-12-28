"""Configuración de la aplicación cargada desde variables de entorno."""

from functools import lru_cache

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
    llm_provider: str = "mock"
    meta_verify_token: str = ""
    meta_access_token: str = ""
    meta_phone_number_id: str = ""
    admin_api_key: str = ""

    @model_validator(mode="after")
    def _require_admin_key_in_production(self) -> "Settings":
        if self.app_env == "production" and not self.admin_api_key:
            raise ValueError("ADMIN_API_KEY es obligatorio cuando APP_ENV=production")
        return self


@lru_cache
def get_settings() -> Settings:
    """Devuelve una instancia cacheada de Settings."""
    return Settings()
