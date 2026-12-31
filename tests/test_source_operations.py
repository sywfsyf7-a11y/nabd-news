"""Offline behavioral checks for adaptive discovery and persistent source health."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import app as news
from news_sources import SourceObservations, STATE_KEY


EXCERPT = (
    "The research team outlined a new mission phase and described the instruments being prepared "
    "for a series of observations. Engineers will review the submitted measurements before "
    "selecting the next sequence. The agency explained which tasks have been approved and "
    "which remain under assessment, without giving a launch date or a numerical forecast."
)


def item(index=0, language="en", domain="euronews.com"):
    return {
        "source_url": f"https://{domain}/update/{index}", "source_domain": domain,
        "source_name": domain, "category": "world", "original_language": language,
        "original_title": f"Researchers outline a new mission phase {index}",
        "original_summary": EXCERPT, "published_at": datetime.now(timezone.utc),
    }


def response():
    value = MagicMock()
    value.__enter__.return_value = value
    value.status = 200
    value.read.return_value = b"<rss/>"
    return value


class PersistentSourceObservationsTests(unittest.TestCase):
    def test_request_failure_and_empty_success_have_distinct_results(self):
        store = SourceObservations()
        store.observe("world", "en", "euronews.com", "rss", outcome="empty", http_status=200, now=1000)
        generation, snapshot = store.snapshot()
        self.assertEqual(snapshot["sources"][0]["transports"]["rss"]["failures_total"], 0)
        store.observe("world", "en", "euronews.com", "rss", outcome="http_error", http_status=429, cooldown_seconds=3600, now=1010)
        generation, snapshot = store.snapshot()
        state = snapshot["sources"][0]["transports"]["rss"]
        self.assertEqual(state["last_result"], "http_error")
        self.assertEqual(state["requests_total"], 2)
        self.assertEqual(state["failures_total"], 1)
        restored = SourceObservations()
        restored.restore(snapshot, {"news:world:en:euronews.com"}, now=1020)
        self.assertEqual(restored.cooldown_remaining("world", "en", "euronews.com", "rss", now=1020), 3590)
        self.assertEqual(restored.cooldown_remaining("world", "en", "euronews.com", "rss", now=5000), 0)

    def test_acknowledging_snapshot_does_not_erase_late_worker_updates(self):
        store = SourceObservations()
        store.observe("world", "en", "euronews.com", "google", outcome="empty")
        generation, snapshot = store.snapshot()
        store.observe("world", "en", "cnn.com", "google", outcome="timeout")
        store.acknowledge_save(generation, "2026-12-31T10:00:00+00:00")
        self.assertTrue(store.dirty())
        snapshot["sources"][0]["transports"]["google"]["last_result"] = "changed"
        self.assertEqual(store.snapshot()[1]["sources"][0]["transports"]["google"]["last_result"], "empty")

    def test_restore_keeps_only_current_catalogue(self):
        store = SourceObservations()
        store.observe("world", "en", "euronews.com", "rss", outcome="ok")
        store.observe("world", "en", "untrusted.invalid", "rss", outcome="ok")
        restored = SourceObservations()
        restored.restore(store.snapshot()[1], {"news:world:en:euronews.com"})
        self.assertEqual([row["domain"] for row in restored.snapshot()[1]["sources"]], ["euronews.com"])


class SourceNetworkObservationTests(unittest.TestCase):
    def setUp(self):
        self.store = SourceObservations()
        mock = patch.object(news, "_SOURCE_OBSERVATIONS", self.store)
        mock.start()
        self.addCleanup(mock.stop)

    def test_empty_and_thin_direct_feeds_explain_different_outcomes(self):
        thin = {"title": "A scientific mission receives a new update", "link": "https://nasa.gov/mission/update", "summary": "A short teaser."}
        with (
            patch.object(news, "urlopen", return_value=response()),
            patch.object(news.feedparser, "parse", side_effect=[SimpleNamespace(entries=[], bozo=False), SimpleNamespace(entries=[thin], bozo=False)]),
            patch.object(news, "_control_enabled", return_value=True),
            patch.dict(news._DIRECT_RSS_COOLDOWNS, {}, clear=True),
        ):
            news._parse_direct_rss_feed("https://nasa.gov/test-feed", "science", "en", "nasa.gov", "NASA")
            self.assertEqual(self.store.snapshot()[1]["sources"][0]["transports"]["rss"]["last_result"], "empty")
            news._parse_direct_rss_feed("https://nasa.gov/test-feed", "science", "en", "nasa.gov", "NASA")
        state = self.store.snapshot()[1]["sources"][0]["transports"]["rss"]
        self.assertEqual(state["last_result"], "ineligible")
        self.assertEqual(state["last_rejected"]["thin_excerpt"], 1)
        self.assertEqual(state["last_accepted"], 1)
        self.assertEqual(state["last_eligible"], 0)

    def test_google_timeout_is_recorded_even_when_parser_returns_empty_list(self):
        with patch.object(news, "urlopen", side_effect=TimeoutError()):
            result = news._parse_any_rss("https://news.google.com/rss/search?q=site%3Aeuronews.com", "world", "en", "Google")
        self.assertEqual(result[2], [])
        state = self.store.snapshot()[1]["sources"][0]["transports"]["google"]
        self.assertEqual(state["last_result"], "timeout")
        self.assertEqual(state["failures_total"], 1)
        self.assertGreater(self.store.cooldown_remaining("world", "en", "euronews.com", "google"), 0)

    def test_direct_backoff_and_fallback_cadence_survive_restart(self):
        feed = "https://www.jpl.nasa.gov/feeds/news/"
        with (
            patch.dict(news._DIRECT_RSS_COOLDOWNS, {}, clear=True),
            patch.object(news, "urlopen", side_effect=HTTPError(feed, 403, "Forbidden", None, None)) as network,
            patch.object(news, "_parse_feed_task", return_value=("science", "en", [])) as fallback,
        ):
            news._parse_direct_rss_feed(feed, "science", "en", "jpl.nasa.gov", "NASA JPL")
            restarted = SourceObservations()
            restarted.restore(self.store.snapshot()[1], {"news:science:en:jpl.nasa.gov"})
            news._DIRECT_RSS_COOLDOWNS.clear()
            with patch.object(news, "_SOURCE_OBSERVATIONS", restarted):
                news._parse_direct_rss_feed(feed, "science", "en", "jpl.nasa.gov", "NASA JPL")
        network.assert_called_once()
        fallback.assert_called_once_with("science", "en", ("jpl.nasa.gov",))


class AdaptiveDiscoveryTests(unittest.TestCase):
    def setUp(self):
        mock = patch.object(news, "_SOURCE_OBSERVATIONS", SourceObservations())
        mock.start()
        self.addCleanup(mock.stop)

    def test_productive_direct_feed_avoids_google_until_diversity_probe(self):
        calls = []
        def parse(category, language, group):
            calls.append(group)
            return category, language, [item(1), item(2)]
        bucket = next(value for value in range(100, 104) if (value + sum(map(ord, "world:en"))) % 4 != 0)
        with (
            patch.object(news, "CATEGORY_NAMES", {"world": {"ar": "العالم", "en": "World"}}),
            patch.object(news, "CATEGORY_SOURCE_DOMAINS", {"world": {"ar": [], "en": ["euronews.com", "cnn.com"]}}),
            patch.object(news, "DIRECT_RSS_FEEDS", ({"category": "world", "lang": "en", "domain": "euronews.com", "name": "Euronews", "url": "https://euronews.com/rss"},)),
            patch.object(news, "PRIORITY_SOURCE_DOMAINS", {}),
            patch.object(news, "_prime_source_control_cache"),
            patch.object(news, "_load_source_operations"),
            patch.object(news, "_persist_source_operations", return_value=True),
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_parse_feed_task", side_effect=parse),
            patch.object(news, "_classify_story", return_value="world"),
            patch.object(news.time, "time", return_value=bucket * 900),
        ):
            news._collect_rss_articles()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], news.DIRECT_RSS_SENTINEL)

    def test_headline_only_domains_are_not_scheduled_for_article_discovery(self):
        calls = []
        def parse(category, language, group):
            calls.extend(group)
            return category, language, []
        with (
            patch.object(news, "CATEGORY_NAMES", {"politics": {"ar": "السياسة", "en": "Politics"}}),
            patch.object(news, "DIRECT_RSS_FEEDS", ()),
            patch.object(news, "_prime_source_control_cache"),
            patch.object(news, "_load_source_operations"),
            patch.object(news, "_persist_source_operations", return_value=True),
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_parse_feed_task", side_effect=parse),
        ):
            news._collect_rss_articles()
        self.assertIn("politico.com", calls)
        for domain in ["aljazeera.net", "bbc.com", "reuters.com", "apnews.com", "theguardian.com"]:
            self.assertNotIn(domain, calls)

    def test_near_full_balanced_queue_defers_discovery_but_gap_or_hour_does_not(self):
        now = datetime.now(timezone.utc)
        entries = [item(index, "ar", "aawsat.com") for index in range(30)] + [item(index + 30) for index in range(30)]
        state = {"discovered_at": (now - timedelta(minutes=20)).isoformat(), "items": entries}
        with (
            patch.object(news, "CATEGORY_SOURCE_DOMAINS", {"world": {"ar": ["aawsat.com"], "en": ["euronews.com"]}}),
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_rss_candidate_is_queueable", return_value=True),
        ):
            self.assertFalse(news._news_queue_needs_discovery(state, now))
            self.assertTrue(news._news_queue_needs_discovery(dict(state, items=entries[:30] * 2), now))
            self.assertTrue(news._news_queue_needs_discovery(state, now + timedelta(minutes=45)))

    def test_admission_time_roundtrips_without_inventing_old_queue_dates(self):
        fresh = dict(item(), queued_at="2026-12-31T19:00:00+00:00")
        self.assertEqual(news._deserialise_news_queue_item(news._serialise_news_queue_item(fresh))["queued_at"], fresh["queued_at"])
        self.assertNotIn("queued_at", news._deserialise_news_queue_item(news._serialise_news_queue_item(item())))

    def test_snapshot_save_uses_one_dedicated_runtime_key(self):
        news._SOURCE_OBSERVATIONS.observe("world", "en", "euronews.com", "rss", outcome="empty")
        connection = MagicMock()
        with patch.object(news, "_ensure_schema", return_value=True), patch.object(news, "_connect_db", return_value=connection), patch.object(news, "_release_db_connection"):
            self.assertTrue(news._persist_source_operations())
        execute = connection.cursor.return_value.__enter__.return_value.execute
        execute.assert_called_once()
        self.assertEqual(execute.call_args.args[1][0], STATE_KEY)
        self.assertFalse(news._SOURCE_OBSERVATIONS.dirty())

    def test_admin_page_separates_toggle_from_publication_policy_and_shows_failure(self):
        news._SOURCE_OBSERVATIONS.observe("world", "en", "euronews.com", "rss", outcome="timeout", cooldown_seconds=900)
        with (
            patch.object(news, "_require_admin", return_value=None),
            patch.object(news, "_load_source_operations"),
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_admin_image_rows", return_value=[]),
            patch.object(news, "_db_last_fetched_at", return_value=None),
        ):
            controls = news._known_source_controls()
            bbc = next(row for row in controls if row["key"] == "news:world:en:bbc.com")
            self.assertTrue(bbc["enabled"])
            self.assertFalse(bbc["fetch_enabled"])
            self.assertTrue(bbc["headline_only"])
            result = news.app.test_client().get("/admin/sources")
        self.assertEqual(result.status_code, 200)
        body = result.get_data(as_text=True)
        self.assertIn("انتهت مهلة الطلب", body)
        self.assertIn("خارج الجلب الآلي", body)
        self.assertIn("Asia/Amman", body)
        self.assertNotIn("ثم يجرب Pexels وUnsplash", body)


if __name__ == "__main__":
    unittest.main()
