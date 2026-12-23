from __future__ import annotations

import json
import mimetypes
import re
import sqlite3
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from app.analytics import get_dashboard, get_date_bounds, get_drilldown, get_meta, get_operations, load_named_queries
from app.config import DB_PATH, DOCS_DIR, SCHEMA_PATH, WEB_DIR
from app.db import init_db, open_db, record_receipt, record_sale
from app.fifo import InsufficientStockError, recalculate_fifo
from app.sync import simulate_marketplace_sync

ALLOWED_DOCS = {"architecture.md", "task3_operations.md", "schema_postgres.sql"}
REPORT_TABLES = (
    "products",
    "marketplaces",
    "marketplace_listings",
    "receipts",
    "sales",
    "fifo_allocations",
    "financial_operations",
    "returns",
    "sync_logs",
)


def _parse_int(value: Any, field_name: str, minimum: int = 0) -> int:
    if isinstance(value, bool):
        raise ValueError(f"Поле «{field_name}» должно быть целым числом.")
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Поле «{field_name}» должно быть целым числом.")
    if parsed < minimum:
        raise ValueError(f"Поле «{field_name}» должно быть не меньше {minimum}.")
    return parsed


def _parse_optional_int(qs: Dict[str, List[str]], key: str) -> Optional[int]:
    values = qs.get(key)
    if not values or values[0] == "":
        return None
    return _parse_int(values[0], key, minimum=1)


def _parse_date(value: Any, field_name: str) -> str:
    text = str(value or "").strip()
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"Поле «{field_name}» должно быть в формате ГГГГ-ММ-ДД.")
    return text


