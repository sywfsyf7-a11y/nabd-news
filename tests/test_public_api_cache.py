"""API pagination shares one prepared list and obeys committed invalidations."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
import unittest
from unittest.mock import MagicMock, patch

import app as news
import public_api_v1 as api


BODY = (
    "The agency described the next phase of its observation programme in a published briefing. "
    "Engineers will check instrument readings before researchers compare the measurements against "
    "earlier results. The document distinguishes the announced schedule from work that remains "
    "subject to technical review. Teams will publish additional findings after that assessment "
    "has finished. No final outcome, launch date or numerical estimate was supplied. Readers can "
    "use the linked source to compare later updates with the steps confirmed in this announcement."
)


def row(slug, *, category="world", age=0, origin="unknown"):
    domain, name = {
        "world": ("euronews.com", "Euronews"),
        "technology": ("theverge.com", "The Verge"),
        "science": ("nasa.gov", "NASA"),
    }[category]
    return {
        "slug": slug, "source_url": f"https://{domain}/reports/{slug}",
        "category": category, "source_name": name, "source_domain": domain,
        "original_language": "en", "is_hidden": False, "is_demo": False,
        "title_en": "Agency explains the observation timetable " + slug,
        "summary_en": "Engineers will review instrument readings before the next announced sequence of observations.",
        "content_en": BODY, "content_origin_en": origin,
        "title_ar": "", "summary_ar": "", "content_ar": "", "content_origin_ar": "unknown",
        "published_at": datetime(2026, 12, 31, 12, tzinfo=timezone.utc) - timedelta(minutes=age),
        "read_minutes": 2, "image_url": "", "image_source": "none",
    }


class PublicApiPreparedCacheTests(unittest.TestCase):
    def setUp(self):
        api.invalidate_public_api_cache()
        with api._API_RATE_LOCK:
            api._API_RATE_BUCKETS.clear()
        self.scheduler = patch.object(news, "_ensure_background_scheduler", return_value=False)
        self.scheduler.start()
        self.addCleanup(self.scheduler.stop)
        self.addCleanup(api.invalidate_public_api_cache)
        self.client = news.app.test_client()

    def test_pages_sizes_and_corrected_category_filters_share_one_normalized_list(self):
        rows = [row("newest", origin="ai_assisted"), row("science", category="science", age=1), row("tech", category="technology", age=2)]
        legacy = row("legacy", age=3, origin="admin_edited")
        legacy.update(category="culture", source_name="CNN", source_domain="cnn.com", source_url="https://cnn.com/reports/legacy")
        rows.append(legacy)
        with patch.object(news, "_db_fetch_all", return_value=rows) as read, patch.object(news, "_normalise_story", wraps=news._normalise_story) as normalize:
            first = self.client.get("/api/v1/articles?lang=en&page=1&per_page=1").get_json()
            second = self.client.get("/api/v1/articles?lang=en&page=2&per_page=1").get_json()
            filtered = self.client.get("/api/v1/articles?lang=en&category=world&per_page=50").get_json()
            self.client.get("/api/v1/articles?lang=en&page=1&per_page=1")
        read.assert_called_once()
        self.assertEqual(normalize.call_count, len(rows))
        self.assertEqual(first["items"][0]["slug"], "newest")
        self.assertTrue(first["items"][0]["ai_generated"])
        self.assertEqual(first["items"][0]["content_origin"], "ai_assisted")
        self.assertEqual(second["items"][0]["slug"], "science")
        self.assertEqual([item["slug"] for item in filtered["items"]], ["newest", "legacy"])
        self.assertEqual(filtered["items"][1]["source_url"], legacy["source_url"])
        self.assertEqual(filtered["items"][1]["content_origin"], "admin_edited")
        self.assertEqual(legacy["category"], "culture", "normalization must not mutate archive rows")
        self.assertEqual(set(api._API_ARTICLE_LIST_CACHE), {"en"})

    def test_response_cache_cannot_extend_an_expired_prepared_list(self):
        rows = [row("first"), row("second", age=1)]
        with patch.object(api.time, "monotonic", return_value=100) as clock, patch.object(news, "_db_fetch_all", side_effect=lambda: [dict(item) for item in rows]) as read, patch.object(news, "_normalise_story", wraps=news._normalise_story) as normalize:
            self.client.get("/api/v1/articles?lang=en&page=1&per_page=1")
            clock.return_value = 159
            self.client.get("/api/v1/articles?lang=en&page=2&per_page=1")
            rows[1].update(title_en="The corrected timetable is now available", content_origin_en="admin_edited")
            clock.return_value = 161
            current = self.client.get("/api/v1/articles?lang=en&page=2&per_page=1").get_json()
        self.assertEqual(read.call_count, 2)
        self.assertEqual(normalize.call_count, 4)
        self.assertEqual(current["items"][0]["title"], rows[1]["title_en"])
        self.assertEqual(current["items"][0]["content_origin"], "admin_edited")

    def test_installed_archive_generation_updates_same_url_after_hide_and_edit(self):
        rows = [row("hide-me"), row("edit-me", age=1)]
        with patch.object(news, "_DB_ARTICLES_CACHE", None), patch.object(news, "_DB_ARTICLES_CACHE_AT", 0.0), patch.object(news, "_db_fetch_all", side_effect=news._cached_db_article_snapshot):
            news._install_archive_snapshot(rows)
            initial = self.client.get("/api/v1/articles?lang=en").get_json()
            self.assertEqual(len(initial["items"]), 2)
            rows[0]["is_hidden"] = True
            rows[1]["title_en"] = "Corrected observations are ready for review"
            news._install_archive_snapshot(rows)
            current = self.client.get("/api/v1/articles?lang=en").get_json()
        self.assertEqual([item["slug"] for item in current["items"]], ["edit-me"])
        self.assertEqual(current["items"][0]["title"], rows[1]["title_en"])

    def test_identical_archive_refresh_preserves_warm_lists_but_honors_display_clear(self):
        rows = [row("first"), row("second", age=1)]
        with patch.object(news, "_DB_ARTICLES_CACHE", None), patch.object(news, "_DB_ARTICLES_CACHE_AT", 0.0), patch.object(news, "_db_fetch_all", side_effect=news._cached_db_article_snapshot) as read, patch.object(news, "_normalise_story", wraps=news._normalise_story) as normalize, patch.object(news, "_mark_shared_display_cache_stale"):
            news._install_archive_snapshot(rows)
            self.client.get("/api/v1/articles?lang=en&page=1&per_page=1")
            generation = api._API_CONTENT_GENERATION
            news._install_archive_snapshot([dict(item) for item in rows], age_seconds=news._DB_ARTICLE_CACHE_TTL_SECONDS + 1)
            self.assertEqual(api._API_CONTENT_GENERATION, generation)
            self.assertTrue(api._API_CACHE)
            second = self.client.get("/api/v1/articles?lang=en&page=2&per_page=1").get_json()
            self.assertEqual(second["items"][0]["slug"], "second")
            read.assert_called_once()
            self.assertEqual(normalize.call_count, 2)

            # Explicit display invalidation still has its original effect, even
            # when the archive content itself did not change.
            news._install_archive_snapshot(rows, clear_display=True)
            self.assertGreater(api._API_CONTENT_GENERATION, generation)
            self.assertFalse(api._API_CACHE)
            self.assertFalse(api._API_ARTICLE_LIST_CACHE)

    def test_stale_archive_remains_available_when_background_database_refresh_fails(self):
        rows = [row("last-known")]
        stale_at = news.time.monotonic() - news._DB_ARTICLE_CACHE_TTL_SECONDS - 1
        with (
            patch.object(news, "_DB_ARTICLES_CACHE", [dict(item) for item in rows]),
            patch.object(news, "_DB_ARTICLES_CACHE_AT", stale_at),
            patch.object(news, "_ARCHIVE_REFRESH_THREAD", None),
            patch.object(news, "_read_shared_archive_cache", return_value=None),
            patch.object(news, "_archive_file_lock", return_value=None),
            patch.object(news, "_archive_unlock"),
            patch.object(news, "_query_persistent_archive_rows", return_value=None) as database_read,
            patch.object(news, "_start_archive_cache_refresh", side_effect=news._refresh_shared_archive_cache),
            patch.object(news, "_normalise_story", wraps=news._normalise_story) as normalize,
        ):
            generation = api._API_CONTENT_GENERATION
            first = self.client.get("/api/v1/articles?lang=en").get_json()
            self.assertEqual(api._API_CONTENT_GENERATION, generation)
            self.assertEqual([item["slug"] for item in first["items"]], ["last-known"])
            api.invalidate_public_api_cache()
            second = self.client.get("/api/v1/articles?lang=en").get_json()
            self.assertEqual([item["slug"] for item in second["items"]], ["last-known"])
        self.assertEqual(database_read.call_count, 2)
        self.assertEqual(normalize.call_count, 2)

    def test_display_invalidation_and_source_toggle_clear_both_cache_layers(self):
        rows = [row("kept-in-archive")]
        connection = MagicMock()
        with patch.object(news, "_db_fetch_all", return_value=rows), patch.object(news, "_normalise_story", wraps=news._normalise_story) as normalize:
            self.client.get("/api/v1/articles?lang=en")
            with patch.object(news, "_mark_shared_display_cache_stale"):
                news._clear_display_stories_cache(hard=True)
            self.assertFalse(api._API_CACHE)
            self.assertFalse(api._API_ARTICLE_LIST_CACHE)
            self.client.get("/api/v1/articles?lang=en")
            with patch.object(news, "_ensure_schema", return_value=True), patch.object(news, "_connect_db", return_value=connection), patch.object(news, "_release_db_connection"), patch.object(news, "_CONTROL_CACHE", {}):
                self.assertTrue(news._set_control_enabled("news:world:en:euronews.com", False))
                self.assertFalse(api._API_CACHE)
                self.assertFalse(api._API_ARTICLE_LIST_CACHE)
                current = self.client.get("/api/v1/articles?lang=en").get_json()
        # Existing source switches stop ingestion; they do not delete the archive.
        self.assertEqual([item["slug"] for item in current["items"]], ["kept-in-archive"])
        self.assertEqual(normalize.call_count, 3)

    def test_concurrent_different_pages_normalize_only_once(self):
        rows = [row("first"), row("second", age=1)]
        entered = threading.Event()
        release = threading.Event()
        waiting = threading.Event()

        class ObservedLock:
            def __init__(self):
                self.lock = threading.Lock()

            def __enter__(self):
                if self.lock.locked():
                    waiting.set()
                self.lock.acquire()

            def __exit__(self, *_args):
                self.lock.release()

        real_normalize = news._normalise_story

        def slow_normalize(item, language):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test did not release the first normalization")
            return real_normalize(item, language)

        def request_page(page):
            with news.app.test_client() as client:
                return client.get(f"/api/v1/articles?lang=en&page={page}&per_page=1").get_json()

        with patch.object(news, "_db_fetch_all", return_value=rows) as read, patch.object(news, "_normalise_story", side_effect=slow_normalize) as normalize, patch.dict(api._API_ARTICLE_LIST_BUILD_LOCKS, {"en": ObservedLock()}), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(request_page, 1)
            try:
                self.assertTrue(entered.wait(3))
                second = pool.submit(request_page, 2)
                self.assertTrue(waiting.wait(3), "second page did not reach the shared build lock")
            finally:
                release.set()
            first_result, second_result = first.result(timeout=5), second.result(timeout=5)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(normalize.call_count, 2)
        self.assertEqual(first_result["items"][0]["slug"], "first")
        self.assertEqual(second_result["items"][0]["slug"], "second")

    def test_invalidation_during_build_discards_old_rows_before_caching(self):
        rows = [row("old-version")]
        entered = threading.Event()
        release = threading.Event()
        real_normalize = news._normalise_story

        def slow_normalize(item, language):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test did not release normalization")
            return real_normalize(item, language)

        def request_articles():
            with news.app.test_client() as client:
                return client.get("/api/v1/articles?lang=en").get_json()

        with patch.object(news, "_db_fetch_all", side_effect=lambda: [dict(item) for item in rows]) as read, patch.object(news, "_normalise_story", side_effect=slow_normalize) as normalize, ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(request_articles)
            try:
                self.assertTrue(entered.wait(3))
                rows[:] = [row("new-version", origin="admin_edited")]
                api.invalidate_public_api_cache()
            finally:
                release.set()
            result = pending.result(timeout=5)
            next_result = self.client.get("/api/v1/articles?lang=en").get_json()
        self.assertEqual(read.call_count, 2)
        self.assertEqual(normalize.call_count, 2)
        self.assertEqual(result["items"][0]["slug"], "new-version")
        self.assertEqual(next_result["items"][0]["content_origin"], "admin_edited")

    def test_generation_change_during_response_prevents_old_response_reinsertion(self):
        rows = [row("old")]
        real_response = api._json_response
        changed = False

        def change_before_return(payload, *args, **kwargs):
            nonlocal changed
            response = real_response(payload, *args, **kwargs)
            if not changed:
                changed = True
                rows[:] = [row("new")]
                api.invalidate_public_api_cache()
            return response

        with patch.object(news, "_db_fetch_all", side_effect=lambda: [dict(item) for item in rows]), patch.object(api, "_json_response", side_effect=change_before_return):
            self.client.get("/api/v1/articles?lang=en")
            self.assertFalse(api._API_CACHE)
            current = self.client.get("/api/v1/articles?lang=en").get_json()
        self.assertEqual(current["items"][0]["slug"], "new")

    def test_invalid_request_releases_its_url_miss_lock(self):
        response = self.client.get("/api/v1/articles?lang=invalid&per_page=1")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(api._API_CACHE_MISS_LOCKS)


if __name__ == "__main__":
    unittest.main()
