"""Optional PostgreSQL checks for the private Flask schema and Supabase API grants.

Only NABD_TEST_DATABASE_URL on loopback/database nabd_test is accepted. The test
connection must create schemas/roles and SET ROLE. Every table lives in a random
schema; existing anon/authenticated/service_role attributes are never changed.
"""
import os
import unittest
from unittest.mock import patch
import uuid

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import parse_dsn

from newsroom_operations import OperationsStore, PRIVATE_APP_TABLES


TEST_DSN = os.getenv("NABD_TEST_DATABASE_URL", "").strip()


@unittest.skipUnless(TEST_DSN, "NABD_TEST_DATABASE_URL is not configured")
class PostgreSQLPrivateSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = parse_dsn(TEST_DSN)
        if config.get("host") not in {"127.0.0.1", "localhost", "::1"} or config.get("dbname") != "nabd_test":
            raise RuntimeError("Private schema tests require loopback and database nabd_test")
        with patch.dict(os.environ, {
            "NEWS_AUTO_FETCH": "0", "NEWS_SCHEDULER_ENABLED": "0",
            "DATABASE_URL": "", "SUPABASE_POOLER_URL": "",
        }):
            import app
        cls.news = app
        cls.schema = "nabd_private_schema_test_" + uuid.uuid4().hex
        cls.owner_role = "nabd_private_owner_" + uuid.uuid4().hex
        cls.created_roles = []
        cls.admin = psycopg2.connect(TEST_DSN, connect_timeout=5)
        cls.admin.autocommit = True
        try:
            with cls.admin.cursor() as cur:
                cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
                for role in (cls.owner_role, "anon", "authenticated", "service_role"):
                    cur.execute("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=%s", (role,))
                    if cur.fetchone() is None:
                        cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(sql.Identifier(role)))
                        cls.created_roles.append(role)
                cur.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(sql.Identifier(cls.schema), sql.Identifier(cls.owner_role)))
            with cls.connect_owner() as conn, conn.cursor() as cur:
                cur.execute("CREATE TABLE devices (id BIGSERIAL PRIMARY KEY, label TEXT NOT NULL)")
                cur.execute(cls.news.SCHEMA_SQL)
                cur.execute(cls.news.SCHEMA_SQL)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "admin", None) is not None:
            with cls.admin.cursor() as cur:
                cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(cls.schema)))
                # All grants and owned objects were confined to the dropped schema.
                for role in reversed(cls.created_roles):
                    cur.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
            cls.admin.close()

    @classmethod
    def connect_owner(cls):
        conn = psycopg2.connect(
            TEST_DSN, connect_timeout=5,
            options=f"-c search_path={cls.schema} -c statement_timeout=5000 -c lock_timeout=4000",
        )
        with conn.cursor() as cur:
            cur.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(cls.owner_role)))
        conn.commit()
        return conn

    def test_schema_revokes_data_api_grants_and_preserves_service_role_and_unrelated_tables(self):
        table_privileges = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]
        sequence_privileges = ["USAGE", "SELECT", "UPDATE"]
        with self.connect_owner() as conn, conn.cursor() as cur:
            cur.execute("SELECT oid,defaclacl::text FROM pg_catalog.pg_default_acl ORDER BY oid")
            initial_defaults = cur.fetchall()
            # Reproduce legacy Supabase grants, including PUBLIC and TRUNCATE.
            cur.execute(sql.SQL("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA {} TO PUBLIC, anon, authenticated, service_role").format(sql.Identifier(self.schema)))
            cur.execute(sql.SQL("GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA {} TO PUBLIC, anon, authenticated, service_role").format(sql.Identifier(self.schema)))
            cur.execute(self.news.SCHEMA_SQL)
            cur.execute(self.news.SCHEMA_SQL)
            cur.execute("""SELECT c.relname,c.relrowsecurity,c.relforcerowsecurity
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=%s AND c.relname=ANY(%s)""", (self.schema, list(PRIVATE_APP_TABLES)))
            flags = cur.fetchall()
            self.assertEqual(len(flags), 10)
            self.assertTrue(all(enabled and not forced for _, enabled, forced in flags))
            for role in ("anon", "authenticated", "service_role"):
                for table in PRIVATE_APP_TABLES:
                    with self.subTest(role=role, table=table):
                        cur.execute("SELECT has_table_privilege(%s,%s,privilege) FROM unnest(%s::text[]) privilege", (role, f"{self.schema}.{table}", table_privileges))
                        self.assertEqual([row[0] for row in cur.fetchall()], [role == "service_role"] * len(table_privileges))
            cur.execute("""SELECT sequence_relation.relname
                FROM pg_depend dep JOIN pg_class sequence_relation ON sequence_relation.oid=dep.objid
                JOIN pg_class app_table ON app_table.oid=dep.refobjid
                JOIN pg_namespace n ON n.oid=app_table.relnamespace
                WHERE dep.classid='pg_class'::regclass AND dep.refclassid='pg_class'::regclass
                  AND dep.deptype IN ('a','i') AND sequence_relation.relkind='S'
                  AND n.nspname=%s AND app_table.relname=ANY(%s)""", (self.schema, list(PRIVATE_APP_TABLES)))
            sequences = [row[0] for row in cur.fetchall()]
            self.assertEqual(len(sequences), 3)
            for role in ("anon", "authenticated", "service_role"):
                for sequence in sequences:
                    with self.subTest(role=role, sequence=sequence):
                        cur.execute("SELECT has_sequence_privilege(%s,%s,privilege) FROM unnest(%s::text[]) privilege", (role, f"{self.schema}.{sequence}", sequence_privileges))
                        self.assertEqual([row[0] for row in cur.fetchall()], [role == "service_role"] * len(sequence_privileges))
            cur.execute("""SELECT EXISTS(SELECT 1 FROM pg_class c
                JOIN pg_namespace n ON n.oid=c.relnamespace
                CROSS JOIN LATERAL aclexplode(c.relacl) acl
                WHERE n.nspname=%s AND c.relname=ANY(%s) AND acl.grantee=0)""", (self.schema, list(PRIVATE_APP_TABLES) + sequences))
            self.assertFalse(cur.fetchone()[0])
            cur.execute("SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid=%s::regclass", (f"{self.schema}.devices",))
            self.assertEqual(cur.fetchone(), (False, False))
            for role in ("anon", "authenticated", "service_role"):
                cur.execute("SELECT has_table_privilege(%s,%s,'TRUNCATE'),has_sequence_privilege(%s,%s,'USAGE')", (role, f"{self.schema}.devices", role, f"{self.schema}.devices_id_seq"))
                self.assertEqual(cur.fetchone(), (True, True))
            cur.execute("SELECT oid,defaclacl::text FROM pg_catalog.pg_default_acl ORDER BY oid")
            self.assertEqual(cur.fetchall(), initial_defaults)

    def test_non_bypass_owner_keeps_article_control_review_and_operations_access(self):
        with self.connect_owner() as conn, conn.cursor() as cur:
            cur.execute(self.news.SCHEMA_SQL)
            cur.execute(self.news.SCHEMA_SQL)
            cur.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user")
            self.assertEqual(cur.fetchone(), (False, False))
        news = self.news
        article = {
            "slug": "private-schema-story", "source_url": "https://example.test/private-schema-story",
            "category": "world", "source_name": "Example source", "source_domain": "example.test",
            "title_ar": "خبر تجريبي", "title_en": "Private schema test story",
            "summary_ar": "ملخص محلي للاختبار", "summary_en": "A local database integration test.",
            "content_ar": "محتوى محلي للتحقق من قاعدة البيانات.", "content_en": "This story exists only in an isolated database test.",
            "read_minutes": 1, "original_language": "en",
        }
        with (
            patch.object(news, "_ensure_schema", return_value=True),
            patch.object(news, "_connect_db", side_effect=self.connect_owner),
            patch.object(news, "_release_db_connection", side_effect=lambda connection: connection.close() if connection else None),
            patch.object(news, "_invalidate_db_articles_cache"),
            patch.object(news, "_invalidate_public_api_cache_if_ready"),
            patch.object(news, "_CONTROL_CACHE", {}),
            patch.object(news, "urlopen", side_effect=AssertionError("Provider network is not part of this test")) as network,
        ):
            self.assertEqual(news._admin_create_article(article), "created")
            article["title_en"] = "Updated private schema test story"
            self.assertTrue(news._admin_save_article(article["slug"], article))
            self.assertEqual(news._admin_fetch_article_by_slug(article["slug"])["title_en"], article["title_en"])
            self.assertTrue(news._set_control_enabled("source:private-schema-test", False))
            news._CONTROL_CACHE.clear()
            self.assertFalse(news._control_enabled("source:private-schema-test"))
            self.assertTrue(news._set_control_enabled("source:private-schema-test", True))
            self.assertEqual(news._admin_record_editorial_review(
                article["slug"], "en", "revoked", "", "Integration reviewer", "Local test decision", [],
            ), "revoked")
            self.assertEqual(news._db_fetch_editorial_review(article["slug"], "en")["status"], "revoked")
            network.assert_not_called()
        store = OperationsStore(self.connect_owner, lambda connection: connection.close(), lambda: True)
        state, owner = store.claim("news_refresh")
        self.assertEqual(state, "acquired")
        self.assertTrue(store.start_run(owner, "news_refresh"))
        self.assertTrue(store.progress(owner, "saving", {"saved": 1}))
        self.assertTrue(store.login_attempt("owner-test", limit=5, window=900)[0])
        self.assertTrue(store.audit_request("admin_monitor", "test_image_search", "", 200))
        self.assertTrue(store.finish(owner, "success", "", 1))
        self.assertTrue(store.snapshot()["available"])
        self.assertTrue(store.release_lease(owner))


if __name__ == "__main__":
    unittest.main()
