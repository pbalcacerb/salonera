"""Conexión y sesiones de SQLAlchemy 2.x para PostgreSQL 17."""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from salon_agente.infrastructure.config import Settings, get_settings


def build_engine(settings: Settings | None = None) -> Engine:
    """Construye un engine SQLAlchemy a partir de settings.database_url."""
    resolved = settings or get_settings()
    return create_engine(resolved.database_url, pool_pre_ping=True, future=True)


@lru_cache
def get_engine() -> Engine:
    """Devuelve el engine compartido de la aplicación."""
    return build_engine()


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Devuelve la fábrica de sesiones ligada al engine compartido."""
    return sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Abre una sesión con commit/rollback automático."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
