---
name: salonagente-architecture
description: Reglas invariantes de arquitectura de SalónAgente RD. Usar antes de crear o modificar tablas, consultas, casos de uso o endpoints.
---

# SalónAgente RD — Reglas Invariantes

## 1. Multi-tenancy estricto
- Toda tabla de negocio incluye `tenant_id UUID NOT NULL REFERENCES tenants(id)`.
- Toda consulta de repositorio DEBE filtrar por `tenant_id`, incluso en búsquedas por ID.
- Nunca se acepta `tenant_id` desde input no confiable sin resolverlo desde la sesión/credencial.

## 2. Capas
- `domain`: entidades y value objects puros (`dataclass`), sin FastAPI ni SQLAlchemy.
- `application`: casos de uso y puertos; orquesta dominio e infraestructura.
- `infrastructure`: base de datos (SQLAlchemy/psycopg), integraciones externas (WhatsApp, LLM).
- `api`: endpoints HTTP y webhooks; solo traduce entrada/salida.

## 3. Dinero
- Montos, precios, tasas y comisiones SIEMPRE en `Decimal` / `NUMERIC(10,2)` (tasas en `NUMERIC(5,4)`).
- Prohibido `float` para dinero; redondeo financiero con `ROUND_HALF_UP`.
- `estimated_cost_usd` usa `NUMERIC(10,4)`.

## 4. Calidad
- Complejidad ciclomática McCabe < 10 (`ruff` regla `C901`, máximo 10).
- Tests determinísticos; integración contra PostgreSQL 17 en Docker (`localhost:5433`).
- `ruff check .` sin errores y `pytest` 100% verde antes de cerrar una fase.

## 5. Control de versiones
- Prohibido ejecutar `git commit` o `git push`: lo hace exclusivamente el humano supervisor.
