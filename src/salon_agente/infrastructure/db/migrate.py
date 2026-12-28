"""Aplicador idempotente de migraciones SQL de SalónAgente RD."""

from pathlib import Path

from sqlalchemy import Engine, text

from salon_agente.infrastructure.db.connection import get_engine

MIGRATIONS_DIR = Path(__file__).resolve().parents[4] / "migrations"

CREATE_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def list_migration_files(migrations_dir: Path = MIGRATIONS_DIR) -> list[Path]:
    """Devuelve los archivos .sql de migración en orden lexicográfico."""
    return sorted(migrations_dir.glob("*.sql"))


def _applied_versions(engine: Engine) -> set[str]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT version FROM schema_migrations")).scalars()
        return set(rows)


def apply_pending_migrations(
    engine: Engine | None = None, migrations_dir: Path = MIGRATIONS_DIR
) -> list[str]:
    """Aplica solo las migraciones pendientes y devuelve sus versiones."""
    target = engine or get_engine()
    with target.begin() as conn:
        conn.exec_driver_sql(CREATE_SCHEMA_MIGRATIONS)

    applied = _applied_versions(target)
    newly_applied: list[str] = []
    for path in list_migration_files(migrations_dir):
        if path.name in applied:
            continue
        sql = path.read_text(encoding="utf-8")
        with target.begin() as conn:
            conn.exec_driver_sql(sql)
            conn.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                {"version": path.name},
            )
        newly_applied.append(path.name)
    return newly_applied


def main() -> None:
    """Punto de entrada CLI: python -m salon_agente.infrastructure.db.migrate."""
    applied = apply_pending_migrations()
    if applied:
        print("Migraciones aplicadas:", ", ".join(applied))
    else:
        print("Sin migraciones pendientes (esquema actualizado).")


if __name__ == "__main__":
    main()
