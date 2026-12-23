from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from app.analytics import get_dashboard, get_drilldown, get_operations, load_named_queries
from app.db import init_db, open_db, record_receipt, record_sale
from app.fifo import InsufficientStockError, recalculate_fifo
from app.sync import simulate_marketplace_sync
from server import make_handler


class TestExpimBusinessLogic(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test_expim.db"
        init_db(self.db_path, force_seed=True)
        self.ctx = open_db(self.db_path)
        self.conn = self.ctx.__enter__()

    def tearDown(self) -> None:
        self.ctx.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_seed_dataset_matches_exact_expim_math(self) -> None:
        dash = get_dashboard(self.conn, "2026-12-01", "2026-12-07")
        s = dash["summary"]

        self.assertEqual(s["sales_count"], 3)
        self.assertEqual(s["units_sold"], 5)
        self.assertEqual(s["revenue"], 6900)
        self.assertEqual(s["cogs"], 4000)
        self.assertEqual(s["gross_profit"], 2900)
        self.assertEqual(s["commission"], 690)
        self.assertEqual(s["logistics"], 270)
        self.assertEqual(s["ads"], 330)
        self.assertEqual(s["total_expenses"], 1290)
        self.assertEqual(s["net_profit"], 1610)
        self.assertAlmostEqual(s["margin_pct"], 23.33, places=2)
        self.assertEqual(s["stock_qty"], 4)
        self.assertEqual(s["stock_value"], 2800)

        bal = dash["balance_check"]
        self.assertTrue(bal["period_is_balanced"])
        self.assertTrue(bal["cumulative_is_balanced"])
        self.assertEqual(bal["total_purchases_to_date"], 6800)

        by_prod = {p["name"]: p for p in dash["by_product"]}
        self.assertEqual(by_prod["Товар А"]["cogs"], 2800)
        self.assertEqual(by_prod["Товар А"]["net_profit"], 850)
        self.assertEqual(by_prod["Товар А"]["stock_qty"], 1)
        self.assertEqual(by_prod["Товар А"]["stock_value"], 1000)
        self.assertEqual(by_prod["Товар Б"]["cogs"], 1200)
        self.assertEqual(by_prod["Товар Б"]["net_profit"], 760)
        self.assertEqual(by_prod["Товар Б"]["stock_qty"], 3)
        self.assertEqual(by_prod["Товар Б"]["stock_value"], 1800)

        # Multi-lot FIFO allocation on Ozon 05.12 sale (1x800 + 1x1000)
        ops = get_operations(self.conn, "2026-12-05", "2026-12-05")
        ozon_sale = ops["sales"][0]
        self.assertEqual(ozon_sale["cogs"], 1800)
        self.assertEqual(
            [(a["quantity"], a["unit_cost"]) for a in ozon_sale["allocations"]],
            [(1, 800), (1, 1000)],
        )

    def test_period_filter_preserves_global_fifo_and_balance(self) -> None:
        # Filtering to 06.12 - 07.12 must still cost WB 06.12 at 1000 ₽ (not 800 ₽)
        dash = get_dashboard(self.conn, "2026-12-06", "2026-12-07")
        s = dash["summary"]
        self.assertEqual(s["revenue"], 3900)
        self.assertEqual(s["cogs"], 2200)
        self.assertEqual(s["total_expenses"], 740)
        self.assertEqual(s["net_profit"], 960)
        self.assertEqual(s["stock_value"], 2800)

        bal = dash["balance_check"]
        self.assertEqual(bal["opening_stock_value"], 5000)
        self.assertEqual(bal["period_purchases_value"], 0)
        self.assertEqual(bal["period_cogs_value"], 2200)
        self.assertEqual(bal["closing_stock_value"], 2800)
        self.assertTrue(bal["period_is_balanced"])

    def test_backdated_receipt_recalculates_fifo_without_losing_ledger_rows(self) -> None:
        prod_a = self.conn.execute("SELECT id FROM products WHERE sku = 'EXP-A'").fetchone()["id"]
        non_cogs_before = self.conn.execute(
            "SELECT id, op_type, amount FROM financial_operations WHERE op_type != 'cogs' ORDER BY id"
        ).fetchall()

        with self.conn:
            record_receipt(
                self.conn,
                receipt_date="2026-12-02",
                product_id=prod_a,
                quantity=1,
                unit_cost=500,
                supplier_name="Тестовый поставщик",
            )
            recalculate_fifo(self.conn)

        # Existing non-COGS rows must keep their exact IDs and amounts (not wiped & recreated)
        non_cogs_after_existing = self.conn.execute(
            "SELECT id, op_type, amount FROM financial_operations WHERE op_type != 'cogs' AND id <= ? ORDER BY id",
            (non_cogs_before[-1]["id"],),
        ).fetchall()
        self.assertEqual([tuple(r) for r in non_cogs_before], [tuple(r) for r in non_cogs_after_existing])

        dash = get_dashboard(self.conn, "2026-12-01", "2026-12-07")
        self.assertEqual(dash["summary"]["cogs"], 3500)
        self.assertEqual(dash["summary"]["net_profit"], 2110)
        self.assertEqual(dash["summary"]["stock_qty"], 5)
        self.assertEqual(dash["summary"]["stock_value"], 3800)
        self.assertTrue(dash["balance_check"]["cumulative_is_balanced"])

    def test_insufficient_stock_rolls_back_atomically(self) -> None:
        prod_a = self.conn.execute("SELECT id FROM products WHERE sku = 'EXP-A'").fetchone()["id"]
        ozon_id = self.conn.execute("SELECT id FROM marketplaces WHERE code = 'ozon'").fetchone()["id"]

        with self.assertRaises(InsufficientStockError):
            with self.conn:
                record_sale(
                    self.conn,
                    sale_date="2026-12-08",
                    marketplace_id=ozon_id,
                    product_id=prod_a,
                    quantity=2,
                    unit_price=1500,
                )
                recalculate_fifo(self.conn)

        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 3)

        # Deleting a needed receipt (03.12 with 3 units of A) must roll back cascade deletes too
        rcp_id = self.conn.execute("SELECT id FROM receipts WHERE receipt_date = '2026-12-03'").fetchone()["id"]
        with self.assertRaises(InsufficientStockError):
            with self.conn:
                self.conn.execute("DELETE FROM receipts WHERE id = ?", (rcp_id,))
                recalculate_fifo(self.conn)

        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM receipts WHERE id = ?", (rcp_id,)).fetchone()[0], 1)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM financial_operations WHERE receipt_id = ?", (rcp_id,)).fetchone()[0],
            1,
        )

    def test_fifo_cross_product_trigger_blocks_invalid_allocation(self) -> None:
        sale_a = self.conn.execute(
            "SELECT s.id FROM sales s JOIN products p ON p.id = s.product_id WHERE p.sku = 'EXP-A' LIMIT 1"
        ).fetchone()["id"]
        receipt_b = self.conn.execute(
            "SELECT r.id FROM receipts r JOIN products p ON p.id = r.product_id WHERE p.sku = 'EXP-B' LIMIT 1"
        ).fetchone()["id"]

        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO fifo_allocations (sale_id, receipt_id, quantity, unit_cost) VALUES (?, ?, 1, 600)",
                (sale_a, receipt_b),
            )

    def test_sync_simulation_resolves_external_ids_and_is_idempotent(self) -> None:
        first = simulate_marketplace_sync(self.conn)
        self.assertEqual(first["inserted_count"], 1)
        self.assertEqual(first["updated_count"], 1)
        self.assertEqual(first["skipped_count"], 1)
        self.assertIn("реклама 100 → 150 ₽", first["events"][1]["message"])

        second = simulate_marketplace_sync(self.conn)
        self.assertEqual(second["inserted_count"], 0)
        self.assertEqual(second["updated_count"], 0)
        self.assertEqual(second["skipped_count"], 3)

        wb = self.conn.execute(
            "SELECT ads_amount, revision FROM v_sales_pnl WHERE external_id = 'WB-20261206-001'"
        ).fetchone()
        self.assertEqual(wb["ads_amount"], 150)
        self.assertEqual(wb["revision"], 2)

        dash = get_dashboard(self.conn, "2026-12-01", "2026-12-08")
        self.assertEqual(dash["summary"]["sales_count"], 4)
        self.assertTrue(dash["balance_check"]["cumulative_is_balanced"])

    def test_all_named_sql_queries_execute_cleanly(self) -> None:
        queries = load_named_queries()
        expected = {
            "kpi_summary",
            "by_product",
            "by_marketplace",
            "product_marketplace_matrix",
            "inventory_lots",
            "daily_series",
            "inventory_balance_check",
        }
        self.assertTrue(expected.issubset(set(queries.keys())))
        for name, sql in queries.items():
            rows = self.conn.execute(sql, {"date_from": "2026-12-01", "date_to": "2026-12-07"}).fetchall()
            self.assertIsInstance(rows, list, f"Query {name} failed")

    def test_drilldown_handles_empty_product_period(self) -> None:
        prod_b = self.conn.execute("SELECT id FROM products WHERE sku = 'EXP-B'").fetchone()["id"]
        dd = get_drilldown(self.conn, "product", "2026-12-05", "2026-12-06", product_id=prod_b)
        self.assertEqual(dd["title"], "Товар: Товар Б")
        self.assertEqual(dd["total"], 0)
        self.assertEqual(len(dd["sales"]), 0)
        self.assertEqual(len(dd["lots"]), 1)

        stock_dd = get_drilldown(self.conn, "stock", "2026-12-01", "2026-12-07")
        self.assertEqual(stock_dd["total"], 2800)
        self.assertEqual(stock_dd["total_qty"], 4)


