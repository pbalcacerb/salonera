"""Configuración de la aplicación cargada desde variables de entorno."""

from functools import lru_cache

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


@lru_cache
def get_settings() -> Settings:
    """Devuelve una instancia cacheada de Settings."""
    return Settings()
