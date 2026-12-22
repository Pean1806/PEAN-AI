import tempfile
import unittest
import sys
import types
from pathlib import Path
from unittest.mock import patch

import database


class DatabaseTests(unittest.TestCase):
    def test_postgres_insert_allocates_explicit_bigint_id_and_keeps_upsert(self):
        class Cursor:
            def fetchone(self):
                return {"next_id": 9007199254741001}

        class Raw:
            def __init__(self):
                self.calls = []

            def execute(self, sql, params=()):
                self.calls.append((sql, params))
                return Cursor()

        raw = Raw()
        adapter = database.ConnectionAdapter(raw, "postgresql")
        cases = (
            ("videos", ("url", "title"), ("https://tiktok.example/1", "x"),
             "ON CONFLICT(url) DO UPDATE SET title=excluded.title"),
            ("snapshots", ("video_url", "views"), ("https://tiktok.example/1", 4), ""),
            ("public_observations", ("video_url", "raw_json"), ("https://tiktok.example/1", "{}"), ""),
        )
        for table, columns, values, conflict in cases:
            raw.calls.clear()
            adapter.insert(table, columns, values, conflict_sql=conflict)
            lock_sql, select_sql, insert_call = raw.calls
            self.assertEqual(lock_sql[0], f'LOCK TABLE "{table}" IN EXCLUSIVE MODE')
            self.assertEqual(select_sql[0], f'SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM "{table}"')
            self.assertIn(f'INSERT INTO "{table}" ("id",', insert_call[0])
            self.assertIn("%s", insert_call[0])
            self.assertNotIn("RETURNING", insert_call[0].upper())
            self.assertEqual(insert_call[1][0], 9007199254741001)
            self.assertIsInstance(insert_call[1][0], int)
            if conflict:
                self.assertIn(conflict, insert_call[0])

    def test_sqlite_insert_omits_id_for_existing_autoincrement_behavior(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "insert.sqlite3"
            with database.sqlite3.connect(path) as raw:
                raw.execute("CREATE TABLE videos (id INTEGER PRIMARY KEY, url TEXT UNIQUE, title TEXT)")
                adapter = database.ConnectionAdapter(raw, "sqlite")
                adapter.insert("videos", ("url", "title"), ("https://tiktok.example/1", "x"))
                assigned = raw.execute("SELECT id FROM videos").fetchone()[0]
            self.assertEqual(assigned, 1)

    def test_sqlite_readiness_checks_all_existing_tables(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "test.sqlite3"
            with database.sqlite3.connect(path) as db:
                for table in database.REQUIRED_TABLES:
                    db.execute(f'CREATE TABLE "{table}" (id INTEGER)')
            with patch.object(database, "get_supabase_db_url", return_value=""), \
                 patch.object(database, "runtime_environment", return_value="local"):
                result = database.check_readiness(path)
            self.assertTrue(result["ready"])
            self.assertEqual(set(result["counts"]), set(database.REQUIRED_TABLES))

    def test_local_sqlite_does_not_create_missing_tables(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "not-created.sqlite3"
            with patch.object(database, "get_supabase_db_url", return_value=""), \
                 patch.object(database, "runtime_environment", return_value="local"):
                result = database.check_readiness(path)
            self.assertIn("chưa tồn tại", result["error"])
            self.assertFalse(path.exists())

    def test_cloud_without_url_fails_closed_without_sqlite(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "must-not-exist.sqlite3"
            with patch.object(database, "get_supabase_db_url", return_value=""), \
                 patch.object(database, "runtime_environment", return_value="cloud"):
                result = database.check_readiness(path)
            self.assertIn("SUPABASE_DB_URL", result["error"])
            self.assertFalse(path.exists())

    def test_postgres_placeholder_translation_and_no_secret_returned(self):
        self.assertEqual(database.sql_placeholders("SELECT ? AS value", "postgresql"), "SELECT %s AS value")
        with patch.object(database, "get_supabase_db_url", return_value="postgresql://private"):
            self.assertEqual(database.backend_name(), "postgresql")

    def test_postgres_connection_uses_psycopg_ssl_without_exposing_url(self):
        calls = {}
        fake_driver = types.ModuleType("psycopg")
        fake_rows = types.ModuleType("psycopg.rows")
        fake_rows.dict_row = object()

        class FakeConnection:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_connect(url, **kwargs):
            calls.update({"url": url, **kwargs})
            return FakeConnection()

        fake_driver.connect = fake_connect
        fake_driver.rows = fake_rows
        with patch.dict(sys.modules, {"psycopg": fake_driver, "psycopg.rows": fake_rows}), \
             patch.object(database, "backend_name", return_value="postgresql"), \
             patch.object(database, "get_supabase_db_url", return_value="postgresql://private"):
            with database.connect(Path("unused.sqlite3")):
                pass
        self.assertEqual(calls["sslmode"], "require")
        self.assertEqual(calls["connect_timeout"], 10)


if __name__ == "__main__":
    unittest.main()