class TestExpimHttpApi(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "api_test.db"
        init_db(self.db_path, force_seed=True)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.db_path))
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_duplicate_sku_returns_400(self) -> None:
        status, err = self._req(
            "/api/products",
            method="POST",
            body={"sku": "EXP-A", "name": "Дубликат"},
        )
        self.assertEqual(status, 400)
        self.assertIn("целостность", err["error"])

    def test_dashboard_and_crud_endpoints(self) -> None:
        status, dash = self._req("/api/dashboard?from=2026-12-01&to=2026-12-07")
        self.assertEqual(status, 200)
        self.assertEqual(dash["summary"]["net_profit"], 1610)

        # Oversell returns 400 with Russian explanation
        status, err = self._req(
            "/api/sales",
            method="POST",
            body={
                "sale_date": "2026-12-08",
                "marketplace_id": 1,
                "product_id": 1,
                "quantity": 99,
                "unit_price": 1500,
                "commission_amount": 0,
                "logistics_amount": 0,
                "ads_amount": 0,
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("Недостаточно остатков", err["error"])

        # Backdated receipt raises profit from 1610 to 2110
        status, _ = self._req(
            "/api/receipts",
            method="POST",
            body={
                "receipt_date": "2026-12-02",
                "product_id": 1,
                "quantity": 1,
                "unit_cost": 500,
                "supplier_name": "API тест",
            },
        )
        self.assertEqual(status, 201)
        status, dash2 = self._req("/api/dashboard?from=2026-12-01&to=2026-12-07")
        self.assertEqual(status, 200)
        self.assertEqual(dash2["summary"]["net_profit"], 2110)

        # Reset restores baseline cleanly
        status, _ = self._req("/api/reset", method="POST")
        self.assertEqual(status, 200)
        status, dash3 = self._req("/api/dashboard?from=2026-12-01&to=2026-12-07")
        self.assertEqual(status, 200)
        self.assertEqual(dash3["summary"]["net_profit"], 1610)


if __name__ == "__main__":
    unittest.main()