def make_handler(db_path: Path = DB_PATH):
    class ExpimHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            sys.stderr.write(f"[{self.log_date_time_string()}] {format % args}\n")

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_text(self, content: str, status: int = 200) -> None:
            raw = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Dict[str, Any]:
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError:
                raise ValueError("Некорректный заголовок Content-Length.")
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("Некорректный JSON в теле запроса.")
            if not isinstance(data, dict):
                raise ValueError("Ожидался JSON-объект.")
            return data

        def _get_period(self, conn: sqlite3.Connection, qs: Dict[str, List[str]]) -> Tuple[str, str]:
            bounds = get_date_bounds(conn)
            date_from = _parse_date(qs.get("from", [bounds["min_date"]])[0] or bounds["min_date"], "Дата с")
            date_to = _parse_date(qs.get("to", [bounds["max_date"]])[0] or bounds["max_date"], "Дата по")
            if date_from > date_to:
                raise ValueError("Дата начала периода не может быть позже даты окончания.")
            return date_from, date_to

        def _serve_static(self, rel_path: str) -> None:
            target = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
            if ".." in target:
                self._send_text("Forbidden", status=403)
                return
            file_path = (WEB_DIR / target).resolve()
            if not str(file_path).startswith(str(WEB_DIR.resolve())) or not file_path.is_file():
                self._send_text("Not Found", status=404)
                return
            ctype, _ = mimetypes.guess_type(str(file_path))
            ctype = ctype or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            raw = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _handle_errors(self, fn) -> None:
            try:
                fn()
            except (InsufficientStockError, ValueError) as exc:
                self._send_json({"error": str(exc)}, status=400)
            except sqlite3.IntegrityError as exc:
                self._send_json({"error": f"Нарушена уникальность или целостность данных: {exc}"}, status=400)
            except Exception as exc:
                self._send_json({"error": f"Внутренняя ошибка: {exc}"}, status=500)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            def action() -> None:
                if path.startswith("/api/docs/"):
                    name = path[len("/api/docs/") :]
                    if name not in ALLOWED_DOCS:
                        self._send_json({"error": "Документ не найден."}, status=404)
                        return
                    self._send_json({"name": name, "content": (DOCS_DIR / name).read_text(encoding="utf-8")})
                    return

                with open_db(db_path) as conn:
                    if path == "/api/meta":
                        self._send_json(get_meta(conn))
                    elif path == "/api/dashboard":
                        d_from, d_to = self._get_period(conn, qs)
                        self._send_json(get_dashboard(conn, d_from, d_to))
                    elif path == "/api/operations":
                        d_from, d_to = self._get_period(conn, qs)
                        self._send_json(get_operations(conn, d_from, d_to))
                    elif path == "/api/drilldown":
                        d_from, d_to = self._get_period(conn, qs)
                        self._send_json(
                            get_drilldown(
                                conn,
                                metric=qs.get("metric", ["net_profit"])[0],
                                date_from=d_from,
                                date_to=d_to,
                                product_id=_parse_optional_int(qs, "product_id"),
                                marketplace_id=_parse_optional_int(qs, "marketplace_id"),
                                sale_id=_parse_optional_int(qs, "sale_id"),
                            )
                        )
                    elif path == "/api/sql":
                        queries = load_named_queries()
                        counts = {
                            tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                            for tbl in REPORT_TABLES
                        }
                        self._send_json(
                            {
                                "queries": [{"name": k, "sql": v} for k, v in queries.items()],
                                "schema_sqlite": SCHEMA_PATH.read_text(encoding="utf-8"),
                                "table_counts": counts,
                            }
                        )
                    elif path == "/api/sync/logs":
                        logs = [
                            dict(r)
                            for r in conn.execute("SELECT * FROM sync_logs ORDER BY id DESC LIMIT 20").fetchall()
                        ]
                        self._send_json({"logs": logs})
                    else:
                        self._send_json({"error": "Маршрут API не найден."}, status=404)

            self._handle_errors(action)

        def do_POST(self) -> None:
            path = urlparse(self.path).path

            def action() -> None:
                if path == "/api/reset":
                    init_db(db_path=db_path, force_seed=True)
                    self._send_json({"status": "reset_ok"})
                    return

                with open_db(db_path) as conn:
                    if path == "/api/products":
                        data = self._read_json()
                        name = str(data.get("name") or "").strip()
                        sku = str(data.get("sku") or "").strip().upper()
                        category = str(data.get("category") or "Основной ассортимент").strip()
                        if not name:
                            raise ValueError("Укажите название товара.")
                        if not sku:
                            sku = f"EXP-{int(datetime.now().timestamp()) % 100000}"
                        with conn:
                            cur = conn.execute(
                                "INSERT INTO products (sku, name, category) VALUES (?, ?, ?)",
                                (sku, name, category),
                            )
                        self._send_json({"id": cur.lastrowid, "sku": sku, "name": name}, status=201)
                    elif path == "/api/receipts":
                        data = self._read_json()
                        with conn:
                            receipt_id = record_receipt(
                                conn,
                                receipt_date=_parse_date(data.get("receipt_date"), "Дата поступления"),
                                product_id=_parse_int(data.get("product_id"), "Товар", minimum=1),
                                quantity=_parse_int(data.get("quantity"), "Количество", minimum=1),
                                unit_cost=_parse_int(data.get("unit_cost"), "Цена закупки", minimum=0),
                                supplier_name=str(data.get("supplier_name") or "Основной поставщик").strip(),
                                comment=str(data.get("comment") or "").strip(),
                                source="manual",
                            )
                            recalc = recalculate_fifo(conn)
                        self._send_json({"id": receipt_id, "recalculated": recalc}, status=201)
                    elif path == "/api/sales":
                        data = self._read_json()
                        with conn:
                            sale_id = record_sale(
                                conn,
                                sale_date=_parse_date(data.get("sale_date"), "Дата продажи"),
                                marketplace_id=_parse_int(data.get("marketplace_id"), "Площадка", minimum=1),
                                product_id=_parse_int(data.get("product_id"), "Товар", minimum=1),
                                quantity=_parse_int(data.get("quantity"), "Количество", minimum=1),
                                unit_price=_parse_int(data.get("unit_price"), "Цена за единицу", minimum=0),
                                commission_amount=_parse_int(data.get("commission_amount", 0), "Комиссия", minimum=0),
                                logistics_amount=_parse_int(data.get("logistics_amount", 0), "Логистика", minimum=0),
                                ads_amount=_parse_int(data.get("ads_amount", 0), "Реклама", minimum=0),
                                comment=str(data.get("comment") or "").strip(),
                                source="manual",
                            )
                            recalc = recalculate_fifo(conn)
                        self._send_json({"id": sale_id, "recalculated": recalc}, status=201)
                    elif path == "/api/sync/simulate":
                        self._send_json(simulate_marketplace_sync(conn))
                    else:
                        self._send_json({"error": "Маршрут API не найден."}, status=404)

            self._handle_errors(action)

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path
            m_receipt = re.fullmatch(r"/api/receipts/(\d+)", path)
            m_sale = re.fullmatch(r"/api/sales/(\d+)", path)

            def action() -> None:
                with open_db(db_path) as conn:
                    if m_receipt:
                        receipt_id = int(m_receipt.group(1))
                        with conn:
                            cur = conn.execute("DELETE FROM receipts WHERE id = ?", (receipt_id,))
                            if cur.rowcount == 0:
                                raise ValueError("Поступление не найдено.")
                            try:
                                recalc = recalculate_fifo(conn)
                            except InsufficientStockError as exc:
                                raise ValueError(f"Нельзя удалить поступление: {exc}") from exc
                        self._send_json({"deleted": receipt_id, "recalculated": recalc})
                    elif m_sale:
                        sale_id = int(m_sale.group(1))
                        with conn:
                            cur = conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
                            if cur.rowcount == 0:
                                raise ValueError("Продажа не найдена.")
                            recalc = recalculate_fifo(conn)
                        self._send_json({"deleted": sale_id, "recalculated": recalc})
                    else:
                        self._send_json({"error": "Маршрут API не найден."}, status=404)

            self._handle_errors(action)

    return ExpimHandler


def run_server(host: str = "127.0.0.1", port: int = 8000, db_path: Path = DB_PATH) -> None:
    init_db(db_path=db_path, force_seed=False)
    server = ThreadingHTTPServer((host, port), make_handler(db_path))
    print(f"EXPIM Analytics running at http://{host}:{port}")
    print(f"SQLite database: {db_path}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.server_close()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) >= 2 and sys.argv[1].isdigit() else 8000
    run_server(port=port)
