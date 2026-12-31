"""Ownership loss, durable diagnostics, and authenticated operational controls."""
from contextlib import ExitStack
import json
import threading
import unittest
from unittest.mock import MagicMock, patch

import app as news
from newsroom_operations import LeaseLost, LocalLoginLimiter, OperationsStore, safe_counts


class LeaseOwnershipTests(unittest.TestCase):
    def setUp(self):
        news._NEWSROOM_CONTEXT.run = None

    def tearDown(self):
        news._NEWSROOM_CONTEXT.run = None

    def test_busy_or_unavailable_database_never_runs_work_with_a_local_fallback(self):
        for result, expected in (("busy", "deferred"), ("unavailable", "error")):
            calls = []
            job = news._tracked_newsroom_job("news_refresh")(lambda: calls.append("work"))
            store = MagicMock()
            store.claim.return_value = (result, "")
            with self.subTest(result=result), patch.object(news, "_database_url", return_value="configured"), patch.object(news, "_NEWSROOM_OPERATIONS", store):
                job()
            self.assertEqual(calls, [])
            self.assertEqual(news._LAST_REFRESH_STATE, expected)
            self.assertFalse(news._REFRESHING)
            store.start_run.assert_not_called()

    def test_competing_local_job_cannot_clear_the_running_job_state(self):
        for active_kind, competing_kind in (("news_refresh", "image_repair"), ("image_repair", "news_refresh")):
            with self.subTest(active_kind=active_kind):
                entered, complete = threading.Event(), threading.Event()
                calls = []
                store = MagicMock()
                store.claim.side_effect = [("acquired", "owner-active"), ("busy", "")]

                @news._tracked_newsroom_job(active_kind)
                def active():
                    with news._STATE_LOCK:
                        news._REFRESHING = True
                        news._LAST_REFRESH_STATE = "running"
                        news._LAST_REFRESH_ERROR = ""
                    news._newsroom_stage("images")
                    entered.set()
                    complete.wait(3)
                    news._LAST_REFRESH_STATE = "success"

                competing = news._tracked_newsroom_job(competing_kind)(lambda: calls.append("work"))
                with (
                    patch.object(news, "_database_url", return_value="configured"),
                    patch.object(news, "_NEWSROOM_OPERATIONS", store),
                    patch.object(news, "_REFRESHING", False),
                    patch.object(news, "_LAST_REFRESH_STATE", "idle"),
                    patch.object(news, "_LAST_REFRESH_ERROR", ""),
                    patch.object(news, "_LAST_REFRESH_AT", None),
                ):
                    worker = threading.Thread(target=active)
                    worker.start()
                    try:
                        self.assertTrue(entered.wait(2))
                        competing()
                        self.assertTrue(news._REFRESHING)
                        self.assertEqual(news._LAST_REFRESH_STATE, "running")
                        self.assertEqual(news._LAST_REFRESH_ERROR, "")
                        self.assertIsNone(news._LAST_REFRESH_AT)
                        self.assertEqual(calls, [])
                        store.claim.assert_called_once_with(active_kind)
                    finally:
                        complete.set()
                        worker.join(2)
                    self.assertFalse(worker.is_alive())
                    self.assertFalse(news._REFRESHING)
                    store.release_lease.assert_called_once_with("owner-active")

    def test_lost_lease_stops_before_following_work_and_releases_only_that_owner(self):
        calls = []
        store = MagicMock()
        store.claim.return_value = ("acquired", "owner-a")
        store.start_run.return_value = True
        store.renew.return_value = False

        @news._tracked_newsroom_job("news_refresh")
        def job():
            news._newsroom_stage("editorial", selected=1)
            calls.append("expensive-generation")

        with patch.object(news, "_database_url", return_value="configured"), patch.object(news, "_NEWSROOM_OPERATIONS", store):
            job()
        self.assertEqual(calls, [])
        self.assertEqual(store.finish.call_args.args[1:3], ("error", "lease_lost"))
        store.release_lease.assert_called_once_with("owner-a")
        self.assertIsNone(news._NEWSROOM_CONTEXT.run)

    def test_write_fencing_rejects_expired_owner_before_queue_is_changed(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        news._NEWSROOM_CONTEXT.run = {"owner": "expired-owner"}
        with patch.object(news, "_ensure_schema", return_value=True), patch.object(news, "_connect_db", return_value=connection), patch.object(news, "_release_db_connection"):
            result = news._save_persisted_news_queue({"items": []})
        self.assertFalse(result)
        queries = [str(call.args[0]) for call in cursor.execute.call_args_list]
        self.assertEqual(len(queries), 1)
        self.assertIn("FOR UPDATE", queries[0])
        self.assertNotIn("INSERT INTO world_pulse_runtime_state", " ".join(queries))
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    def test_article_write_is_also_fenced_before_any_insert(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        news._NEWSROOM_CONTEXT.run = {"owner": "expired-owner"}
        with patch.object(news, "_ensure_schema", return_value=True), patch.object(news, "_connect_db", return_value=connection), patch.object(news, "_release_db_connection"):
            self.assertFalse(news._db_upsert_many([{"source_url": "https://example.test/story"}]))
        self.assertEqual(cursor.execute.call_count, 1)
        connection.commit.assert_not_called()

    def test_claim_distinguishes_busy_from_unavailable_and_renew_does_not_revive_expiry(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        cursor.rowcount = 0
        store = OperationsStore(lambda: connection, lambda conn: None, lambda: True)
        self.assertEqual(store.claim("news_refresh"), ("busy", ""))
        self.assertIn("expires_at <= NOW()", cursor.execute.call_args.args[0])
        self.assertFalse(store.renew("old-owner"))
        self.assertIn("AND expires_at > NOW()", cursor.execute.call_args.args[0])
        unavailable = OperationsStore(lambda: None, lambda conn: None, lambda: True)
        self.assertEqual(unavailable.claim("news_refresh"), ("unavailable", ""))

    def test_diagnostic_counts_and_failure_reasons_cannot_store_secrets(self):
        self.assertEqual(safe_counts({"saved": 2, "secret": "api-value", "fetched": -1}), {"saved": 2, "fetched": 0})
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        store = OperationsStore(lambda: connection, lambda conn: None, lambda: True)
        store.finish("owner-a", "error", "postgres://secret:password@host", 8)
        parameters = cursor.execute.call_args_list[0].args[1]
        self.assertEqual(parameters[2], "refresh_failed")
        self.assertNotIn("password", repr(parameters))


class LoginProtectionTests(unittest.TestCase):
    def test_local_fallback_expires_and_storage_remains_bounded(self):
        limiter = LocalLoginLimiter(limit=2, window=60, capacity=3)
        self.assertTrue(limiter.attempt("owner", now=10)[0])
        self.assertTrue(limiter.attempt("owner", now=11)[0])
        self.assertFalse(limiter.attempt("owner", now=12)[0])
        self.assertTrue(limiter.attempt("owner", now=70)[0])
        for key in ("a", "b", "c", "d"):
            limiter.attempt(key, now=75)
        self.assertEqual(len(limiter._entries), 3)

    def test_sixth_login_request_is_throttled_even_if_it_has_the_right_password(self):
        client = news.app.test_client()
        limiter = LocalLoginLimiter()
        with patch.object(news, "_ADMIN_LOGIN_LIMITER", limiter), patch.object(news, "_admin_password", return_value="real-password"), patch.object(news, "_database_url", return_value=""):
            for _ in range(5):
                self.assertEqual(client.post("/admin/login", data={"password": "wrong"}).status_code, 200)
            response = client.post("/admin/login", data={"password": "real-password"})
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response.headers)
        self.assertNotIn("real-password", response.get_data(as_text=True))
        with client.session_transaction() as session:
            self.assertFalse(session.get("wp_admin_authenticated"))

    def test_persisted_limit_is_respected_by_a_fresh_worker(self):
        client = news.app.test_client()
        store = MagicMock()
        store.login_attempt.return_value = (False, 300)
        with patch.object(news, "_ADMIN_LOGIN_LIMITER", LocalLoginLimiter()), patch.object(news, "_admin_password", return_value="right"), patch.object(news, "_database_url", return_value="configured"), patch.object(news, "_NEWSROOM_OPERATIONS", store):
            response = client.post("/admin/login", data={"password": "right"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "300")
        client_key = store.login_attempt.call_args.args[0]
        self.assertEqual(len(client_key), 64)
        self.assertNotIn("127.0.0.1", client_key)
        store.clear_login_attempts.assert_not_called()

    def test_success_resets_limits_and_records_an_absolute_session_expiry(self):
        client = news.app.test_client()
        store = MagicMock()
        store.login_attempt.return_value = (True, 900)
        with patch.object(news, "_ADMIN_LOGIN_LIMITER", LocalLoginLimiter()), patch.object(news, "_admin_password", return_value="صحيح"), patch.object(news, "_database_url", return_value="configured"), patch.object(news, "_NEWSROOM_OPERATIONS", store), patch.object(news.time, "time", return_value=100000):
            response = client.post("/admin/login", data={"password": "صحيح"})
            with client.session_transaction() as session:
                self.assertTrue(session["wp_admin_authenticated"])
                self.assertEqual(session["wp_admin_expires_at"], 128800)
                self.assertTrue(session.permanent)
        self.assertEqual(response.status_code, 302)
        store.clear_login_attempts.assert_called_once()

    def test_expired_admin_session_cannot_read_monitor_or_change_articles(self):
        client = news.app.test_client()
        with client.session_transaction() as session:
            session.update(wp_admin_authenticated=True, wp_admin_csrf="csrf", wp_admin_expires_at=1)
        with patch.object(news, "_admin_enabled", return_value=True), patch.object(news, "_newsroom_monitor_snapshot") as snapshot:
            response = client.get("/admin/monitor")
        self.assertEqual(response.status_code, 302)
        snapshot.assert_not_called()


class AdminOperationTests(unittest.TestCase):
    def client(self):
        client = news.app.test_client()
        with client.session_transaction() as session:
            session["wp_admin_authenticated"] = True
            session["wp_admin_csrf"] = "csrf"
        return client

    def test_new_article_image_search_is_not_started_over_an_active_news_job(self):
        client = self.client()
        with (
            patch.object(news, "_admin_enabled", return_value=True),
            patch.object(news, "_database_url", return_value=""),
            patch.object(news, "_admin_create_article", return_value="created") as create,
            patch.object(news, "_source_domain_for_category", return_value=True),
            patch.object(news, "_publisher_requires_license", return_value=False),
            patch.object(news, "_is_headline_only_domain", return_value=True),
            patch.object(news, "_REFRESHING", True),
            patch.object(news, "_LAST_REFRESH_STATE", "running"),
            patch.object(news.threading, "Thread") as thread,
        ):
            response = client.post("/admin/articles", data={
                "action": "create_article", "csrf_token": "csrf",
                "source_url": "https://example.test/story", "source_name": "Example",
                "category": "world", "original_language": "en", "title_en": "A source headline",
                "create_image_mode": "auto",
            })
            self.assertTrue(news._REFRESHING)
            self.assertEqual(news._LAST_REFRESH_STATE, "running")
        self.assertEqual(response.status_code, 302)
        create.assert_called_once()
        thread.assert_not_called()
        with client.session_transaction() as session:
            notice = session["wp_admin_notice"]
        self.assertIn("تم حفظ الخبر", notice)
        self.assertIn("أعد البحث", notice)

    def test_retry_requires_csrf_before_release(self):
        client = self.client()
        with patch.object(news, "_admin_enabled", return_value=True), patch.object(news, "_admin_release_editorial_retry") as release:
            response = client.post("/admin/monitor", data={"action": "retry_editorial", "slug": "story"})
        self.assertEqual(response.status_code, 400)
        release.assert_not_called()

    def test_audit_is_redacted_and_denied_csrf_does_not_claim_an_accepted_action(self):
        client = self.client()
        store = MagicMock()
        with patch.object(news, "_admin_enabled", return_value=True), patch.object(news, "_database_url", return_value="configured"), patch.object(news, "_NEWSROOM_OPERATIONS", store), patch.object(news, "_admin_set_article_hidden", return_value=True):
            denied = client.post("/admin/articles", data={"action": "hide_article", "slug": "story-1", "password": "never-store"})
            store.audit_request.assert_not_called()
            accepted = client.post("/admin/articles", data={"action": "hide_article", "slug": "story-1", "password": "never-store", "csrf_token": "csrf"})
        self.assertEqual(denied.status_code, 400)
        self.assertEqual(accepted.status_code, 302)
        store.audit_request.assert_called_once_with(endpoint="admin_articles", action="hide_article", target="story-1", status=302)
        self.assertNotIn("never-store", repr(store.audit_request.call_args))

    def test_monitor_shows_durable_history_and_does_not_treat_unreadable_queue_as_empty(self):
        client = self.client()
        snapshot = {"available": False, "active": None, "runs": [], "audit": [], "queue_available": False,
                    "queue": [], "queue_count": 0, "discovered_at": "", "lanes": [], "deferred": [], "image_providers": []}
        with patch.object(news, "_admin_enabled", return_value=True), patch.object(news, "_newsroom_monitor_snapshot", return_value=snapshot), patch.object(news, "_probe_database", return_value={"state": "error"}):
            response = client.get("/admin/monitor")
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("تعذرت قراءة الطابور", body)
        self.assertIn("سجل الدورات المحفوظ", body)
        self.assertNotIn("الطابور فارغ حاليًا", body)

    def test_release_rejects_unsubstantiated_article_before_database_write(self):
        with patch.object(news, "_admin_fetch_article_by_slug", return_value={"slug": "thin", "source_excerpt": "", "original_language": "en"}), patch.object(news, "_has_useful_article_details", return_value=False), patch.object(news, "_has_publishable_source_excerpt", return_value=False), patch.object(news, "_connect_db") as connect:
            self.assertEqual(news._admin_release_editorial_retry("thin"), "not_eligible")
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
