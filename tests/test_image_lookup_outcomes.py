"""An empty catalogue and an unavailable catalogue are different outcomes."""
import io
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request

import app as news
from image_sources import IMAGE_LOOKUP_DIAGNOSTICS, ImageProviderHealth


class ImageLookupOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.health = ImageProviderHealth()
        patches = (
            patch.object(news, "_IMAGE_PROVIDER_HEALTH", self.health),
            patch.object(news, "_MEMORY_ARTICLES", {}),
            patch.object(news, "_LAST_IMAGE_STATUS", {}),
            patch.object(news, "_db_fetch_all", return_value=[]),
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_search_approved_presskit_image", return_value={}),
            patch.object(news, "_image_search_query_variants", return_value=["oil tanker", "oil tankers"]),
        )
        for value in patches:
            value.start()
            self.addCleanup(value.stop)

    @staticmethod
    def story():
        return {"source_url": "https://example.test/story", "category": "world",
                "original_language": "en", "original_title": "Oil tankers at sea",
                "original_summary": "An oil tanker enters a port."}

    @contextmanager
    def providers(self, commons="empty", openverse="empty", review_reason=None):
        outcomes = {"wikimedia_relevant": commons, "openverse_licensed": openverse}

        def request(request_obj, timeout):
            provider = "wikimedia_relevant" if "commons.wikimedia.org" in request_obj.full_url else "openverse_licensed"
            outcome = outcomes[provider]
            if outcome == "rate_limited":
                raise HTTPError(request_obj.full_url, 429, "private response", {}, io.BytesIO(b"secret"))
            payload = {"error": {"code": "cirrussearch-too-busy-error"}} if outcome == "error" else {"ok": True}
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
            return response

        def finder(provider, *args):
            host = "commons.wikimedia.org" if provider == "wikimedia_relevant" else "api.openverse.org"
            data = news._image_catalogue_json(Request("https://" + host + "/search"), provider)
            if not data or outcomes[provider] != "candidate":
                return {}
            return {
                "image_url": "https://upload.wikimedia.org/tanker.jpg", "image_source": provider,
                "image_credit": "Creator", "image_credit_url": "https://commons.wikimedia.org/wiki/File:Tanker.jpg",
                "image_provider_url": "https://commons.wikimedia.org/wiki/File:Tanker.jpg",
                "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
                "image_title": "Oil tanker at sea", "_image_relevance_evidence": "oil tanker at sea",
                "_image_relevance_score": 1.0,
            }

        def cache(candidate, story):
            if review_reason:
                return {"image_url": "", "image_source": "none", "_image_review_reason": review_reason}
            return {**candidate, "image_url": "/media/catalogued/" + "a" * 40,
                    "image_safety_reviewed": True, "image_relevance_verified": True}

        with ExitStack() as stack:
            fetch = stack.enter_context(patch.object(news, "urlopen", side_effect=request))
            stack.enter_context(patch.object(news, "_search_commons_image", side_effect=lambda *args: finder("wikimedia_relevant", *args)))
            stack.enter_context(patch.object(news, "_search_openverse_image", side_effect=lambda *args: finder("openverse_licensed", *args)))
            stack.enter_context(patch.object(news, "_cache_reusable_image", side_effect=cache))
            yield fetch

    def run_batch(self):
        row = self.story()
        news._enrich_article_images([row], allow_ai_generation=False)
        return row, dict(news._LAST_IMAGE_STATUS)

    def test_all_failed_providers_count_one_affected_image_and_respect_cooldown(self):
        with self.providers("error", "rate_limited") as fetch:
            row, status = self.run_batch()
        self.assertEqual(fetch.call_count, 2)  # Retry variant skips both cooled providers.
        self.assertEqual(row["_image_review_reason"], "provider_unavailable")
        self.assertEqual(status["reasons"], {"provider_unavailable": 1})
        self.assertEqual(status["errors"], 1)
        self.assertEqual(status["found"], 0)

    def test_all_current_cooldowns_make_no_requests_and_keep_rate_limit_reason(self):
        for provider in ("wikimedia_relevant", "openverse_licensed"):
            self.health.record(provider, "error", reason="rate_limited", cooldown=120, request=True)
        with self.providers() as fetch:
            row, status = self.run_batch()
        fetch.assert_not_called()
        self.assertEqual(row["_image_review_reason"], "rate_limited")
        self.assertEqual(status["errors"], 1)
        self.assertEqual(status["reasons"], {"rate_limited": 1})

    def test_successful_empty_response_plus_failure_is_a_partial_search(self):
        with self.providers("empty", "rate_limited") as fetch:
            row, status = self.run_batch()
        self.assertEqual(row["_image_review_reason"], "partial_provider_failure")
        self.assertEqual(status["errors"], 1)
        self.assertEqual(fetch.call_count, 3)

    def test_old_errors_cannot_turn_a_new_successful_empty_search_into_failure(self):
        self.health.record("wikimedia_relevant", "error", reason="rate_limited", cooldown=0, request=True)
        self.health.record("nasa_images", "error", reason="request_failed", cooldown=120, request=True)
        with self.providers():
            row, status = self.run_batch()
        self.assertEqual(row["_image_review_reason"], "no_relevant_candidate")
        self.assertEqual(status["errors"], 0)
        self.assertEqual(status["reasons"], {"no_relevant_candidate": 1})

    def test_a_verified_alternative_is_a_success_despite_another_provider_failure(self):
        with self.providers("error", "candidate"):
            row, status = self.run_batch()
        self.assertTrue(row["image_url"].startswith("/media/catalogued/"))
        self.assertEqual(status["found"], 1)
        self.assertEqual(status["errors"], 0)
        self.assertEqual(status["reasons"], {})

    def test_original_licence_and_review_deadline_remain_more_specific(self):
        for reason in ("origin_license_unverified", "review_deadline_reached"):
            with self.subTest(reason=reason), self.providers("error", "candidate", review_reason=reason):
                row, status = self.run_batch()
            self.assertEqual(row["_image_review_reason"], reason)
            self.assertEqual(status["reasons"], {reason: 1})

    def test_an_exhausted_search_deadline_is_not_an_empty_catalogue(self):
        diagnostics = {}
        with patch.object(news, "_search_any_reusable_image") as fetch:
            result = news._search_article_image_with_variants(
                "oil tanker", "", deadline=time.monotonic() - 1, diagnostics=diagnostics,
            )
        self.assertEqual(result, {})
        fetch.assert_not_called()
        self.assertEqual(diagnostics["failure_reason"], "search_deadline_reached")

    def test_concurrent_and_exceptional_searches_restore_their_own_contexts(self):
        barrier = threading.Barrier(2)

        def search(title, *args, **kwargs):
            self.health.record("same_provider", "error" if title == "failed" else "fetched",
                               reason="request_failed" if title == "failed" else "", request=True)
            barrier.wait(timeout=2)
            return {}

        def run(title):
            diagnostics = {}
            news._search_article_image_with_variants(title, "", diagnostics=diagnostics)
            return diagnostics["failure_reason"], IMAGE_LOOKUP_DIAGNOSTICS.get()

        with patch.object(news, "_search_article_image_candidates", side_effect=search), ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(zip(("failed", "empty"), pool.map(run, ("failed", "empty"))))
        self.assertEqual(results["failed"], ("provider_unavailable", None))
        self.assertEqual(results["empty"], ("no_relevant_candidate", None))
        with patch.object(news, "_search_article_image_candidates", side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                news._search_article_image_with_variants("failed", "")
        self.assertIsNone(IMAGE_LOOKUP_DIAGNOSTICS.get())

    def test_monitor_explains_the_new_outcomes_in_arabic(self):
        client = news.app.test_client()
        with client.session_transaction() as session:
            session["wp_admin_authenticated"] = True
        snapshot = {"available": False, "active": None, "runs": [], "audit": [], "queue_available": False,
                    "queue": [], "queue_count": 0, "discovered_at": "", "lanes": [], "deferred": [], "image_providers": []}
        status = {"attempted": 3, "errors": 3, "reasons": {
            "provider_unavailable": 1, "rate_limited": 1, "partial_provider_failure": 1,
        }}
        with (
            patch.object(news, "_admin_enabled", return_value=True),
            patch.object(news, "_database_url", return_value=""),
            patch.object(news, "_newsroom_monitor_snapshot", return_value=snapshot),
            patch.object(news, "_probe_database", return_value={"state": "error"}),
            patch.object(news, "_LAST_IMAGE_STATUS", status),
        ):
            response = client.get("/admin/monitor")
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("صور تعذر استكمال بحثها", body)
        self.assertIn("مزودو الصور في تهدئة بسبب حد الطلبات", body)
        self.assertIn("بحث غير مكتمل: تعذر بعض مزودي الصور", body)
        self.assertNotIn("partial_provider_failure", body)


if __name__ == "__main__":
    unittest.main()
