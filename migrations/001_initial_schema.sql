-- SalónAgente RD — Fase 1: Esquema DDL multi-tenant (PostgreSQL 17 puro)
-- Compatible con AWS Amplify Gen 3 (PostgreSQL gestionado).

CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 1. tenants
CREATE TABLE tenants (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    phone_number_id TEXT NOT NULL UNIQUE,
    owner_phone_e164 TEXT,
    monthly_wa_utility_quota INT NOT NULL DEFAULT 250 CHECK (monthly_wa_utility_quota >= 0),
    monthly_wa_marketing_quota INT NOT NULL DEFAULT 15 CHECK (monthly_wa_marketing_quota >= 0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. staff
CREATE TABLE staff (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,
    phone_e164 TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'STYLIST' CHECK (role IN ('OWNER', 'STYLIST')),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_staff_tenant_phone UNIQUE (tenant_id, phone_e164)
);

-- 3. services
CREATE TABLE services (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    price_min NUMERIC(10, 2) NOT NULL CHECK (price_min >= 0),
    price_max NUMERIC(10, 2) NOT NULL CHECK (price_max >= price_min),
    is_chemical BOOLEAN NOT NULL DEFAULT FALSE,
    commission_rate_salon_product NUMERIC(5, 4) NOT NULL DEFAULT 0.5000
        CHECK (commission_rate_salon_product >= 0 AND commission_rate_salon_product <= 1),
    commission_rate_stylist_product NUMERIC(5, 4) NOT NULL DEFAULT 0.6000
        CHECK (commission_rate_stylist_product >= 0 AND commission_rate_stylist_product <= 1),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 4. appointments
CREATE TABLE appointments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    staff_id UUID NOT NULL REFERENCES staff(id) ON DELETE RESTRICT,
    service_id UUID REFERENCES services(id) ON DELETE SET NULL,
    client_name TEXT,
    client_phone_e164 TEXT,
    starts_at TIMESTAMPTZ NOT NULL,
    ends_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'CONFIRMED', 'COMPLETED', 'CANCELLED', 'NO_SHOW')),
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_appointments_time_range CHECK (ends_at > starts_at),
    CONSTRAINT excl_appointments_staff_overlap
        EXCLUDE USING gist (
            tenant_id WITH =,
            staff_id WITH =,
            tstzrange(starts_at, ends_at, '[)') WITH &&
        ) WHERE (status IN ('PENDING', 'CONFIRMED'))
);

-- 5. transactions
CREATE TABLE transactions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    staff_id UUID REFERENCES staff(id) ON DELETE SET NULL,
    appointment_id UUID REFERENCES appointments(id) ON DELETE SET NULL,
    client_name TEXT,
    description TEXT,
    total_amount NUMERIC(10, 2) NOT NULL CHECK (total_amount >= 0),
    status TEXT NOT NULL DEFAULT 'PENDING_CONFIRM'
        CHECK (status IN ('PENDING_CONFIRM', 'CONFIRMED', 'VOIDED')),
    product_source TEXT NOT NULL DEFAULT 'SALON'
        CHECK (product_source IN ('SALON', 'STYLIST')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 6. payment_splits
CREATE TABLE payment_splits (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    transaction_id UUID NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    method TEXT NOT NULL
        CHECK (method IN (
            'CASH', 'TRANSFER_BANRESERVAS', 'TRANSFER_POPULAR',
            'TRANSFER_BHD', 'CARD', 'CREDIT_FIADO'
        )),
    amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
    reference TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 7. commissions
CREATE TABLE commissions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    transaction_id UUID NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    staff_id UUID NOT NULL REFERENCES staff(id) ON DELETE RESTRICT,
    base_amount NUMERIC(10, 2) NOT NULL CHECK (base_amount >= 0),
    rate NUMERIC(5, 4) NOT NULL CHECK (rate >= 0 AND rate <= 1),
    amount NUMERIC(10, 2) NOT NULL CHECK (amount >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_commissions_tenant_transaction_staff
        UNIQUE (tenant_id, transaction_id, staff_id)
);

-- 8. wa_message_log
CREATE TABLE wa_message_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    meta_message_id TEXT NOT NULL UNIQUE,
    direction TEXT NOT NULL DEFAULT 'OUTBOUND' CHECK (direction IN ('INBOUND', 'OUTBOUND')),
    recipient_phone_e164 TEXT,
    category TEXT NOT NULL CHECK (category IN ('SERVICE', 'UTILITY', 'MARKETING')),
    status TEXT,
    estimated_cost_usd NUMERIC(10, 4) NOT NULL DEFAULT 0 CHECK (estimated_cost_usd >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Índices compuestos (prefijo tenant_id)
CREATE INDEX idx_staff_tenant_role_active ON staff (tenant_id, role, is_active);
CREATE INDEX idx_services_tenant_active ON services (tenant_id, is_active);
CREATE INDEX idx_appointments_tenant_staff_starts ON appointments (tenant_id, staff_id, starts_at);
CREATE INDEX idx_appointments_tenant_starts ON appointments (tenant_id, starts_at);
CREATE INDEX idx_appointments_tenant_status ON appointments (tenant_id, status);
CREATE INDEX idx_transactions_tenant_status_created
    ON transactions (tenant_id, status, created_at DESC);
CREATE INDEX idx_transactions_tenant_staff_created
    ON transactions (tenant_id, staff_id, created_at DESC);
CREATE INDEX idx_payment_splits_tenant_transaction ON payment_splits (tenant_id, transaction_id);
CREATE INDEX idx_commissions_tenant_staff_created ON commissions (tenant_id, staff_id, created_at DESC);
CREATE INDEX idx_commissions_tenant_transaction ON commissions (tenant_id, transaction_id);
CREATE INDEX idx_wa_message_log_tenant_category_created
    ON wa_message_log (tenant_id, category, created_at DESC);
