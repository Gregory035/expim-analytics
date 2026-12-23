-- Отчётные SQL-запросы EXPIM Analytics (SQLite).
-- Исполняются напрямую из app/analytics.py поверх представления v_sales_pnl.

-- [QUERY: kpi_summary]
-- Сводный P&L за период [:date_from, :date_to]
SELECT
    COUNT(*)                                        AS sales_count,
    COALESCE(SUM(quantity), 0)                      AS units_sold,
    COALESCE(SUM(revenue), 0)                       AS revenue,
    COALESCE(SUM(cogs), 0)                          AS cogs,
    COALESCE(SUM(gross_profit), 0)                  AS gross_profit,
    COALESCE(SUM(commission_amount), 0)             AS commission,
    COALESCE(SUM(logistics_amount), 0)              AS logistics,
    COALESCE(SUM(ads_amount), 0)                    AS ads,
    COALESCE(SUM(other_expenses_amount), 0)         AS other_expenses,
    COALESCE(SUM(total_expenses), 0)                AS total_expenses,
    COALESCE(SUM(net_profit), 0)                    AS net_profit,
    CASE
        WHEN COALESCE(SUM(revenue), 0) = 0 THEN 0.0
        ELSE ROUND(100.0 * SUM(net_profit) / SUM(revenue), 2)
    END                                             AS margin_pct,
    CASE
        WHEN COALESCE(SUM(revenue), 0) = 0 THEN 0.0
        ELSE ROUND(100.0 * SUM(gross_profit) / SUM(revenue), 2)
    END                                             AS gross_margin_pct
FROM v_sales_pnl
WHERE status = 'completed'
  AND sale_date BETWEEN :date_from AND :date_to;

-- [QUERY: by_product]
-- Эффективность товаров за период и оценка FIFO-остатков на дату :date_to
WITH period_sales AS (
    SELECT
        product_id,
        COUNT(*)                  AS sales_count,
        SUM(quantity)             AS units_sold,
        SUM(revenue)              AS revenue,
        SUM(cogs)                 AS cogs,
        SUM(gross_profit)         AS gross_profit,
        SUM(commission_amount)    AS commission,
        SUM(logistics_amount)     AS logistics,
        SUM(ads_amount)           AS ads,
        SUM(total_expenses)       AS total_expenses,
        SUM(net_profit)           AS net_profit
    FROM v_sales_pnl
    WHERE status = 'completed'
      AND sale_date BETWEEN :date_from AND :date_to
    GROUP BY product_id
),
allocated_as_of AS (
    SELECT fa.receipt_id, SUM(fa.quantity) AS qty_allocated
    FROM fifo_allocations fa
    JOIN sales s ON s.id = fa.sale_id
    WHERE s.status = 'completed'
      AND s.sale_date <= :date_to
    GROUP BY fa.receipt_id
),
stock_as_of AS (
    SELECT
        r.product_id,
        SUM(r.quantity - COALESCE(a.qty_allocated, 0))                AS stock_qty,
        SUM((r.quantity - COALESCE(a.qty_allocated, 0)) * r.unit_cost) AS stock_value
    FROM receipts r
    LEFT JOIN allocated_as_of a ON a.receipt_id = r.id
    WHERE r.receipt_date <= :date_to
    GROUP BY r.product_id
)
SELECT
    p.id                            AS product_id,
    p.sku,
    p.name,
    COALESCE(ps.sales_count, 0)     AS sales_count,
    COALESCE(ps.units_sold, 0)      AS units_sold,
    COALESCE(ps.revenue, 0)         AS revenue,
    COALESCE(ps.cogs, 0)            AS cogs,
    COALESCE(ps.gross_profit, 0)    AS gross_profit,
    COALESCE(ps.commission, 0)      AS commission,
    COALESCE(ps.logistics, 0)       AS logistics,
    COALESCE(ps.ads, 0)             AS ads,
    COALESCE(ps.total_expenses, 0)  AS total_expenses,
    COALESCE(ps.net_profit, 0)      AS net_profit,
    CASE
        WHEN COALESCE(ps.revenue, 0) = 0 THEN 0.0
        ELSE ROUND(100.0 * ps.net_profit / ps.revenue, 2)
    END                             AS margin_pct,
    COALESCE(st.stock_qty, 0)       AS stock_qty,
    COALESCE(st.stock_value, 0)     AS stock_value
FROM products p
LEFT JOIN period_sales ps ON ps.product_id = p.id
LEFT JOIN stock_as_of st ON st.product_id = p.id
ORDER BY net_profit DESC, revenue DESC, p.id ASC;

-- [QUERY: by_marketplace]
-- Показатели по маркетплейсам за период
SELECT
    m.id                                AS marketplace_id,
    m.code,
    m.name,
    COUNT(v.id)                         AS sales_count,
    COALESCE(SUM(v.quantity), 0)        AS units_sold,
    COALESCE(SUM(v.revenue), 0)         AS revenue,
    COALESCE(SUM(v.cogs), 0)            AS cogs,
    COALESCE(SUM(v.commission_amount), 0) AS commission,
    COALESCE(SUM(v.logistics_amount), 0)  AS logistics,
    COALESCE(SUM(v.ads_amount), 0)      AS ads,
    COALESCE(SUM(v.total_expenses), 0)  AS total_expenses,
    COALESCE(SUM(v.net_profit), 0)      AS net_profit,
    CASE
        WHEN COALESCE(SUM(v.revenue), 0) = 0 THEN 0.0
        ELSE ROUND(100.0 * SUM(v.net_profit) / SUM(v.revenue), 2)
    END                                 AS margin_pct
