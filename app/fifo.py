from __future__ import annotations

import sqlite3
from collections import deque
from typing import Dict, List, Tuple


class InsufficientStockError(ValueError):
    """Raised when chronological FIFO allocation cannot cover a sale."""

    def __init__(self, product_name: str, sale_date: str, sale_id: int, requested: int, available: int) -> None:
        self.product_name = product_name
        self.sale_date = sale_date
        self.sale_id = sale_id
        self.requested = requested
        self.available = available
        super().__init__(
            f"Недостаточно остатков товара «{product_name}» на дату {sale_date}: "
            f"требуется {requested} шт., доступно {available} шт. "
            f"(не хватает {requested - available} шт.)."
        )


def recalculate_fifo(conn: sqlite3.Connection) -> Dict[str, int]:
    """
    Rebuild `fifo_allocations` and derived `op_type = 'cogs'` rows in
    `financial_operations` strictly in chronological order.

    Primary ledger records (purchase, revenue, commission, logistics, ads) are
    never wiped or recreated here. Caller must wrap this in a transaction so
    InsufficientStockError rolls back the triggering mutation atomically.
    """
    products = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM products").fetchall()}
    marketplaces = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM marketplaces").fetchall()}

    receipts = conn.execute(
        """
        SELECT id, receipt_date, product_id, quantity, unit_cost
        FROM receipts
        ORDER BY product_id ASC, receipt_date ASC, id ASC
        """
    ).fetchall()

    sales = conn.execute(
        """
        SELECT id, sale_date, marketplace_id, product_id, quantity, revision
        FROM sales
        WHERE status = 'completed'
        ORDER BY sale_date ASC, id ASC
        """
    ).fetchall()

    lots_by_product: Dict[int, deque[List[object]]] = {}
    for r in receipts:
        lots_by_product.setdefault(r["product_id"], deque()).append(
            [r["id"], r["receipt_date"], r["quantity"], r["unit_cost"]]
        )

    allocations: List[Tuple[int, int, int, int]] = []
    cogs_entries: List[Tuple[object, ...]] = []
    total_allocated_qty = 0
    total_sales_qty = 0

    for s in sales:
        p_id = s["product_id"]
        sale_date = s["sale_date"]
        needed = int(s["quantity"])
        total_sales_qty += needed

        product_lots = lots_by_product.get(p_id, deque())
        available = sum(int(lot[2]) for lot in product_lots if str(lot[1]) <= sale_date)
        if available < needed:
            raise InsufficientStockError(
                product_name=products.get(p_id, f"#{p_id}"),
                sale_date=sale_date,
                sale_id=int(s["id"]),
                requested=needed,
                available=available,
            )

        sale_cogs = 0
        for lot in product_lots:
            if needed == 0:
                break
            if str(lot[1]) > sale_date or int(lot[2]) <= 0:
                continue
            take = min(int(lot[2]), needed)
            unit_cost = int(lot[3])
            lot[2] = int(lot[2]) - take
            needed -= take
            total_allocated_qty += take
            sale_cogs += take * unit_cost
            allocations.append((int(s["id"]), int(lot[0]), take, unit_cost))

        if sale_cogs > 0:
            p_name = products.get(p_id, f"#{p_id}")
            mp_name = marketplaces.get(s["marketplace_id"], f"#{s['marketplace_id']}")
            cogs_entries.append(
                (
                    sale_date,
                    "cogs",
                    -sale_cogs,
                    int(s["id"]),
                    None,
                    int(s["marketplace_id"]),
                    int(p_id),
                    f"Себестоимость FIFO {p_name} ({mp_name}): {s['quantity']} шт.",
                    "system",
                    f"COGS-{s['id']}",
                    int(s["revision"]),
                )
            )

    if total_allocated_qty != total_sales_qty:
        raise RuntimeError(
            f"Нарушен инвариант FIFO: списано {total_allocated_qty} шт., продано {total_sales_qty} шт."
        )

    conn.execute("DELETE FROM fifo_allocations")
    conn.execute("DELETE FROM financial_operations WHERE op_type = 'cogs'")

    conn.executemany(
        "INSERT INTO fifo_allocations (sale_id, receipt_id, quantity, unit_cost) VALUES (?, ?, ?, ?)",
        allocations,
    )
    conn.executemany(
        """
        INSERT INTO financial_operations
            (operation_date, op_type, amount, sale_id, receipt_id, marketplace_id,
             product_id, description, source, external_id, revision)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        cogs_entries,
    )

    return {
        "allocations_count": len(allocations),
        "cogs_entries_count": len(cogs_entries),
        "sales_processed": len(sales),
    }
