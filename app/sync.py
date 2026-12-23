from __future__ import annotations

import sqlite3
from typing import Any, Dict, List

from app.db import EXPENSE_OP_LABELS, record_sale, sync_sale_ledger
from app.fifo import recalculate_fifo


def simulate_marketplace_sync(conn: sqlite3.Connection) -> Dict[str, Any]:
    """
    Simulate an Ozon + Wildberries API batch showing:
      1. External ID resolution via marketplace_listings.
      2. Deduplication by UNIQUE(source, external_id).
      3. Retroactive expense correction with revision increment.
      4. Insertion of a new sale and chronological FIFO recalculation.
    """
    # Simulated raw payloads using external marketplace product IDs
    incoming_batch = [
        {
            "source": "ozon_api",
            "marketplace_code": "ozon",
            "external_id": "OZ-20261205-001",
            "external_product_id": "104582910",  # Товар А на Ozon
            "sale_date": "2026-12-05",
            "quantity": 2,
            "unit_price": 1500,
            "commission_amount": 300,
            "logistics_amount": 100,
            "ads_amount": 150,
            "comment": "Повторная выгрузка Ozon",
        },
        {
            "source": "wb_api",
            "marketplace_code": "wb",
            "external_id": "WB-20261206-001",
            "external_product_id": "29834112",  # Товар А на WB
            "sale_date": "2026-12-06",
            "quantity": 1,
            "unit_price": 1500,
            "commission_amount": 150,
            "logistics_amount": 50,
            "ads_amount": 150,  # +50 ₽ задним числом
            "comment": "Скорректированный отчёт WB: доначислена реклама +50 ₽",
        },
        {
            "source": "ozon_api",
            "marketplace_code": "ozon",
            "external_id": "OZ-20261208-002",
            "external_product_id": "104582944",  # Товар Б на Ozon
            "sale_date": "2026-12-08",
            "quantity": 1,
            "unit_price": 1250,
            "commission_amount": 250,
            "logistics_amount": 110,
            "ads_amount": 70,
            "comment": "Новая продажа из имитации API Ozon",
        },
    ]

    inserted = 0
    updated = 0
    skipped = 0
    events: List[Dict[str, str]] = []

    with conn:
        for item in incoming_batch:
            listing = conn.execute(
                """
                SELECT ml.marketplace_id, ml.product_id, m.name AS mp_name, p.name AS product_name
                FROM marketplace_listings ml
                JOIN marketplaces m ON m.id = ml.marketplace_id
                JOIN products p ON p.id = ml.product_id
                WHERE m.code = ? AND ml.external_product_id = ?
                """,
                (item["marketplace_code"], item["external_product_id"]),
            ).fetchone()
            if listing is None:
                raise ValueError(
                    f"Не найден маппинг для {item['marketplace_code']} external_product_id={item['external_product_id']}."
                )

            existing = conn.execute(
                """
                SELECT id, sale_date, quantity, unit_price, commission_amount, logistics_amount, ads_amount, revision
                FROM v_sales_pnl
                WHERE source = ? AND external_id = ?
                """,
                (item["source"], item["external_id"]),
            ).fetchone()

            if existing is None:
                record_sale(
                    conn,
                    sale_date=item["sale_date"],
                    marketplace_id=int(listing["marketplace_id"]),
                    product_id=int(listing["product_id"]),
                    quantity=item["quantity"],
                    unit_price=item["unit_price"],
                    commission_amount=item["commission_amount"],
                    logistics_amount=item["logistics_amount"],
                    ads_amount=item["ads_amount"],
                    comment=item["comment"],
                    source=item["source"],
                    external_id=item["external_id"],
                )
                inserted += 1
                events.append(
                    {
                        "external_id": item["external_id"],
                        "source": item["source"],
                        "action": "inserted",
                        "message": (
                            f"{listing['product_name']} (external_id {item['external_product_id']}): "
                            f"{item['sale_date']}, {item['quantity']} шт. × {item['unit_price']} ₽"
                        ),
                    }
                )
                continue

            diffs: List[str] = []
            field_labels = {
                "quantity": "кол-во",
                "unit_price": "цена",
                "commission_amount": EXPENSE_OP_LABELS["commission"].lower(),
                "logistics_amount": EXPENSE_OP_LABELS["logistics"].lower(),
                "ads_amount": EXPENSE_OP_LABELS["ads"].lower(),
            }
            for field, label in field_labels.items():
                old_val = existing[field]
                new_val = item[field]
                if old_val != new_val:
                    unit = " шт." if field == "quantity" else " ₽"
                    diffs.append(f"{label} {old_val} → {new_val}{unit}")

            if not diffs:
                skipped += 1
                events.append(
                    {
                        "external_id": item["external_id"],
                        "source": item["source"],
                        "action": "skipped",
                        "message": "Дубль проигнорирован (ключ source + external_id совпадает без изменений)",
                    }
                )
                continue

            new_rev = int(existing["revision"]) + 1
            conn.execute(
                """
                UPDATE sales
                SET quantity = ?, unit_price = ?, revision = ?, updated_at = datetime('now'), comment = ?
                WHERE id = ?
                """,
                (item["quantity"], item["unit_price"], new_rev, item["comment"], existing["id"]),
            )
            sync_sale_ledger(
                conn,
                sale_id=int(existing["id"]),
                sale_date=item["sale_date"],
                marketplace_id=int(listing["marketplace_id"]),
                product_id=int(listing["product_id"]),
                quantity=item["quantity"],
                unit_price=item["unit_price"],
                commission_amount=item["commission_amount"],
                logistics_amount=item["logistics_amount"],
                ads_amount=item["ads_amount"],
                source=item["source"],
                external_id=item["external_id"],
                revision=new_rev,
            )
            updated += 1
            events.append(
                {
                    "external_id": item["external_id"],
                    "source": item["source"],
                    "action": "updated",
                    "message": f"Обновлено задним числом (rev {existing['revision']} → rev {new_rev}): {', '.join(diffs)}",
                }
            )

        recalculate_fifo(conn)

        details = f"Получено: {len(incoming_batch)}, новых: {inserted}, обновлено: {updated}, дублей: {skipped}"
        conn.execute(
            """
            INSERT INTO sync_logs
                (marketplace, received_count, inserted_count, updated_count, skipped_count, status, details)
            VALUES (?, ?, ?, ?, ?, 'success', ?)
            """,
            ("Ozon + WB", len(incoming_batch), inserted, updated, skipped, details),
        )

    return {
        "received_count": len(incoming_batch),
        "inserted_count": inserted,
        "updated_count": updated,
        "skipped_count": skipped,
        "events": events,
    }
