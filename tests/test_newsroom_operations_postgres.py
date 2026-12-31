"""Optional real PostgreSQL tests; never connect outside a dedicated local test DB.

Run with NABD_TEST_DATABASE_URL pointing to database ``nabd_test`` on loopback.
Each test class owns a random schema, independent of backup/public-schema tests.
Without that explicit environment variable the entire class is skipped.
The test connection must also be able to create and assume temporary test roles.
"""
from concurrent.futures import ThreadPoolExecutor
import os
import threading
import time
import unittest
import uuid

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import parse_dsn

from newsroom_operations import (
    LeaseLost, OperationsStore, OPERATIONS_SCHEMA_SQL,
    PRIVATE_APP_SCHEMA_SECURITY_SQL, PRIVATE_APP_TABLES,
)


TEST_DSN = os.getenv("NABD_TEST_DATABASE_URL", "").strip()


@unittest.skipUnless(TEST_DSN, "NABD_TEST_DATABASE_URL is not configured")
class PostgreSQLOperationsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = parse_dsn(TEST_DSN)
        if config.get("host") not in {"127.0.0.1", "localhost", "::1"} or config.get("dbname") != "nabd_test":
            raise RuntimeError("Operations integration tests require loopback and database nabd_test")
        cls.schema = "nabd_operations_test_" + uuid.uuid4().hex
        cls.admin = psycopg2.connect(TEST_DSN, connect_timeout=5)
        cls.admin.autocommit = True
        with cls.admin.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {} ").format(sql.Identifier(cls.schema)))
        try:
            with cls.connect() as conn, conn.cursor() as cur:
                cur.execute(OPERATIONS_SCHEMA_SQL)
                cur.execute(PRIVATE_APP_SCHEMA_SECURITY_SQL)
                # A second execution represents an ordinary application restart.
                cur.execute(OPERATIONS_SCHEMA_SQL)
                cur.execute(PRIVATE_APP_SCHEMA_SECURITY_SQL)
                cur.execute("CREATE TABLE fence_probe (probe_key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "admin", None) is not None:
            with cls.admin.cursor() as cur:
                cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(cls.schema)))
            cls.admin.close()

    @classmethod
    def connect(cls, application_name="nabd-operations-test"):
        return psycopg2.connect(
            TEST_DSN, connect_timeout=5, application_name=application_name,
            options=f"-c search_path={cls.schema} -c statement_timeout=5000 -c lock_timeout=4000",
        )

    def store(self, application_name="nabd-operations-test", **kwargs):
        return OperationsStore(lambda: self.connect(application_name), lambda conn: conn.close(), lambda: True, **kwargs)

    def setUp(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""TRUNCATE world_pulse_job_leases, world_pulse_operation_runs,
                           world_pulse_admin_request_audit, world_pulse_admin_login_limits,
                           fence_probe RESTART IDENTITY""")

    def expire(self, owner):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE world_pulse_job_leases SET expires_at=NOW()-INTERVAL '1 second' WHERE owner_token=%s", (owner,))

    def test_competing_connections_have_exactly_one_owner_across_both_job_kinds(self):
        barrier = threading.Barrier(8)

        def attempt(number):
            barrier.wait(timeout=5)
            return self.store().claim("news_refresh" if number % 2 else "image_repair")

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(attempt, range(8)))
        acquired = [owner for state, owner in results if state == "acquired"]
        self.assertEqual(len(acquired), 1)
        self.assertEqual(sum(state == "busy" for state, _ in results), 7)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT owner_token FROM world_pulse_job_leases")
            self.assertEqual(cur.fetchall(), [(acquired[0],)])

    def test_expired_owner_cannot_renew_release_or_fence_new_owner(self):
        store = self.store()
        state, old_owner = store.claim("news_refresh")
        self.assertEqual(state, "acquired")
        self.assertTrue(store.renew(old_owner))
        self.expire(old_owner)
        self.assertFalse(store.renew(old_owner))
        state, new_owner = self.store().claim("image_repair")
        self.assertEqual(state, "acquired")
        self.assertNotEqual(old_owner, new_owner)
        self.assertFalse(store.release_lease(old_owner))
        with self.connect() as conn, conn.cursor() as cur:
            with self.assertRaises(LeaseLost):
                store.fence(cur, old_owner)
            conn.rollback()
        self.assertTrue(store.renew(new_owner))

    def test_fence_holds_ownership_until_write_transaction_commits(self):
        store = self.store()
        _, old_owner = store.claim("news_refresh")
        writer = self.connect()
        try:
            with writer.cursor() as cur:
                store.fence(cur, old_owner)
                cur.execute("INSERT INTO fence_probe VALUES ('story', 1)")
                # Make replacement eligible after commit, while the fence still
                # owns the row lock and protects the story transaction.
                cur.execute("UPDATE world_pulse_job_leases SET expires_at=NOW()-INTERVAL '1 second'")
            started = time.monotonic()
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.store("nabd-operations-contender").claim, "image_repair")
                waiting = False
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with self.connect() as check, check.cursor() as cur:
                        cur.execute("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE application_name=%s AND wait_event_type='Lock')", ("nabd-operations-contender",))
                        waiting = cur.fetchone()[0]
                    if waiting:
                        break
                    time.sleep(.02)
                self.assertTrue(waiting, "replacement must wait for the fenced transaction")
                self.assertFalse(future.done())
                writer.commit()
                state, new_owner = future.result(timeout=5)
            self.assertEqual(state, "acquired")
            self.assertLess(time.monotonic() - started, 4)
            with self.connect() as conn, conn.cursor() as cur:
                with self.assertRaises(LeaseLost):
                    store.fence(cur, old_owner)
                    cur.execute("UPDATE fence_probe SET value=99 WHERE probe_key='story'")
                conn.rollback()
                cur.execute("SELECT value FROM fence_probe WHERE probe_key='story'")
                self.assertEqual(cur.fetchone()[0], 1)
                cur.execute("SELECT owner_token FROM world_pulse_job_leases")
                self.assertEqual(cur.fetchone()[0], new_owner)
        finally:
            writer.rollback()
            writer.close()

    def test_transaction_rollback_discards_payload_and_releases_the_row_lock(self):
        store = self.store()
        _, owner = store.claim("news_refresh")
        conn = self.connect()
        try:
            with conn.cursor() as cur:
                store.fence(cur, owner)
                cur.execute("INSERT INTO fence_probe VALUES ('rolled-back', 1)")
            conn.rollback()
        finally:
            conn.close()
        self.assertTrue(store.release_lease(owner))
        self.assertEqual(self.store().claim("image_repair")[0], "acquired")
        with self.connect() as check, check.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM fence_probe")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_run_history_is_durable_counts_are_json_and_retention_is_bounded(self):
        store = self.store(history_limit=20)
        _, owner = store.claim("news_refresh")
        self.assertTrue(store.start_run(owner, "news_refresh"))
        self.assertTrue(store.progress(owner, "queue", {"queue_before": 3, "secret": "never-store"}))
        self.assertTrue(store.progress(owner, "saving", {"saved": 1}))
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO world_pulse_operation_runs
                (run_id,job_kind,status,stage,started_at,ended_at)
                SELECT 'old-'||n, 'news_refresh', 'success', 'complete',
                       NOW()-n*INTERVAL '1 minute', NOW()-n*INTERVAL '1 minute'
                FROM generate_series(1,25) AS n""")
        self.assertTrue(store.finish(owner, "success", "", 3.456))
        self.assertTrue(store.release_lease(owner))
        snapshot = self.store().snapshot()
        self.assertTrue(snapshot["available"])
        self.assertIsNone(snapshot["active"])
        self.assertEqual(len(snapshot["runs"]), 20)
        current = snapshot["runs"][0]
        self.assertEqual(current["status"], "success")
        self.assertEqual(current["stage"], "complete")
        self.assertEqual(current["counts"], {"queue_before": 3, "saved": 1})
        self.assertNotIn("never-store", repr(snapshot))

    def test_new_owner_marks_orphan_interrupted_without_old_finish_overwriting_it(self):
        store = self.store()
        _, old_owner = store.claim("news_refresh")
        self.assertTrue(store.start_run(old_owner, "news_refresh"))
        self.expire(old_owner)
        _, new_owner = self.store().claim("image_repair")
        self.assertTrue(self.store().start_run(new_owner, "image_repair"))
        self.assertTrue(store.finish(old_owner, "success", "", 7))
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT status,reason FROM world_pulse_operation_runs WHERE run_id=%s", (old_owner,))
            self.assertEqual(cur.fetchone(), ("interrupted", "lease_expired"))

    def test_login_limit_is_shared_atomic_and_can_expire_or_reset(self):
        store = self.store()
        for _ in range(5):
            allowed, remaining = store.login_attempt("pseudonymous-client", limit=5, window=900)
            self.assertTrue(allowed)
            self.assertGreater(remaining, 0)
        self.assertFalse(self.store().login_attempt("pseudonymous-client", limit=5, window=900)[0])
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE world_pulse_admin_login_limits SET window_started_at=NOW()-INTERVAL '16 minutes'")
        self.assertTrue(self.store().login_attempt("pseudonymous-client", limit=5, window=900)[0])
        store.clear_login_attempts("pseudonymous-client")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM world_pulse_admin_login_limits")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_audit_has_bounded_retention_and_snapshot_works_across_connections(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO world_pulse_admin_request_audit
                (endpoint,action,target,response_status,occurred_at)
                SELECT 'admin_monitor','test_image_search','',200,NOW()-n*INTERVAL '1 minute'
                FROM generate_series(1,205) AS n""")
            cur.execute("""INSERT INTO world_pulse_admin_request_audit
                (endpoint,action,target,response_status,occurred_at)
                VALUES ('admin_monitor','old','',200,NOW()-INTERVAL '31 days')""")
        self.assertTrue(self.store().audit_request("admin_articles", "hide_article", "story-1", 302))
        snapshot = self.store().snapshot()
        self.assertEqual(snapshot["audit"][0]["target"], "story-1")
        self.assertEqual(snapshot["audit"][0]["response_status"], 302)
        self.assertEqual(len(snapshot["audit"]), 20)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*),COUNT(*) FILTER (WHERE occurred_at<NOW()-INTERVAL '30 days') FROM world_pulse_admin_request_audit")
            count, old_count = cur.fetchone()
            self.assertLessEqual(count, 200)
            self.assertEqual(old_count, 0)

    def test_non_owner_with_dml_grants_cannot_access_operations_rows(self):
        store = self.store()
        state, owner = store.claim("news_refresh")
        self.assertEqual(state, "acquired")
        self.assertTrue(store.start_run(owner, "news_refresh"))
        self.assertTrue(store.login_attempt("test-client", limit=5, window=900)[0])
        self.assertTrue(store.audit_request("admin_monitor", "test_image_search", "", 200))
        tables = {
            "world_pulse_job_leases": (
                "job_kind",
                "(job_key,owner_token,job_kind,expires_at) VALUES ('other','other','news_refresh',NOW()+INTERVAL '1 minute')",
            ),
            "world_pulse_operation_runs": ("stage", "(run_id,job_kind) VALUES ('other','news_refresh')"),
            "world_pulse_admin_request_audit": ("target", "(endpoint,action,response_status) VALUES ('admin_monitor','test',200)"),
            "world_pulse_admin_login_limits": ("attempts", "(client_key,attempts) VALUES ('other',1)"),
        }
        role = "nabd_operations_reader_" + uuid.uuid4().hex
        with self.admin.cursor() as cur:
            cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(sql.Identifier(role)))
        reader = None
        try:
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(self.schema), sql.Identifier(role)))
                cur.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(self.schema), sql.Identifier(role)))
                cur.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(sql.Identifier(self.schema), sql.Identifier(role)))
                cur.execute("INSERT INTO fence_probe VALUES ('visible-control',1)")
            reader = self.connect()
            reader.autocommit = True
            with reader.cursor() as cur:
                cur.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
                cur.execute("SELECT value FROM fence_probe")
                self.assertEqual(cur.fetchall(), [(1,)])
                for table, (column, insert) in tables.items():
                    with self.subTest(table=table):
                        cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table)))
                        self.assertEqual(cur.fetchone()[0], 0)
                        cur.execute(sql.SQL("UPDATE {} SET {}={}").format(sql.Identifier(table), sql.Identifier(column), sql.Identifier(column)))
                        self.assertEqual(cur.rowcount, 0)
                        cur.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(table)))
                        self.assertEqual(cur.rowcount, 0)
                        with self.assertRaises(psycopg2.errors.InsufficientPrivilege) as denied:
                            cur.execute(sql.SQL("INSERT INTO {} ").format(sql.Identifier(table)) + sql.SQL(insert))
                        self.assertIn("row-level security", str(denied.exception))
            # The private owner still sees every row and can use all store operations.
            with self.connect() as conn, conn.cursor() as cur:
                for table in tables:
                    cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table)))
                    self.assertEqual(cur.fetchone()[0], 1)
            self.assertTrue(store.renew(owner))
            self.assertTrue(store.progress(owner, "saving", {"saved": 1}))
            self.assertTrue(store.finish(owner, "success", "", 1))
            self.assertTrue(store.snapshot()["available"])
            self.assertTrue(store.release_lease(owner))
            store.clear_login_attempts("test-client")
        finally:
            if reader is not None:
                reader.close()
            with self.admin.cursor() as cur:
                cur.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                cur.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


if __name__ == "__main__":
    unittest.main()
