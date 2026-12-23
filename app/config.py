from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "expim.db"
SQL_DIR = BASE_DIR / "sql"
SCHEMA_PATH = SQL_DIR / "schema.sql"
REPORTS_PATH = SQL_DIR / "reports.sql"
WEB_DIR = BASE_DIR / "web"
DOCS_DIR = BASE_DIR / "docs"

DEFAULT_DATE_FROM = "2026-12-01"
DEFAULT_DATE_TO = "2026-12-07"
