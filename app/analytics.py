from __future__ import annotations

import re
import sqlite3
from functools import lru_cache
from typing import Any, Dict, List, Optional

from app.config import REPORTS_PATH


@lru_cache(maxsize=1)
def load_named_queries() -> Dict[str, str]:
    """Parse named SQL queries from sql/reports.sql (-- [QUERY: name])."""
    text = REPORTS_PATH.read_text(encoding="utf-8")
    pattern = re.compile(r"-- \[QUERY:\s*([a-zA-Z0-9_]+)\s*\]\s*\n(.*?)(?=(?:-- \[QUERY:|\Z))", re.S)
    return {match.group(1).strip(): match.group(2).strip() for match in pattern.finditer(text)}


def _rows_to_dicts(rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [dict(row) for row in rows]


def get_date_bounds(conn: sqlite3.Connection) -> Dict[str, str]:
    row = conn.execute(
        """
        SELECT MIN(dt) AS min_date, MAX(dt) AS max_date
        FROM (
            SELECT receipt_date AS dt FROM receipts
            UNION ALL
            SELECT sale_date AS dt FROM sales
        )
        """
    ).fetchone()
    return {
        "min_date": row["min_date"] or "2026-12-01",
        "max_date": row["max_date"] or "2026-12-07",
    }


def get_meta(conn: sqlite3.Connection) -> Dict[str, Any]:
    products = _rows_to_dicts(
        conn.execute("SELECT id, sku, name, category, unit FROM products ORDER BY id ASC").fetchall()
    )
    marketplaces = _rows_to_dicts(
        conn.execute("SELECT id, code, name FROM marketplaces ORDER BY id ASC").fetchall()
    )
    listings = _rows_to_dicts(
        conn.execute(
            """
            SELECT
                ml.id,
                ml.marketplace_id,
                m.name AS marketplace_name,
                m.code AS marketplace_code,
                ml.product_id,
                p.name AS product_name,
                p.sku,
                ml.external_product_id,
                ml.external_offer_id,
                ml.barcode
            FROM marketplace_listings ml
            JOIN marketplaces m ON m.id = ml.marketplace_id
            JOIN products p ON p.id = ml.product_id
            ORDER BY ml.product_id ASC, ml.marketplace_id ASC
            """
        ).fetchall()
    )
    return {
        "products": products,
        "marketplaces": marketplaces,
        "listings": listings,
        "date_bounds": get_date_bounds(conn),
    }


def _fetch_sales_with_allocations(
    conn: sqlite3.Connection,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    product_id: Optional[int] = None,
    marketplace_id: Optional[int] = None,
    sale_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    where = ["status = 'completed'"]
    params: Dict[str, Any] = {}
    if date_from:
        where.append("sale_date >= :date_from")
        params["date_from"] = date_from
    if date_to:
        where.append("sale_date <= :date_to")
        params["date_to"] = date_to
    if product_id is not None:
        where.append("product_id = :product_id")
        params["product_id"] = product_id
    if marketplace_id is not None:
        where.append("marketplace_id = :marketplace_id")
        params["marketplace_id"] = marketplace_id
    if sale_id is not None:
        where.append("id = :sale_id")
        params["sale_id"] = sale_id

    sales = _rows_to_dicts(
        conn.execute(
            f"SELECT * FROM v_sales_pnl WHERE {' AND '.join(where)} ORDER BY sale_date ASC, id ASC",
            params,
        ).fetchall()
    )
    if not sales:
        return []

    placeholders = ",".join("?" for _ in sales)
    alloc_rows = _rows_to_dicts(
        conn.execute(
            f"""
            SELECT
                fa.sale_id,
                fa.receipt_id,
                r.receipt_date,
                r.supplier_name,
                fa.quantity,
                fa.unit_cost,
                fa.total_cost
            FROM fifo_allocations fa
            JOIN receipts r ON r.id = fa.receipt_id
            WHERE fa.sale_id IN ({placeholders})
            ORDER BY r.receipt_date ASC, r.id ASC
            """,
            [s["id"] for s in sales],
        ).fetchall()
    )
    by_sale: Dict[int, List[Dict[str, Any]]] = {}
    for row in alloc_rows:
        by_sale.setdefault(row["sale_id"], []).append(row)
    for s in sales:
        s["allocations"] = by_sale.get(s["id"], [])
    return sales


def get_dashboard(conn: sqlite3.Connection, date_from: str, date_to: str) -> Dict[str, Any]:
    queries = load_named_queries()
    params = {"date_from": date_from, "date_to": date_to}

    summary = dict(conn.execute(queries["kpi_summary"], params).fetchone())
    by_product = _rows_to_dicts(conn.execute(queries["by_product"], params).fetchall())
    by_marketplace = _rows_to_dicts(conn.execute(queries["by_marketplace"], params).fetchall())
    matrix = _rows_to_dicts(conn.execute(queries["product_marketplace_matrix"], params).fetchall())
    inventory_lots = _rows_to_dicts(conn.execute(queries["inventory_lots"], params).fetchall())
    daily_series = _rows_to_dicts(conn.execute(queries["daily_series"], params).fetchall())
    balance = dict(conn.execute(queries["inventory_balance_check"], params).fetchone())

    summary["stock_qty"] = sum(int(lot["remaining_qty"]) for lot in inventory_lots)
    summary["stock_value"] = sum(int(lot["remaining_value"]) for lot in inventory_lots)
    summary["cogs_share_pct"] = round(100.0 * summary["cogs"] / summary["revenue"], 2) if summary["revenue"] else 0.0
    summary["expenses_share_pct"] = (
        round(100.0 * summary["total_expenses"] / summary["revenue"], 2) if summary["revenue"] else 0.0
    )

    expected_closing = balance["opening_stock_value"] + balance["period_purchases_value"] - balance["period_cogs_value"]
    balance["expected_closing_value"] = expected_closing
    balance["period_is_balanced"] = expected_closing == balance["closing_stock_value"]
    balance["cumulative_is_balanced"] = (
        balance["total_purchases_to_date"] == balance["total_cogs_to_date"] + balance["closing_stock_value"]
    )

    total_exp = summary["total_expenses"]
    expenses_breakdown = [
        {
            "key": "commission",
            "label": "Комиссия МП",
            "amount": summary["commission"],
            "share_pct": round(100.0 * summary["commission"] / total_exp, 1) if total_exp else 0.0,
        },
        {
            "key": "ads",
            "label": "Реклама",
            "amount": summary["ads"],
            "share_pct": round(100.0 * summary["ads"] / total_exp, 1) if total_exp else 0.0,
        },
        {
            "key": "logistics",
            "label": "Логистика",
            "amount": summary["logistics"],
            "share_pct": round(100.0 * summary["logistics"] / total_exp, 1) if total_exp else 0.0,
        },
    ]

    total_profit = summary["net_profit"]
    for mp in by_marketplace:
        mp["profit_share_pct"] = round(100.0 * mp["net_profit"] / total_profit, 1) if total_profit > 0 else 0.0

    best_product = max(by_product, key=lambda x: x["net_profit"]) if by_product else None
    top_expense = max(expenses_breakdown, key=lambda x: x["amount"]) if expenses_breakdown else None

    return {
        "period": {"from": date_from, "to": date_to},
        "date_bounds": get_date_bounds(conn),
        "summary": summary,
        "by_product": by_product,
        "by_marketplace": by_marketplace,
        "matrix": matrix,
        "daily_series": daily_series,
        "expenses_breakdown": expenses_breakdown,
        "inventory_lots": inventory_lots,
        "balance_check": balance,
        "highlights": {
            "best_product": best_product["name"] if best_product and best_product["net_profit"] > 0 else None,
            "best_product_profit": best_product["net_profit"] if best_product else 0,
            "best_product_margin": best_product["margin_pct"] if best_product else 0.0,
            "top_expense_label": top_expense["label"] if top_expense and top_expense["amount"] > 0 else None,
            "top_expense_amount": top_expense["amount"] if top_expense else 0,
            "top_expense_share_pct": top_expense["share_pct"] if top_expense else 0.0,
        },
    }


def get_operations(conn: sqlite3.Connection, date_from: str, date_to: str) -> Dict[str, Any]:
    receipts = _rows_to_dicts(
        conn.execute(
            """
            SELECT
                r.id,
                r.receipt_date,
                r.product_id,
                p.sku,
                p.name AS product_name,
                r.quantity,
                r.unit_cost,
                r.quantity * r.unit_cost AS total_cost,
                COALESCE(a.qty_allocated, 0) AS allocated_qty,
                r.quantity - COALESCE(a.qty_allocated, 0) AS remaining_qty,
                r.supplier_name,
                r.comment,
                r.source,
                r.external_id
            FROM receipts r
            JOIN products p ON p.id = r.product_id
            LEFT JOIN (
                SELECT receipt_id, SUM(quantity) AS qty_allocated
                FROM fifo_allocations
                GROUP BY receipt_id
            ) a ON a.receipt_id = r.id
            WHERE r.receipt_date BETWEEN :date_from AND :date_to
            ORDER BY r.receipt_date ASC, r.id ASC
            """,
            {"date_from": date_from, "date_to": date_to},
        ).fetchall()
    )

    sales = _fetch_sales_with_allocations(conn, date_from=date_from, date_to=date_to)

    ledger = _rows_to_dicts(
        conn.execute(
            """
            SELECT
                fo.id,
                fo.operation_date,
                fo.op_type,
                fo.amount,
                fo.sale_id,
                fo.receipt_id,
                m.name AS marketplace_name,
                p.name AS product_name,
                fo.description,
                fo.source,
                fo.external_id,
                fo.revision
            FROM financial_operations fo
            LEFT JOIN marketplaces m ON m.id = fo.marketplace_id
            LEFT JOIN products p ON p.id = fo.product_id
            WHERE fo.operation_date BETWEEN :date_from AND :date_to
            ORDER BY fo.operation_date ASC, fo.id ASC
            """,
            {"date_from": date_from, "date_to": date_to},
        ).fetchall()
    )

    return {
        "period": {"from": date_from, "to": date_to},
        "receipts": receipts,
        "sales": sales,
        "financial_operations": ledger,
    }


def get_drilldown(
    conn: sqlite3.Connection,
    metric: str,
    date_from: str,
    date_to: str,
    product_id: Optional[int] = None,
    marketplace_id: Optional[int] = None,
    sale_id: Optional[int] = None,
) -> Dict[str, Any]:
    queries = load_named_queries()

    if metric == "stock":
        lots = _rows_to_dicts(
            conn.execute(queries["inventory_lots"], {"date_from": date_from, "date_to": date_to}).fetchall()
        )
        if product_id is not None:
            lots = [lot for lot in lots if lot["product_id"] == product_id]
        return {
            "metric": "stock",
            "title": "Остатки товаров по партиям FIFO",
            "subtitle": f"Оценка склада на конец дня {date_to}",
            "formula": "Остаток (₽) = Σ (Получено − Списано по FIFO до даты отчёта) × Цена закупки партии",
            "total": sum(lot["remaining_value"] for lot in lots),
            "total_qty": sum(lot["remaining_qty"] for lot in lots),
            "lots": lots,
            "sales": [],
        }

    sales = _fetch_sales_with_allocations(
        conn,
        date_from=None if sale_id is not None else date_from,
        date_to=None if sale_id is not None else date_to,
        product_id=product_id,
        marketplace_id=marketplace_id,
        sale_id=sale_id,
    )

    meta = {
        "revenue": ("Выручка", "Выручка = Σ (Количество × Цена продажи за ед.)", "revenue"),
        "cogs": ("Себестоимость продаж (FIFO)", "COGS = Σ списаний из самых ранних партий", "cogs"),
        "expenses": ("Расходы маркетплейсов", "Расходы = Комиссия + Логистика + Реклама", "total_expenses"),
        "commission": ("Комиссия маркетплейсов", "Сумма комиссий по завершённым продажам", "commission_amount"),
        "logistics": ("Логистика маркетплейсов", "Сумма затрат на логистику и доставку", "logistics_amount"),
        "ads": ("Реклама", "Сумма рекламных расходов по продажам", "ads_amount"),
        "net_profit": ("Чистая прибыль", "Прибыль = Выручка − COGS (FIFO) − Расходы МП", "net_profit"),
        "product": ("Детализация по товару", "Прибыль = Выручка − COGS (FIFO) − Расходы МП", "net_profit"),
        "marketplace": ("Детализация по маркетплейсу", "Прибыль = Выручка − COGS (FIFO) − Расходы МП", "net_profit"),
        "sale": ("Детализация продажи", "Полный расчёт маржи и списаний FIFO", "net_profit"),
    }
    title, formula, field = meta.get(metric, ("Детализация показателя", "Операции расчёта", "net_profit"))
    total = sum(s[field] for s in sales)

    if metric == "product" and product_id is not None:
        row = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()
        if row:
            title = f"Товар: {row['name']}"
    elif metric == "marketplace" and marketplace_id is not None:
        row = conn.execute("SELECT name FROM marketplaces WHERE id = ?", (marketplace_id,)).fetchone()
        if row:
            title = f"Площадка: {row['name']}"
    elif metric == "sale" and sales:
        s0 = sales[0]
        title = f"Продажа #{s0['id']} · {s0['product_name']} ({s0['marketplace_name']})"

    lots: List[Dict[str, Any]] = []
    if metric == "product" and product_id is not None:
        all_lots = _rows_to_dicts(
            conn.execute(queries["inventory_lots"], {"date_from": date_from, "date_to": date_to}).fetchall()
        )
        lots = [lot for lot in all_lots if lot["product_id"] == product_id]

    subtitle = (
        f"Дата операции: {sales[0]['sale_date'] if sales else ''}"
        if sale_id is not None
        else f"Период: {date_from} — {date_to}"
    )

    return {
        "metric": metric,
        "title": title,
        "subtitle": subtitle,
        "formula": formula,
        "total": total,
        "sales": sales,
        "lots": lots,
    }
