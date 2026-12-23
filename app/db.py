from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from app.config import DB_PATH, SCHEMA_PATH
from app.fifo import recalculate_fifo

EXPENSE_OP_LABELS = {
    "commission": "Комиссия",
    "logistics": "Логистика",
    "ads": "Реклама",
}


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = Path(db_path) if db_path is not None else DB_PATH
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def open_db(db_path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        yield conn
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.execute("PRAGMA foreign_keys = ON;")


def record_receipt(
    conn: sqlite3.Connection,
    *,
    receipt_date: str,
    product_id: int,
    quantity: int,
    unit_cost: int,
    supplier_name: str = "Основной поставщик",
    comment: str = "",
    source: str = "manual",
    external_id: Optional[str] = None,
) -> int:
    """Insert a receipt and its paired purchase entry in financial_operations."""
    product_row = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()
    if not product_row:
        raise ValueError("Выбранный товар не найден.")

    cur = conn.execute(
        """
        INSERT INTO receipts
            (receipt_date, product_id, quantity, unit_cost, supplier_name, comment, source, external_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (receipt_date, product_id, quantity, unit_cost, supplier_name, comment, source, external_id),
    )
    receipt_id = int(cur.lastrowid)

    conn.execute(
        """
        INSERT INTO financial_operations
            (operation_date, op_type, amount, receipt_id, product_id, description, source, external_id, revision)
        VALUES (?, 'purchase', ?, ?, ?, ?, ?, ?, 1)
        """,
        (
            receipt_date,
            -(quantity * unit_cost),
            receipt_id,
            product_id,
            f"Закупка {product_row['name']}: {quantity} шт. × {unit_cost} ₽ ({supplier_name})",
            source,
            external_id,
        ),
    )
    return receipt_id


def sync_sale_ledger(
    conn: sqlite3.Connection,
    *,
    sale_id: int,
    sale_date: str,
    marketplace_id: int,
    product_id: int,
    quantity: int,
    unit_price: int,
    commission_amount: int,
    logistics_amount: int,
    ads_amount: int,
    source: str,
    external_id: Optional[str],
    revision: int,
) -> None:
    """Keep primary ledger entries (revenue + marketplace expenses) in sync with a sale."""
    product_name = conn.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()["name"]
    mp_name = conn.execute("SELECT name FROM marketplaces WHERE id = ?", (marketplace_id,)).fetchone()["name"]

    conn.execute(
        "DELETE FROM financial_operations WHERE sale_id = ? AND op_type != 'cogs'",
        (sale_id,),
    )

    entries = [
        (
            sale_date,
            "revenue",
            quantity * unit_price,
            sale_id,
            marketplace_id,
            product_id,
            f"Продажа {product_name} ({mp_name}): {quantity} шт. × {unit_price} ₽",
            source,
            external_id,
            revision,
        )
    ]

    for op_type, amount in (
        ("commission", commission_amount),
        ("logistics", logistics_amount),
        ("ads", ads_amount),
    ):
        if amount > 0:
            label = EXPENSE_OP_LABELS[op_type]
            entries.append(
                (
                    sale_date,
                    op_type,
                    -amount,
                    sale_id,
                    marketplace_id,
                    product_id,
                    f"{label} {mp_name} за {product_name}",
                    source,
                    external_id,
                    revision,
                )
            )

    conn.executemany(
        """
        INSERT INTO financial_operations
            (operation_date, op_type, amount, sale_id, marketplace_id, product_id,
             description, source, external_id, revision)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        entries,
    )


def record_sale(
    conn: sqlite3.Connection,
    *,
    sale_date: str,
    marketplace_id: int,
    product_id: int,
    quantity: int,
    unit_price: int,
    commission_amount: int = 0,
    logistics_amount: int = 0,
    ads_amount: int = 0,
    comment: str = "",
    source: str = "manual",
    external_id: Optional[str] = None,
) -> int:
    """Insert a sale and write its revenue + expense entries to financial_operations."""
    if not conn.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone():
        raise ValueError("Выбранный товар не найден.")
    if not conn.execute("SELECT 1 FROM marketplaces WHERE id = ?", (marketplace_id,)).fetchone():
        raise ValueError("Выбранный маркетплейс не найден.")

    cur = conn.execute(
        """
        INSERT INTO sales
            (sale_date, marketplace_id, product_id, quantity, unit_price, status, comment, source, external_id)
        VALUES (?, ?, ?, ?, ?, 'completed', ?, ?, ?)
        """,
        (sale_date, marketplace_id, product_id, quantity, unit_price, comment, source, external_id),
    )
    sale_id = int(cur.lastrowid)

    sync_sale_ledger(
        conn,
        sale_id=sale_id,
        sale_date=sale_date,
        marketplace_id=marketplace_id,
        product_id=product_id,
        quantity=quantity,
        unit_price=unit_price,
        commission_amount=commission_amount,
        logistics_amount=logistics_amount,
        ads_amount=ads_amount,
        source=source,
        external_id=external_id,
        revision=1,
    )
    return sale_id


def seed_data(conn: sqlite3.Connection, force: bool = False) -> None:
    """Populate database with the EXPIM test assignment dataset."""
    existing = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    if existing > 0 and not force:
        return

    with conn:
        if force:
            for table in (
                "fifo_allocations",
                "financial_operations",
                "returns",
                "sales",
                "receipts",
                "marketplace_listings",
                "sync_logs",
                "products",
                "marketplaces",
            ):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM sqlite_sequence")

        conn.executemany(
            "INSERT INTO products (sku, name, category, unit) VALUES (?, ?, ?, ?)",
            [
                ("EXP-A", "Товар А", "Основной ассортимент", "шт"),
                ("EXP-B", "Товар Б", "Основной ассортимент", "шт"),
            ],
        )
        prod_a = conn.execute("SELECT id FROM products WHERE sku = 'EXP-A'").fetchone()["id"]
        prod_b = conn.execute("SELECT id FROM products WHERE sku = 'EXP-B'").fetchone()["id"]

        conn.executemany(
            "INSERT INTO marketplaces (code, name) VALUES (?, ?)",
            [
                ("ozon", "Ozon"),
                ("wb", "Wildberries"),
            ],
        )
        ozon_id = conn.execute("SELECT id FROM marketplaces WHERE code = 'ozon'").fetchone()["id"]
        wb_id = conn.execute("SELECT id FROM marketplaces WHERE code = 'wb'").fetchone()["id"]

        # Разные внешние идентификаторы одного товара на Ozon и Wildberries
        conn.executemany(
            """
            INSERT INTO marketplace_listings
                (marketplace_id, product_id, external_product_id, external_offer_id, barcode)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (ozon_id, prod_a, "104582910", "OZ-EXP-A", "4607001000011"),
                (wb_id, prod_a, "29834112", "WB-ART-A", "4607001000011"),
                (ozon_id, prod_b, "104582944", "OZ-EXP-B", "4607001000028"),
                (wb_id, prod_b, "29834189", "WB-ART-B", "4607001000028"),
            ],
        )

        # Поступления товаров из задания
        for r_date, p_id, qty, cost, supplier, ext_id in (
            ("2026-12-01", prod_a, 1, 800, "Поставщик №1", "RCP-001"),
            ("2026-12-03", prod_a, 3, 1000, "Поставщик №1", "RCP-002"),
            ("2026-12-04", prod_b, 5, 600, "Поставщик №2", "RCP-003"),
        ):
            record_receipt(
                conn,
                receipt_date=r_date,
                product_id=p_id,
                quantity=qty,
                unit_cost=cost,
                supplier_name=supplier,
                comment="Тестовые данные",
                source="seed",
                external_id=ext_id,
            )

        # Продажи и расходы из задания
        for s_date, mp_id, p_id, qty, price, comm, logi, ads, src, ext_id in (
            ("2026-12-05", ozon_id, prod_a, 2, 1500, 300, 100, 150, "ozon_api", "OZ-20261205-001"),
            ("2026-12-06", wb_id, prod_a, 1, 1500, 150, 50, 100, "wb_api", "WB-20261206-001"),
            ("2026-12-07", ozon_id, prod_b, 2, 1200, 240, 120, 80, "ozon_api", "OZ-20261207-001"),
        ):
            record_sale(
                conn,
                sale_date=s_date,
                marketplace_id=mp_id,
                product_id=p_id,
                quantity=qty,
                unit_price=price,
                commission_amount=comm,
                logistics_amount=logi,
                ads_amount=ads,
                comment="Тестовые данные",
                source=src,
                external_id=ext_id,
            )

        recalculate_fifo(conn)


def init_db(db_path: Optional[Path] = None, force_seed: bool = False) -> None:
    with open_db(db_path) as conn:
        init_schema(conn)
        seed_data(conn, force=force_seed)
