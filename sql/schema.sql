-- Схема БД прототипа (SQLite 3, 3NF).
-- Целевая production-схема для PostgreSQL: docs/schema_postgres.sql

PRAGMA foreign_keys = ON;

-- 1. Единый мастер-каталог товаров
CREATE TABLE IF NOT EXISTS products (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sku         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL DEFAULT 'Общая',
    unit        TEXT NOT NULL DEFAULT 'шт',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 2. Площадки продаж
CREATE TABLE IF NOT EXISTS marketplaces (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE, -- 'ozon', 'wb'
    name        TEXT NOT NULL
);

-- 3. Маппинг внешних идентификаторов товаров на Ozon и Wildberries
CREATE TABLE IF NOT EXISTS marketplace_listings (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace_id       INTEGER NOT NULL REFERENCES marketplaces(id),
    product_id           INTEGER NOT NULL REFERENCES products(id),
    external_product_id  TEXT NOT NULL,
    external_offer_id    TEXT,
    barcode              TEXT,
    is_active            INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    UNIQUE (marketplace_id, external_product_id)
);

CREATE INDEX IF NOT EXISTS idx_listings_product ON marketplace_listings(product_id);

-- 4. Поступления (закупочные партии — основа FIFO)
CREATE TABLE IF NOT EXISTS receipts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_date   TEXT NOT NULL CHECK (
        length(receipt_date) = 10
        AND receipt_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    product_id     INTEGER NOT NULL REFERENCES products(id),
    quantity       INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost      INTEGER NOT NULL CHECK (unit_cost >= 0), -- в рублях; в prod: NUMERIC(14,2)
    supplier_name  TEXT NOT NULL DEFAULT 'Основной поставщик',
    comment        TEXT NOT NULL DEFAULT '',
    source         TEXT NOT NULL DEFAULT 'manual',
    external_id    TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_receipts_product_date ON receipts(product_id, receipt_date, id);

-- 5. Факты продаж (расходы хранятся только в financial_operations без дублирования)
CREATE TABLE IF NOT EXISTS sales (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_date       TEXT NOT NULL CHECK (
        length(sale_date) = 10
        AND sale_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    product_id      INTEGER NOT NULL REFERENCES products(id),
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    unit_price      INTEGER NOT NULL CHECK (unit_price >= 0),
    status          TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('completed', 'cancelled', 'returned')),
    comment         TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT 'manual',
    external_id     TEXT,
    revision        INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(sale_date, id);
CREATE INDEX IF NOT EXISTS idx_sales_product_date ON sales(product_id, sale_date, id);
CREATE INDEX IF NOT EXISTS idx_sales_marketplace ON sales(marketplace_id, sale_date);

-- 6. Списания партий FIFO (связь sale -> receipt; product_id не дублируется)
CREATE TABLE IF NOT EXISTS fifo_allocations (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id        INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    receipt_id     INTEGER NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    quantity       INTEGER NOT NULL CHECK (quantity > 0),
    unit_cost      INTEGER NOT NULL CHECK (unit_cost >= 0),
    total_cost     INTEGER GENERATED ALWAYS AS (quantity * unit_cost) STORED,
    calculated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (sale_id, receipt_id)
);

CREATE INDEX IF NOT EXISTS idx_fifo_receipt ON fifo_allocations(receipt_id);

-- Гарантируем, что партия и продажа относятся к одному и тому же товару
CREATE TRIGGER IF NOT EXISTS trg_fifo_same_product
BEFORE INSERT ON fifo_allocations
BEGIN
    SELECT RAISE(ABORT, 'FIFO allocation product mismatch between sale and receipt')
    WHERE (SELECT product_id FROM sales WHERE id = NEW.sale_id)
       != (SELECT product_id FROM receipts WHERE id = NEW.receipt_id);
END;

-- 7. Единый реестр финансовых операций (единственный источник правды по расходам и проводкам)
CREATE TABLE IF NOT EXISTS financial_operations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_date  TEXT NOT NULL CHECK (
        length(operation_date) = 10
        AND operation_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    op_type         TEXT NOT NULL CHECK (
        op_type IN ('purchase', 'revenue', 'cogs', 'commission', 'logistics', 'ads', 'storage', 'penalty', 'refund')
    ),
    amount          INTEGER NOT NULL, -- '+' поступление, '-' расход или списание
    sale_id         INTEGER REFERENCES sales(id) ON DELETE CASCADE,
    receipt_id      INTEGER REFERENCES receipts(id) ON DELETE CASCADE,
    marketplace_id  INTEGER REFERENCES marketplaces(id),
    product_id      INTEGER REFERENCES products(id),
    description     TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'system',
    external_id     TEXT,
    revision        INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id, op_type)
);

CREATE INDEX IF NOT EXISTS idx_finops_date_type ON financial_operations(operation_date, op_type);
CREATE INDEX IF NOT EXISTS idx_finops_sale ON financial_operations(sale_id);
CREATE INDEX IF NOT EXISTS idx_finops_receipt ON financial_operations(receipt_id);

-- 8. Возвраты (заложены в модель для следующего этапа)
CREATE TABLE IF NOT EXISTS returns (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    return_date    TEXT NOT NULL CHECK (
        length(return_date) = 10
        AND return_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    sale_id        INTEGER REFERENCES sales(id),
    marketplace_id INTEGER NOT NULL REFERENCES marketplaces(id),
    product_id     INTEGER NOT NULL REFERENCES products(id),
    quantity       INTEGER NOT NULL CHECK (quantity > 0),
    refund_amount  INTEGER NOT NULL CHECK (refund_amount >= 0),
    restockable    INTEGER NOT NULL DEFAULT 1 CHECK (restockable IN (0, 1)),
    source         TEXT NOT NULL DEFAULT 'manual',
    external_id    TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id)
);

-- 9. Журнал синхронизации с API маркетплейсов
CREATE TABLE IF NOT EXISTS sync_logs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace    TEXT NOT NULL,
    started_at     TEXT NOT NULL DEFAULT (datetime('now')),
    received_count INTEGER NOT NULL DEFAULT 0 CHECK (received_count >= 0),
    inserted_count INTEGER NOT NULL DEFAULT 0 CHECK (inserted_count >= 0),
    updated_count  INTEGER NOT NULL DEFAULT 0 CHECK (updated_count >= 0),
    skipped_count  INTEGER NOT NULL DEFAULT 0 CHECK (skipped_count >= 0),
    status         TEXT NOT NULL CHECK (status IN ('success', 'partial', 'error')),
    details        TEXT NOT NULL DEFAULT ''
);

-- 10. Каноническое представление продаж с FIFO-себестоимостью и расходами из ledger
-- Все отчётные запросы в sql/reports.sql опираются на эту view без дублирования логики.
CREATE VIEW IF NOT EXISTS v_sales_pnl AS
WITH sale_cogs AS (
    SELECT sale_id, SUM(total_cost) AS cogs
    FROM fifo_allocations
    GROUP BY sale_id
),
sale_expenses AS (
    SELECT
        sale_id,
        SUM(CASE WHEN op_type = 'commission' THEN -amount ELSE 0 END) AS commission_amount,
        SUM(CASE WHEN op_type = 'logistics'  THEN -amount ELSE 0 END) AS logistics_amount,
        SUM(CASE WHEN op_type = 'ads'        THEN -amount ELSE 0 END) AS ads_amount,
        SUM(CASE WHEN op_type IN ('storage', 'penalty') THEN -amount ELSE 0 END) AS other_expenses_amount
    FROM financial_operations
    WHERE sale_id IS NOT NULL
    GROUP BY sale_id
)
SELECT
    s.id,
    s.sale_date,
    s.marketplace_id,
    m.code                                                              AS marketplace_code,
    m.name                                                              AS marketplace_name,
    s.product_id,
    p.sku,
    p.name                                                              AS product_name,
    s.quantity,
    s.unit_price,
    s.quantity * s.unit_price                                           AS revenue,
    COALESCE(sc.cogs, 0)                                                AS cogs,
    s.quantity * s.unit_price - COALESCE(sc.cogs, 0)                    AS gross_profit,
    COALESCE(se.commission_amount, 0)                                   AS commission_amount,
    COALESCE(se.logistics_amount, 0)                                    AS logistics_amount,
    COALESCE(se.ads_amount, 0)                                          AS ads_amount,
    COALESCE(se.other_expenses_amount, 0)                               AS other_expenses_amount,
    COALESCE(se.commission_amount, 0)
        + COALESCE(se.logistics_amount, 0)
        + COALESCE(se.ads_amount, 0)
        + COALESCE(se.other_expenses_amount, 0)                         AS total_expenses,
    s.quantity * s.unit_price
        - COALESCE(sc.cogs, 0)
        - (
            COALESCE(se.commission_amount, 0)
            + COALESCE(se.logistics_amount, 0)
            + COALESCE(se.ads_amount, 0)
            + COALESCE(se.other_expenses_amount, 0)
        )                                                               AS net_profit,
    CASE
        WHEN s.quantity * s.unit_price = 0 THEN 0.0
        ELSE ROUND(
            100.0 * (
                s.quantity * s.unit_price
                - COALESCE(sc.cogs, 0)
                - (
                    COALESCE(se.commission_amount, 0)
                    + COALESCE(se.logistics_amount, 0)
                    + COALESCE(se.ads_amount, 0)
                    + COALESCE(se.other_expenses_amount, 0)
                )
            ) / (s.quantity * s.unit_price),
            2
        )
    END                                                                 AS margin_pct,
    s.status,
    s.source,
    s.external_id,
    s.revision,
    s.comment
FROM sales s
JOIN marketplaces m ON m.id = s.marketplace_id
JOIN products p ON p.id = s.product_id
LEFT JOIN sale_cogs sc ON sc.sale_id = s.id
LEFT JOIN sale_expenses se ON se.sale_id = s.id;