FROM marketplaces m
LEFT JOIN v_sales_pnl v
    ON v.marketplace_id = m.id
   AND v.status = 'completed'
   AND v.sale_date BETWEEN :date_from AND :date_to
GROUP BY m.id, m.code, m.name
ORDER BY revenue DESC, m.id ASC;

-- [QUERY: product_marketplace_matrix]
-- Матрица «Товар × Площадка» за период
SELECT
    product_id,
    product_name,
    marketplace_id,
    marketplace_code,
    marketplace_name,
    COUNT(*)                  AS sales_count,
    SUM(quantity)             AS units_sold,
    SUM(revenue)              AS revenue,
    SUM(cogs)                 AS cogs,
    SUM(commission_amount)    AS commission,
    SUM(logistics_amount)     AS logistics,
    SUM(ads_amount)           AS ads,
    SUM(total_expenses)       AS total_expenses,
    SUM(net_profit)           AS net_profit,
    CASE
        WHEN SUM(revenue) = 0 THEN 0.0
        ELSE ROUND(100.0 * SUM(net_profit) / SUM(revenue), 2)
    END                       AS margin_pct
FROM v_sales_pnl
WHERE status = 'completed'
  AND sale_date BETWEEN :date_from AND :date_to
GROUP BY product_id, product_name, marketplace_id, marketplace_code, marketplace_name
ORDER BY net_profit DESC, revenue DESC;

-- [QUERY: inventory_lots]
-- Партионные остатки FIFO на дату :date_to
WITH allocated_as_of AS (
    SELECT fa.receipt_id, SUM(fa.quantity) AS qty_allocated
    FROM fifo_allocations fa
    JOIN sales s ON s.id = fa.sale_id
    WHERE s.status = 'completed'
      AND s.sale_date <= :date_to
    GROUP BY fa.receipt_id
)
SELECT
    r.id                                                      AS receipt_id,
    r.receipt_date,
    r.product_id,
    p.sku,
    p.name                                                    AS product_name,
    r.supplier_name,
    r.quantity                                                AS received_qty,
    COALESCE(a.qty_allocated, 0)                              AS sold_qty,
    r.quantity - COALESCE(a.qty_allocated, 0)                 AS remaining_qty,
    r.unit_cost,
    r.quantity * r.unit_cost                                  AS received_value,
    (r.quantity - COALESCE(a.qty_allocated, 0)) * r.unit_cost AS remaining_value,
    r.source,
    r.comment
FROM receipts r
JOIN products p ON p.id = r.product_id
LEFT JOIN allocated_as_of a ON a.receipt_id = r.id
WHERE r.receipt_date <= :date_to
ORDER BY p.id ASC, r.receipt_date ASC, r.id ASC;

-- [QUERY: daily_series]
-- Динамика показателей по дням
SELECT
    sale_date            AS date,
    COUNT(*)             AS sales_count,
    SUM(quantity)        AS units_sold,
    SUM(revenue)         AS revenue,
    SUM(cogs)            AS cogs,
    SUM(total_expenses)  AS total_expenses,
    SUM(net_profit)      AS net_profit
FROM v_sales_pnl
WHERE status = 'completed'
  AND sale_date BETWEEN :date_from AND :date_to
GROUP BY sale_date
ORDER BY sale_date ASC;

-- [QUERY: inventory_balance_check]
-- Контрольная сверка: Входящий остаток + Закупки периода − COGS периода = Исходящий остаток
WITH allocated_before AS (
    SELECT fa.receipt_id, SUM(fa.quantity) AS qty_alloc
    FROM fifo_allocations fa
    JOIN sales s ON s.id = fa.sale_id
    WHERE s.status = 'completed' AND s.sale_date < :date_from
    GROUP BY fa.receipt_id
),
allocated_as_of AS (
    SELECT fa.receipt_id, SUM(fa.quantity) AS qty_alloc
    FROM fifo_allocations fa
    JOIN sales s ON s.id = fa.sale_id
    WHERE s.status = 'completed' AND s.sale_date <= :date_to
    GROUP BY fa.receipt_id
)
SELECT
    COALESCE((
        SELECT SUM((r.quantity - COALESCE(ab.qty_alloc, 0)) * r.unit_cost)
        FROM receipts r
        LEFT JOIN allocated_before ab ON ab.receipt_id = r.id
        WHERE r.receipt_date < :date_from
    ), 0) AS opening_stock_value,
    COALESCE((
        SELECT SUM(r.quantity * r.unit_cost)
        FROM receipts r
        WHERE r.receipt_date BETWEEN :date_from AND :date_to
    ), 0) AS period_purchases_value,
    COALESCE((
        SELECT SUM(fa.total_cost)
        FROM fifo_allocations fa
        JOIN sales s ON s.id = fa.sale_id
        WHERE s.status = 'completed' AND s.sale_date BETWEEN :date_from AND :date_to
    ), 0) AS period_cogs_value,
    COALESCE((
        SELECT SUM((r.quantity - COALESCE(aa.qty_alloc, 0)) * r.unit_cost)
        FROM receipts r
        LEFT JOIN allocated_as_of aa ON aa.receipt_id = r.id
        WHERE r.receipt_date <= :date_to
    ), 0) AS closing_stock_value,
    COALESCE((
        SELECT SUM(r.quantity * r.unit_cost)
        FROM receipts r
        WHERE r.receipt_date <= :date_to
    ), 0) AS total_purchases_to_date,
    COALESCE((
        SELECT SUM(fa.total_cost)
        FROM fifo_allocations fa
        JOIN sales s ON s.id = fa.sale_id
        WHERE s.status = 'completed' AND s.sale_date <= :date_to
    ), 0) AS total_cogs_to_date;
