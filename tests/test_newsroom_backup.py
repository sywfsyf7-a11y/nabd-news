"""Recovery-format integrity and administrator export isolation."""
import gzip
import hashlib
import io
import json
import os
import re
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import psycopg2
from psycopg2 import extensions, sql

import app as news
import newsroom_backup as backup
from newsroom_backup import (
    BackupError, FORMAT, VERSION, JsonText, encode_cell, decode_cell,
    export_snapshot, inspect_snapshot, read_records, restore_empty_database,
)
from newsroom_operations import OPERATIONS_SCHEMA_SQL


DEFAULT_COLUMNS = ["id", "title_ar", "image_data", "rights_record"]
DEFAULT_TYPES = ["bigint", "text", "bytea", "jsonb"]


def snapshot(values=None, *, table="world_pulse_articles", columns=None, column_types=None, version=VERSION):
    values = values if values is not None else [7, "خبر تجريبي", b"\x00\xffimage", JsonText('{"license":"CC0"}')]
    records = [
        {"record": "header", "format": FORMAT, "version": version, "commit": "test-commit"},
        {"record": "table", "name": table, "columns": columns or DEFAULT_COLUMNS,
         "column_types": column_types or DEFAULT_TYPES},
        {"record": "row", "values": [encode_cell(value) for value in values]},
        {"record": "table_end", "rows": 1},
    ]
    content = b"".join((json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode() for record in records)
    end = {"record": "end", "tables": {table: 1}, "sha256": hashlib.sha256(content).hexdigest()}
    return io.BytesIO(gzip.compress(content + (json.dumps(end) + "\n").encode(), mtime=0))


def idle_connection():
    connection = MagicMock()
    connection.get_transaction_status.return_value = extensions.TRANSACTION_STATUS_IDLE
    connection.isolation_level = None
    connection.readonly = None
    connection.deferrable = None
    connection.autocommit = False
    return connection


class BackupFormatTests(unittest.TestCase):
    def test_binary_dates_decimal_json_and_arabic_survive_encoding(self):
        values = [None, True, 11, "نبض نيوز", b"\x00\xff\x01", datetime(2026, 12, 31, tzinfo=timezone.utc),
                  Decimal("123.450"), {"type": "bytes", "value": "ordinary JSON, not a type marker"}]
        self.assertEqual([decode_cell(encode_cell(v)) for v in values], values)
        self.assertEqual(inspect_snapshot(snapshot())["tables"], {"world_pulse_articles": 1})

    def test_json_text_keeps_null_strings_duplicate_keys_and_large_numbers(self):
        documents = ["null", "true", '"نص"', "1.000000000000000000000000001",
                     "1" * 5000, '{"x":1,"x":2}', '[null,{"type":"bytes","value":"data"}]']
        for document in documents:
            with self.subTest(document=document[:80]):
                self.assertEqual(decode_cell(encode_cell(JsonText(document))), JsonText(document))
        self.assertIsNone(decode_cell(encode_cell(None)))

    def test_v1_missing_types_and_invalid_json_are_refused(self):
        sources = [snapshot(version=1), snapshot(column_types=["text"]),
                   snapshot(values=[7, "x", b"x", "null"]),
                   snapshot(values=[7, "x", b"x", JsonText("NaN")]),
                   snapshot(values=[7, "x", b"x", JsonText("{broken}")])]
        for source in sources:
            with self.subTest(), self.assertRaises(BackupError):
                inspect_snapshot(source)

    def test_modified_row_fails_checksum_even_when_gzip_is_valid(self):
        data = gzip.decompress(snapshot().getvalue()).replace("خبر تجريبي".encode(), "خبر معدل".encode())
        with self.assertRaisesRegex(BackupError, "checksum"):
            inspect_snapshot(io.BytesIO(gzip.compress(data)))

    def test_incomplete_footer_and_truncated_gzip_are_rejected(self):
        data = snapshot().getvalue()
        for damaged in (data[:-12], gzip.compress(gzip.decompress(data).rsplit(b"\n", 2)[0] + b"\n")):
            with self.subTest(size=len(damaged)), self.assertRaises(BackupError):
                inspect_snapshot(io.BytesIO(damaged))

    def test_table_and_column_injection_never_reach_database(self):
        for source in (snapshot(table="users"), snapshot(table="world_pulse_articles; DROP TABLE users"),
                       snapshot(columns=["id", "id", "image_data", "rights_record"]),
                       snapshot(columns=["id", "title; --", "image_data", "rights_record"])):
            connection = MagicMock()
            with self.assertRaises(BackupError):
                restore_empty_database(connection, source)
            connection.cursor.assert_not_called()

    def test_decompression_limit_prevents_unbounded_input(self):
        with self.assertRaisesRegex(BackupError, "size_limit"):
            list(read_records(snapshot(), max_bytes=100))

    def test_restore_refuses_nonempty_destination_and_rolls_back(self):
        connection = idle_connection()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (True,)
        with patch.object(backup, "_application_tables", return_value=["world_pulse_articles"]), \
             self.assertRaisesRegex(BackupError, "destination_not_empty"):
            restore_empty_database(connection, snapshot())
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()
        self.assertFalse(any("INSERT" in str(call.args[0]) for call in cursor.execute.call_args_list))

    def test_restore_rejects_schema_difference_instead_of_silently_dropping_columns(self):
        connection = idle_connection()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (False,)
        with patch.object(backup, "_application_tables", return_value=["world_pulse_articles"]), \
             patch.object(backup, "_table_columns", return_value=(["id", "title_ar"], ["bigint", "text"])), \
             self.assertRaisesRegex(BackupError, "schema_mismatch"):
            restore_empty_database(connection, snapshot())
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()

    def test_input_is_frozen_once_before_validation_and_restore(self):
        class ReplacingSource(io.BytesIO):
            rewinds = 0

            def seek(self, offset, whence=0):
                if offset == 0 and whence == 0:
                    self.rewinds += 1
                    if self.rewinds == 2:
                        super().seek(0)
                        self.truncate()
                        self.write(snapshot(values=[99, "changed", b"x", JsonText("null")]).getvalue())
                return super().seek(offset, whence)

        source = ReplacingSource(snapshot().getvalue())
        connection = idle_connection()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (False,)
        with patch.object(backup, "_application_tables", return_value=["world_pulse_articles"]), \
             patch.object(backup, "_table_columns", return_value=(DEFAULT_COLUMNS, DEFAULT_TYPES)), \
             patch.object(backup, "_restart_table_sequences"), patch.object(backup, "_clear_transient_state", return_value={}):
            manifest = restore_empty_database(connection, source)
        inserts = [call for call in cursor.execute.call_args_list if "INSERT" in str(call.args[0])]
        self.assertEqual(source.rewinds, 1)
        self.assertEqual(inserts[0].args[1][:2], [7, "خبر تجريبي"])
        self.assertEqual(manifest["tables"], manifest["restored_tables"])

    def test_compressed_copy_is_bounded_before_database_use(self):
        connection = idle_connection()
        with patch.object(backup, "MAX_COMPRESSED_BYTES", 10), self.assertRaisesRegex(BackupError, "size_limit"):
            restore_empty_database(connection, snapshot())
        connection.set_session.assert_not_called()
        connection.cursor.assert_not_called()

    def test_active_connection_is_refused_without_rolling_back_caller_work(self):
        connection = idle_connection()
        connection.get_transaction_status.return_value = extensions.TRANSACTION_STATUS_INTRANS
        with self.assertRaisesRegex(BackupError, "connection_not_idle"):
            export_snapshot(connection)
        connection.rollback.assert_not_called()
        connection.set_session.assert_not_called()

    def test_failed_session_reset_closes_connection_before_pool_can_reuse_it(self):
        connection = idle_connection()
        connection.set_session.side_effect = [None, RuntimeError("reset failed")]
        with patch.object(backup, "_application_tables", side_effect=BackupError("application_tables_unavailable")), \
             self.assertRaisesRegex(RuntimeError, "reset failed"):
            export_snapshot(connection)
        connection.close.assert_called_once()


class AdminBackupTests(unittest.TestCase):
    def client(self):
        client = news.app.test_client()
        with client.session_transaction() as session:
            session["wp_admin_authenticated"] = True
            session["wp_admin_csrf"] = "backup-csrf"
        return client

    def test_anonymous_cannot_read_or_create_snapshot(self):
        with patch.object(news, "_admin_enabled", return_value=True), patch("newsroom_backup.export_snapshot") as export:
            for method in ("get", "post"):
                response = getattr(news.app.test_client(), method)("/admin/backup")
                self.assertEqual(response.status_code, 302)
            export.assert_not_called()

    def test_get_is_read_only_and_not_cached(self):
        with patch.object(news, "_admin_enabled", return_value=True), patch("newsroom_backup.export_snapshot") as export:
            response = self.client().get("/admin/backup")
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertIn("تجهيز النسخة وتنزيلها", response.get_data(as_text=True))
            export.assert_not_called()

    def test_csrf_required_before_reading_database(self):
        with patch.object(news, "_admin_enabled", return_value=True), patch("newsroom_backup.export_snapshot") as export:
            response = self.client().post("/admin/backup", data={"action": "download_backup"})
            self.assertEqual(response.status_code, 400)
            export.assert_not_called()

    def test_complete_download_is_private_and_releases_connection(self):
        file = snapshot()
        expected = file.getvalue()
        connection = MagicMock()
        manifest = {"tables": {"world_pulse_articles": 1}, "compressed_bytes": len(expected)}
        with patch.object(news, "_admin_enabled", return_value=True), patch.object(news, "_ensure_schema", return_value=True), \
             patch.object(news, "_connect_db", return_value=connection), patch.object(news, "_release_db_connection") as release, \
             patch("newsroom_backup.export_snapshot", return_value=(file, manifest)):
            response = self.client().post("/admin/backup", data={"action": "download_backup", "csrf_token": "backup-csrf"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, expected)
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertIn("no-store", response.headers["Cache-Control"])
            release.assert_called_once_with(connection)
            response.close()

    def test_size_and_time_limits_explain_different_recovery_paths(self):
        for code, expected in (("backup_size_limit", "PostgreSQL"), ("backup_time_limit", "بمهلة أطول")):
            with self.subTest(code=code), patch.object(news, "_admin_enabled", return_value=True), \
                 patch.object(news, "_ensure_schema", return_value=True), \
                 patch.object(news, "_connect_db", return_value=MagicMock()), \
                 patch.object(news, "_release_db_connection"), \
                 patch("newsroom_backup.export_snapshot", side_effect=BackupError(code)):
                response = self.client().post("/admin/backup", data={"action": "download_backup", "csrf_token": "backup-csrf"})
                self.assertEqual(response.status_code, 503)
                self.assertIn(expected, response.get_data(as_text=True))


@unittest.skipUnless(os.getenv("NABD_TEST_DATABASE_URL"), "Set NABD_TEST_DATABASE_URL to a local test PostgreSQL database")
class PostgreSQLBackupTests(unittest.TestCase):
    """Real transactions in unique disposable databases, never in the configured app DB."""

    @classmethod
    def setUpClass(cls):
        cls.parameters = extensions.parse_dsn(os.environ["NABD_TEST_DATABASE_URL"])
        if cls.parameters.get("host") not in {"127.0.0.1", "localhost", "::1"} or (
            cls.parameters.get("hostaddr") and cls.parameters["hostaddr"] not in {"127.0.0.1", "::1"}
        ) or not re.search(r"(?:^|_)test(?:_|$)", cls.parameters.get("dbname", "")):
            raise RuntimeError("Backup tests require a loopback host and an explicitly named test database")
        cls.parameters.update(sslmode="disable", connect_timeout=3, application_name="nabd-backup-tests")
        cls.admin = psycopg2.connect(**cls.parameters)
        cls.admin.autocommit = True
        cls.databases = []
        cls.addClassCleanup(cls.drop_databases)
        for suffix in ("source", "destination"):
            name = "nabd_backup_test_" + uuid4().hex[:12] + "_" + suffix
            with cls.admin.cursor() as cursor:
                cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            cls.databases.append(name)

    @classmethod
    def drop_databases(cls):
        try:
            for name in cls.databases:
                with cls.admin.cursor() as cursor:
                    cursor.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (name,))
                    cursor.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        finally:
            cls.admin.close()

    def setUp(self):
        self.connections = []
        for name in self.databases:
            connection = psycopg2.connect(**{**self.parameters, "dbname": name})
            self.addCleanup(connection.close)
            with connection.cursor() as cursor:
                cursor.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
                cursor.execute("""
                    CREATE TABLE world_pulse_articles (
                        id BIGSERIAL PRIMARY KEY, title_ar TEXT NOT NULL,
                        document JSONB, payload JSON, image_data BYTEA,
                        created_at TIMESTAMPTZ, report_date DATE, total NUMERIC(40,20), owner_id UUID
                    );
                    CREATE TABLE world_pulse_generated_images (
                        image_id TEXT PRIMARY KEY, mime_type TEXT NOT NULL, image_data BYTEA NOT NULL
                    )
                """)
            connection.commit()
            self.connections.append(connection)
        self.source, self.destination = self.connections

    def execute(self, connection, statement, parameters=None):
        with connection.cursor() as cursor:
            cursor.execute(statement, parameters)
        connection.commit()

    def rows(self, connection, statement):
        with connection.cursor() as cursor:
            cursor.execute(statement)
            result = cursor.fetchall()
        connection.rollback()
        return result

    def seed_article(self, article_id=42):
        self.execute(self.source, "INSERT INTO world_pulse_articles (id, title_ar) VALUES (%s, %s)",
                     (article_id, "خبر محفوظ"))

    def exported(self):
        file, manifest = export_snapshot(self.source, commit="isolated-postgres-test")
        self.addCleanup(file.close)
        return file, manifest

    def test_json_jsonb_nulls_precision_bytes_dates_and_sequences_round_trip(self):
        documents = [None, "null", "true", '"نبض نيوز"', "123456789.12345678901234567890123456789",
                     '[null,false,{"nested":1}]', '{"repeat":1,"repeat":2,"big":123456789012345678901234567890}']
        moment = datetime(2026, 12, 31, 12, 30, 5, 123456, tzinfo=timezone.utc)
        for index, document in enumerate(documents, 1):
            self.execute(self.source, """INSERT INTO world_pulse_articles
                (title_ar, document, payload, image_data, created_at, report_date, total, owner_id)
                VALUES (%s, %s::jsonb, %s::json, %s, %s, %s, %s, %s)""",
                (f"خبر {index}", document, document, b"\x00\xff\x80" + bytes([index]), moment,
                 date(2026, 12, 31), Decimal("123456789.12345678901234567890"), str(UUID(int=index))))
        self.execute(self.source, "INSERT INTO world_pulse_generated_images VALUES (%s, %s, %s)",
                     ("archived-image", "image/png", bytes(range(256)) * 4))
        query = """SELECT id, title_ar, document::text, document IS NULL, payload::text, payload IS NULL,
            image_data, created_at, report_date, total, owner_id::text FROM world_pulse_articles ORDER BY id"""
        expected = self.rows(self.source, query)
        file, manifest = self.exported()
        result = restore_empty_database(self.destination, file)
        self.assertEqual(self.rows(self.destination, query), expected)
        self.assertEqual(result["version"], 2)
        self.assertEqual(result["sha256"], manifest["sha256"])
        self.assertEqual(result["restored_tables"], manifest["tables"])
        self.assertEqual(self.rows(self.destination, "SELECT image_data FROM world_pulse_generated_images"),
                         self.rows(self.source, "SELECT image_data FROM world_pulse_generated_images"))
        self.assertIsNone(expected[0][2])  # SQL NULL
        self.assertEqual(expected[1][2:4], ("null", False))  # JSON null is a document.
        self.execute(self.destination, "INSERT INTO world_pulse_articles (title_ar) VALUES ('after restore')")
        self.assertEqual(self.rows(self.destination, "SELECT MAX(id) FROM world_pulse_articles"), [(len(documents) + 1,)])

    def test_nonempty_application_table_absent_from_backup_refuses_restore(self):
        self.seed_article()
        file, _ = self.exported()
        self.execute(self.destination, "CREATE TABLE world_pulse_extra_controls (key TEXT); "
                     "INSERT INTO world_pulse_extra_controls VALUES ('must survive')")
        with self.assertRaisesRegex(BackupError, "destination_not_empty"):
            restore_empty_database(self.destination, file)
        self.assertEqual(self.rows(self.destination, "SELECT key FROM world_pulse_extra_controls"), [("must survive",)])
        self.assertEqual(self.rows(self.destination, "SELECT COUNT(*) FROM world_pulse_articles"), [(0,)])

    def test_writer_commit_between_enumeration_and_lock_is_seen(self):
        self.seed_article()
        file, _ = self.exported()
        writer = psycopg2.connect(**{**self.parameters, "dbname": self.databases[1]})
        self.addCleanup(writer.close)
        actual = backup._application_tables
        calls = 0

        def enumerate_then_write(cursor):
            nonlocal calls
            result = actual(cursor)
            calls += 1
            if calls == 1:
                self.execute(writer, "INSERT INTO world_pulse_articles (title_ar) VALUES ('concurrent row')")
            return result

        with patch.object(backup, "_application_tables", side_effect=enumerate_then_write), \
             self.assertRaisesRegex(BackupError, "destination_not_empty"):
            restore_empty_database(self.destination, file)
        self.assertEqual(self.rows(self.destination, "SELECT title_ar FROM world_pulse_articles"), [("concurrent row",)])

    def test_type_mismatch_refuses_restore_with_empty_tables_unchanged(self):
        self.seed_article()
        file, _ = self.exported()
        self.execute(self.destination, "ALTER TABLE world_pulse_articles ALTER COLUMN document TYPE TEXT USING document::text")
        with self.assertRaisesRegex(BackupError, "destination_schema_mismatch"):
            restore_empty_database(self.destination, file)
        self.assertEqual(self.rows(self.destination, "SELECT COUNT(*) FROM world_pulse_articles"), [(0,)])

    def test_late_failure_rolls_back_rows_and_sequence_restart(self):
        self.seed_article()
        file, _ = self.exported()
        self.execute(self.destination, "SELECT setval('world_pulse_articles_id_seq', 101, false)")
        before = self.rows(self.destination, "SELECT last_value, is_called FROM world_pulse_articles_id_seq")
        actual = backup._restart_table_sequences
        restarted = []

        def restart_then_fail(cursor, table):
            actual(cursor, table)
            if table == "world_pulse_articles":
                restarted.append(table)
                raise RuntimeError("injected failure after transactional sequence restart")

        with patch.object(backup, "_restart_table_sequences", side_effect=restart_then_fail), \
             self.assertRaisesRegex(RuntimeError, "injected failure"):
            restore_empty_database(self.destination, file)
        self.assertEqual(restarted, ["world_pulse_articles"])
        self.assertEqual(self.rows(self.destination, "SELECT COUNT(*) FROM world_pulse_articles"), [(0,)])
        self.assertEqual(self.rows(self.destination, "SELECT last_value, is_called FROM world_pulse_articles_id_seq"), before)

    def test_transient_state_is_cleared_but_audit_and_editorial_history_survive(self):
        for connection in self.connections:
            self.execute(connection, OPERATIONS_SCHEMA_SQL)
            self.execute(connection, "CREATE TABLE world_pulse_editorial_reviews (id BIGSERIAL PRIMARY KEY, "
                         "article_id BIGINT REFERENCES world_pulse_articles(id), evidence_urls JSONB NOT NULL)")
        self.seed_article()
        self.execute(self.source, """INSERT INTO world_pulse_job_leases (job_key, owner_token, job_kind, expires_at)
            VALUES ('newsroom_writer', 'stale-owner', 'news_refresh', NOW() + INTERVAL '1 day');
            INSERT INTO world_pulse_admin_login_limits (client_key, attempts) VALUES ('old-client', 9);
            INSERT INTO world_pulse_operation_runs (run_id, job_kind, status, stage, counts, reason)
            VALUES ('running-job', 'news_refresh', 'running', 'discovery', '{"fetched":8}', 'old reason'),
                   ('finished-job', 'news_refresh', 'succeeded', 'finished', '{"published":2}', '');
            INSERT INTO world_pulse_admin_request_audit (endpoint, action, target, response_status)
            VALUES ('admin_editorial', 'approve', 'saved-article', 200);
            INSERT INTO world_pulse_editorial_reviews (article_id, evidence_urls)
            VALUES (42, '["https://example.test/evidence"]')""")
        expected_audit = self.rows(self.source, "SELECT * FROM world_pulse_admin_request_audit")
        expected_reviews = self.rows(self.source, "SELECT * FROM world_pulse_editorial_reviews")
        file, _ = self.exported()
        result = restore_empty_database(self.destination, file)
        for table in ("world_pulse_job_leases", "world_pulse_admin_login_limits"):
            self.assertEqual(self.rows(self.destination, f"SELECT COUNT(*) FROM {table}"), [(0,)])
            self.assertEqual(result["transient_cleanup"][table], 1)
            self.assertEqual(result["tables"][table], 1)
            self.assertEqual(result["restored_tables"][table], 0)
        runs = self.rows(self.destination, "SELECT run_id, status, stage, ended_at IS NOT NULL, reason, counts "
                         "FROM world_pulse_operation_runs ORDER BY run_id")
        self.assertEqual(runs[0][1:3], ("succeeded", "finished"))
        self.assertEqual(runs[1][1:4], ("interrupted", "interrupted", True))
        self.assertIn("old reason", runs[1][4])
        self.assertIn("backup_restored", runs[1][4])
        self.assertEqual(runs[1][5], {"fetched": 8})
        self.assertEqual(self.rows(self.destination, "SELECT * FROM world_pulse_admin_request_audit"), expected_audit)
        self.assertEqual(self.rows(self.destination, "SELECT * FROM world_pulse_editorial_reviews"), expected_reviews)

    def test_export_success_and_failure_restore_session_before_reuse(self):
        self.seed_article()
        for custom in (False, True):
            if custom:
                self.source.set_session(isolation_level="SERIALIZABLE", readonly=False, deferrable=True, autocommit=True)
            before = tuple(getattr(self.source, key) for key in ("isolation_level", "readonly", "deferrable", "autocommit"))
            file, _ = export_snapshot(self.source)
            file.close()
            self.assertEqual(tuple(getattr(self.source, key) for key in
                                   ("isolation_level", "readonly", "deferrable", "autocommit")), before)
            self.execute(self.source, "INSERT INTO world_pulse_articles (title_ar) VALUES ('write after export')")
            with self.assertRaisesRegex(BackupError, "backup_size_limit"):
                export_snapshot(self.source, max_bytes=1)
            self.assertEqual(tuple(getattr(self.source, key) for key in
                                   ("isolation_level", "readonly", "deferrable", "autocommit")), before)
            self.execute(self.source, "INSERT INTO world_pulse_articles (title_ar) VALUES ('write after failed export')")

    def test_rls_filtered_reader_export_is_refused_but_owner_export_succeeds(self):
        self.seed_article()
        role = "nabd_backup_test_reader_" + uuid4().hex[:12]
        with self.admin.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS").format(sql.Identifier(role)))

        def remove_role():
            self.execute(self.source, sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            with self.admin.cursor() as cursor:
                cursor.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

        self.addCleanup(remove_role)
        self.execute(self.source, sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
        self.execute(self.source, sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(role)))
        self.execute(self.source, "ALTER TABLE world_pulse_articles ENABLE ROW LEVEL SECURITY")
        reader = psycopg2.connect(**{**self.parameters, "dbname": self.databases[0]})
        self.addCleanup(reader.close)
        self.execute(reader, sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        # This role has SELECT, but no RLS policy: an ordinary read silently hides the row.
        self.assertEqual(self.rows(reader, "SELECT COUNT(*) FROM world_pulse_articles"), [(0,)])
        returned = None
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            returned = export_snapshot(reader)
        self.assertIsNone(returned)
        self.assertEqual(self.rows(reader, "SHOW row_security"), [("on",)])
        # The owner can read all rows; the same export path succeeds without changing RLS.
        file, manifest = self.exported()
        self.assertEqual(manifest["tables"]["world_pulse_articles"], 1)
        self.assertEqual(inspect_snapshot(file)["tables"], manifest["tables"])

    def test_oversized_image_is_rejected_before_named_cursor_transfer(self):
        self.execute(self.source, "INSERT INTO world_pulse_generated_images VALUES ('large', 'image/png', %s)", (b"x" * 5000,))
        named_cursors = []
        underlying = self.source

        class ObservedConnection:
            def __getattr__(self, name):
                return getattr(underlying, name)

            def cursor(self, *args, **kwargs):
                if kwargs.get("name"):
                    named_cursors.append(kwargs["name"])
                return underlying.cursor(*args, **kwargs)

        with patch.object(backup, "MAX_RECORD_BYTES", 1024), self.assertRaisesRegex(BackupError, "backup_size_limit"):
            export_snapshot(ObservedConnection())
        self.assertEqual(named_cursors, ["nabd_backup_0"])  # No image cursor was opened.
        self.execute(self.source, "INSERT INTO world_pulse_articles (title_ar) VALUES ('still writable')")

    def test_export_uses_one_consistent_snapshot_during_concurrent_writes(self):
        self.seed_article()
        self.execute(self.source, "INSERT INTO world_pulse_generated_images VALUES ('image', 'before', 'old'::bytea)")
        writer = psycopg2.connect(**{**self.parameters, "dbname": self.databases[0]})
        self.addCleanup(writer.close)
        actual = backup._table_columns

        def update_between_tables(cursor, table):
            if table == "world_pulse_generated_images":
                self.execute(writer, "UPDATE world_pulse_articles SET title_ar = 'changed'; "
                             "UPDATE world_pulse_generated_images SET mime_type = 'after'")
            return actual(cursor, table)

        with patch.object(backup, "_table_columns", side_effect=update_between_tables):
            file, _ = self.exported()
        restore_empty_database(self.destination, file)
        self.assertEqual(self.rows(self.destination, "SELECT title_ar FROM world_pulse_articles"), [("خبر محفوظ",)])
        self.assertEqual(self.rows(self.destination, "SELECT mime_type FROM world_pulse_generated_images"), [("before",)])
        self.assertEqual(self.rows(self.source, "SELECT mime_type FROM world_pulse_generated_images"), [("after",)])


if __name__ == "__main__":
    unittest.main()
