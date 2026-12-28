# Checklist de despliegue — SalónAgente RD

## 1. Base de datos (PostgreSQL 17 en AWS Amplify Gen 3)

1. Aprovisionar PostgreSQL 17 en AWS Amplify Gen 3 y permitir acceso desde Render (IP/SSL).
2. Aplicar migraciones: `python -m salon_agente.infrastructure.db.migrate`.
3. Opcional en ambiente de demo: cargar seed idempotente
   `python -m salon_agente.infrastructure.db.seed_local`.

## 2. Servicio en Render

1. Crear Web Service desde el repositorio; Render detecta el `Dockerfile`.
2. Health check path: `/health`.
3. Configurar variables de entorno obligatorias:
   - `APP_ENV=production`
   - `DATABASE_URL=postgresql+psycopg://...` (PostgreSQL 17 de Amplify)
   - `ADMIN_API_KEY=<secreto largo>` (obligatorio en producción)
   - `MESSAGING_PROVIDER=meta`
   - `LLM_PROVIDER=deepseek`
   - `DEEPSEEK_API_KEY=<clave>`
   - `META_VERIFY_TOKEN=<token elegido>`
   - `META_ACCESS_TOKEN=<token de Meta>`
   - `META_PHONE_NUMBER_ID=<phone number id de +18292972020>`
   - `PORT` (Render lo inyecta; el contenedor usa `${PORT:-8000}`)
4. Verificar `GET /health` y `GET /admin/tenants/{id}/usage?year=YYYY&month=MM`
   con header `X-Admin-Api-Key`.

## 3. Activar Meta WhatsApp Cloud API (+18292972020)

1. En Meta for Developers, vincular el número `+18292972020` a la app de WhatsApp.
2. Suscribir el webhook a `https://<host-render>/webhooks/whatsapp` con el mismo
   `META_VERIFY_TOKEN`; verificar el challenge.
3. Generar un token permanente de System User y copiarlo en `META_ACCESS_TOKEN`.
4. Copiar el `phone_number_id` de `+18292972020` en `META_PHONE_NUMBER_ID` y en el
   tenant correspondiente (`tenants.phone_number_id`).
5. Enviar un mensaje de prueba desde el número de la dueña y confirmar el carril B.
6. Configurar los jobs programados (o cron externo en Render) para ejecutar
   `send_upcoming_reminders` y `send_daily_close_to_owners`.
