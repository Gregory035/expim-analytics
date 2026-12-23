-- Целевая production-схема EXPIM Analytics (PostgreSQL 15+, 3NF).
-- Соответствует схеме прототипа sql/schema.sql и расширяется под налоги, возвраты,
-- хранение, штрафы, staging API и предагрегированные витрины.

CREATE TABLE products (
    id          BIGSERIAL PRIMARY KEY,
    sku         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL DEFAULT 'Общая',
    unit        TEXT NOT NULL DEFAULT 'шт',
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE marketplaces (
    id          BIGSERIAL PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE, -- 'ozon', 'wb'
    name        TEXT NOT NULL
);

CREATE TABLE marketplace_listings (
    id                   BIGSERIAL PRIMARY KEY,
    marketplace_id       BIGINT NOT NULL REFERENCES marketplaces(id),
    product_id           BIGINT NOT NULL REFERENCES products(id),
    external_product_id  TEXT NOT NULL,
    external_offer_id    TEXT,
    barcode              TEXT,
    is_active            BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (marketplace_id, external_product_id)
);

CREATE INDEX idx_listings_product ON marketplace_listings(product_id);
CREATE INDEX idx_listings_barcode ON marketplace_listings(barcode) WHERE barcode IS NOT NULL;

-- Staging сырых ответов API Ozon/WB (идемпотентность и разбор расхождений)
CREATE TABLE raw_marketplace_events (
    id             BIGSERIAL PRIMARY KEY,
    source         TEXT NOT NULL,         -- 'ozon_api', 'wb_api'
    event_type     TEXT NOT NULL,         -- 'posting', 'finance_row', 'ads_stat', 'return'
    external_id    TEXT NOT NULL,
    payload        JSONB NOT NULL,
    payload_hash   TEXT NOT NULL,
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at   TIMESTAMPTZ,
    process_error  TEXT,
    UNIQUE (source, event_type, external_id, payload_hash)
);

CREATE INDEX idx_raw_events_unprocessed ON raw_marketplace_events(fetched_at) WHERE processed_at IS NULL;

-- Закупочные партии (основа FIFO)
CREATE TABLE receipts (
    id              BIGSERIAL PRIMARY KEY,
    receipt_date    DATE NOT NULL,
    product_id      BIGINT NOT NULL REFERENCES products(id),
    warehouse_code  TEXT NOT NULL DEFAULT 'main',
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost       NUMERIC(14,2) NOT NULL CHECK (unit_cost >= 0),
    landed_extra    NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (landed_extra >= 0),
    supplier_name   TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'manual',
    external_id     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source, external_id)
);

CREATE INDEX idx_receipts_fifo ON receipts(product_id, receipt_date, id);

-- Продажи (без дублирования расходов: все начисления и удержания живут в financial_operations)
CREATE TABLE sales (
    id              BIGSERIAL PRIMARY KEY,
    sale_date       DATE NOT NULL,
    marketplace_id  BIGINT NOT NULL REFERENCES marketplaces(id),
    product_id      BIGINT NOT NULL REFERENCES products(id),
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    unit_price      NUMERIC(14,2) NOT NULL CHECK (unit_price >= 0),
    status          TEXT NOT NULL CHECK (status IN ('completed', 'cancelled', 'returned')),
    comment         TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL,
    external_id     TEXT,
    revision        INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source, external_id)
);

CREATE INDEX idx_sales_date_mp ON sales(sale_date, marketplace_id) WHERE status = 'completed';
CREATE INDEX idx_sales_product_date ON sales(product_id, sale_date, id) WHERE status = 'completed';

-- Материализованные списания партий FIFO (product_id не дублируется)
CREATE TABLE fifo_allocations (
    id              BIGSERIAL PRIMARY KEY,
    sale_id         BIGINT NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    receipt_id      BIGINT NOT NULL REFERENCES receipts(id),
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost       NUMERIC(14,2) NOT NULL CHECK (unit_cost >= 0),
    total_cost      NUMERIC(14,2) GENERATED ALWAYS AS (quantity * unit_cost) STORED,
    calculated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (sale_id, receipt_id)
);

CREATE INDEX idx_fifo_receipt ON fifo_allocations(receipt_id);

-- Возвраты
CREATE TABLE returns (
    id             BIGSERIAL PRIMARY KEY,
    return_date    DATE NOT NULL,
    sale_id        BIGINT REFERENCES sales(id),
    marketplace_id BIGINT NOT NULL REFERENCES marketplaces(id),
    product_id     BIGINT NOT NULL REFERENCES products(id),
    quantity       INTEGER NOT NULL CHECK (quantity > 0),
    refund_amount  NUMERIC(14,2) NOT NULL CHECK (refund_amount >= 0),
    restockable    BOOLEAN NOT NULL DEFAULT TRUE,
    source         TEXT NOT NULL,
    external_id    TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source, external_id)
);

-- Единый финансовый журнал (Ledger).
-- Для закрытых периодов корректировки оформляются сторнирующей проводкой (supersedes_id).
CREATE TABLE financial_operations (
    id              BIGSERIAL PRIMARY KEY,
    operation_date  DATE NOT NULL,
    period_month    DATE GENERATED ALWAYS AS (date_trunc('month', operation_date)::date) STORED,
    op_type         TEXT NOT NULL CHECK (
        op_type IN (
            'purchase', 'revenue', 'cogs', 'commission', 'logistics',
            'ads', 'storage', 'penalty', 'refund', 'tax', 'opex'
        )
    ),
    amount          NUMERIC(14,2) NOT NULL,
    sale_id         BIGINT REFERENCES sales(id),
    receipt_id      BIGINT REFERENCES receipts(id),
    marketplace_id  BIGINT REFERENCES marketplaces(id),
    product_id      BIGINT REFERENCES products(id),
    description     TEXT NOT NULL,
    source          TEXT NOT NULL,
    external_id     TEXT,
    revision        INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    supersedes_id   BIGINT REFERENCES financial_operations(id),
    is_current      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source, external_id, op_type, revision)
);

CREATE INDEX idx_finops_reporting
    ON financial_operations(operation_date, op_type, marketplace_id, product_id)
    WHERE is_current = TRUE;

-- Предагрегированная витрина для быстрых дашбордов (< 1 сек)
CREATE TABLE daily_product_metrics (
    metric_date     DATE NOT NULL,
    marketplace_id  BIGINT NOT NULL REFERENCES marketplaces(id),
    product_id      BIGINT NOT NULL REFERENCES products(id),
    units_sold      INTEGER NOT NULL,
    revenue         NUMERIC(14,2) NOT NULL,
    cogs_fifo       NUMERIC(14,2) NOT NULL,
    commission      NUMERIC(14,2) NOT NULL,
    logistics       NUMERIC(14,2) NOT NULL,
    ads             NUMERIC(14,2) NOT NULL,
    other_expenses  NUMERIC(14,2) NOT NULL DEFAULT 0,
    net_profit      NUMERIC(14,2) NOT NULL,
    refreshed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (metric_date, marketplace_id, product_id)
);

-- Outbox для подключения новых модулей (уведомления, автозакупки, ИИ-ассистенты)
CREATE TABLE outbox_events (
    id              BIGSERIAL PRIMARY KEY,
    event_type      TEXT NOT NULL,
    aggregate_type  TEXT NOT NULL,
    aggregate_id    BIGINT NOT NULL,
    payload         JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    published_at    TIMESTAMPTZ
);

CREATE INDEX idx_outbox_pending ON outbox_events(created_at) WHERE published_at IS NULL;
