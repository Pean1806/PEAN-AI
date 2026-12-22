"""Database selection and read/write helpers for PEAN AI.

This module never creates or alters tables. PostgreSQL connections are opened
only when an operation is requested; connection details are never returned.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

import streamlit as st

REQUIRED_TABLES = ("videos", "snapshots", "daily_channel_stats", "public_observations")
BIGINT_ID_TABLES = frozenset(("videos", "snapshots", "public_observations"))


class DatabaseConfigurationError(RuntimeError):
    pass


def runtime_environment() -> str:
    try:
        host = (urlparse(st.context.url).hostname or "").casefold()
    except Exception:
        host = ""
    if host == "streamlit.app" or host.endswith(".streamlit.app") or host.endswith(".streamlit.io"):
        return "cloud"
    if host in {"localhost", "127.0.0.1", "::1"}:
        return "local"
    return "unknown"


def get_supabase_db_url() -> str:
    try:
        value = st.secrets["SUPABASE_DB_URL"]
    except Exception:
        value = None
    if isinstance(value, str) and value.strip():
        return value.strip()
    value = os.environ.get("SUPABASE_DB_URL", "").strip()
    return value


def backend_name() -> str:
    if get_supabase_db_url():
        return "postgresql"
    environment = runtime_environment()
    if environment == "local":
        return "sqlite"
    if environment == "cloud":
        raise DatabaseConfigurationError(
            "Thiếu cấu hình SUPABASE_DB_URL. Thêm biến này trong Streamlit Cloud → App settings → Secrets."
        )
    raise DatabaseConfigurationError(
        "Không xác định được môi trường chạy và chưa có SUPABASE_DB_URL; dừng để tránh tạo SQLite ngoài ý muốn."
    )


def sql_placeholders(sql: str, backend: str) -> str:
    return sql.replace("?", "%s") if backend == "postgresql" else sql


@contextmanager
def connect(sqlite_path: Path) -> Iterator[object]:
    backend = backend_name()
    if backend == "sqlite":
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(sqlite_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise DatabaseConfigurationError("Thiếu psycopg 3; cài dependencies từ requirements.txt.") from exc
    url = get_supabase_db_url()
    try:
        with psycopg.connect(url, row_factory=dict_row, connect_timeout=10, sslmode="require") as db:
            yield db
    except Exception as exc:
        # Do not expose driver text because it can include connection details.
        raise DatabaseConfigurationError(
            f"Không kết nối được PostgreSQL ({type(exc).__name__}). Kiểm tra cấu hình Supabase và quyền mạng."
        ) from None


def execute(db, sql: str, params=(), *, backend: str):
    statement = sql_placeholders(sql, backend)
    if backend == "sqlite":
        return db.execute(statement, params)
    return db.execute(statement, params)


class ConnectionAdapter:
    def __init__(self, raw, backend: str):
        self.raw = raw
        self.backend = backend

    def execute(self, sql: str, params=()):
        return execute(self.raw, sql, params, backend=self.backend)

    def insert(self, table: str, columns: tuple[str, ...], values: tuple, *, conflict_sql: str = ""):
        """Insert values, allocating a safe BIGINT PK when PostgreSQL has no default.

        On PostgreSQL, EXCLUSIVE table locks serialize ID allocation against all
        concurrent inserts. The lock remains held until the caller's transaction
        commits or rolls back. SQLite keeps its existing INTEGER PRIMARY KEY path.
        """
        if table not in BIGINT_ID_TABLES:
            raise ValueError("ID allocation is not enabled for this table")
        if self.backend == "postgresql":
            self.execute(f'LOCK TABLE "{table}" IN EXCLUSIVE MODE')
            row = self.execute(f'SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM "{table}"').fetchone()
            next_id = int(row["next_id"])
            all_columns = ("id",) + columns
            all_values = (next_id,) + values
        else:
            all_columns = columns
            all_values = values
        column_sql = ",".join(f'"{column}"' for column in all_columns)
        placeholders = ",".join("?" for _ in all_values)
        statement = f'INSERT INTO "{table}" ({column_sql}) VALUES ({placeholders}) {conflict_sql}'
        return self.execute(statement, all_values)


def check_readiness(sqlite_path: Path) -> dict:
    result = {"backend": None, "ready": False, "counts": {}, "missing_tables": [], "path": None, "error": None}
    try:
        backend = backend_name()
        result["backend"] = backend
        if backend == "sqlite":
            result["path"] = str(sqlite_path.resolve())
            if not sqlite_path.is_file():
                result["error"] = "Database SQLite local chưa tồn tại; chưa tạo file trong bước kiểm tra readiness."
                return result
            uri = f"file:{sqlite_path.resolve().as_posix()}?mode=ro"
            db_context = sqlite3.connect(uri, uri=True)
            db_context.row_factory = sqlite3.Row
        else:
            db_context = connect(sqlite_path)
        with db_context as db:
            if backend == "sqlite":
                available = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            else:
                available = {row["table_name"] for row in db.execute(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
                ).fetchall()}
            for table in REQUIRED_TABLES:
                if table not in available:
                    result["missing_tables"].append(table)
                    continue
                result["counts"][table] = execute(db, f'SELECT COUNT(*) AS n FROM "{table}"', backend=backend).fetchone()["n"]
        if backend == "sqlite":
            db_context.close()
        result["ready"] = not result["missing_tables"]
        if result["missing_tables"]:
            result["error"] = "Thiếu bảng bắt buộc: " + ", ".join(result["missing_tables"])
    except DatabaseConfigurationError as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = f"Kiểm tra database thất bại ({type(exc).__name__})."
    return result
