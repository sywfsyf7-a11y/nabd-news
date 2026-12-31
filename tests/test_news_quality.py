"""Regression tests for story classification, image matching and duplicate suppression."""
import unittest
from unittest.mock import patch

import app as world_pulse
from datetime import datetime, timezone

from app import (
    _canonical_story_url,
    _classify_story,
    _display_category,
    _image_match_score,
    _stories_are_near_duplicates,
)


class NewsQualityTests(unittest.TestCase):
    def test_tracking_parameters_do_not_create_new_story_identity(self):
        first = "https://www.example.com/news/story-123/?utm_source=feed&fbclid=abc#top"
        second = "http://example.com/news/story-123"
        self.assertEqual(_canonical_story_url(first), _canonical_story_url(second))

    def test_content_query_parameters_are_preserved(self):
        first = "https://example.com/story?id=123&utm_campaign=daily"
        second = "https://example.com/story?id=456&utm_campaign=daily"
        self.assertNotEqual(_canonical_story_url(first), _canonical_story_url(second))

    def test_near_duplicate_titles_are_suppressed(self):
        published = datetime(2026, 10, 15, 8, 0, tzinfo=timezone.utc)
        first = {
            "source_url": "https://one.example/news/1",
            "original_language": "en",
            "original_title": "Government announces new energy plan for households",
            "published_at": published,
        }
        second = {
            "source_url": "https://two.example/news/2?utm_source=rss",
            "original_language": "en",
            "original_title": "Government announces new energy plan for the households",
            "published_at": published,
        }
        self.assertTrue(_stories_are_near_duplicates(first, second))

    def test_precomputed_feed_signatures_keep_near_duplicate_detection(self):
        first = {
            "source_url": "https://one.example/story",
            "original_language": "en",
            "original_title": "Government announces new energy plan for households",
            "title_en": "Government announces new energy plan for households",
            "published_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
        }
        second = {
            "source_url": "https://two.example/story",
            "original_language": "en",
            "original_title": "Government announces new energy plan for the households",
            "title_en": "Government announces new energy plan for the households",
            "published_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
        }
        left = world_pulse._display_dedupe_signature(first, "en")
        right = world_pulse._display_dedupe_signature(second, "en")
        self.assertTrue(world_pulse._display_signatures_are_near_duplicates(left, right, "en"))

    def test_similar_length_headlines_with_distinct_words_are_not_duplicates(self):
        first = {
            "source_url": "https://one.example/technology-policy",
            "original_language": "en",
            "original_title": "Government technology policy promises major renewable energy investment",
        }
        second = {
            "source_url": "https://two.example/ocean-science",
            "original_language": "en",
            "original_title": "Scientists discover unusual deep ocean species across remote marine trenches",
        }
        self.assertFalse(_stories_are_near_duplicates(first, second))

    def test_different_topics_are_not_suppressed(self):
        first = {
            "source_url": "https://one.example/news/1",
            "original_language": "en",
            "original_title": "Government announces new energy plan for households",
        }
        second = {
            "source_url": "https://two.example/news/2",
            "original_language": "en",
            "original_title": "Scientists discover a new species in deep ocean waters",
        }
        self.assertFalse(_stories_are_near_duplicates(first, second))

    def test_economy_headline_can_override_incorrect_culture_feed(self):
        result = _classify_story(
            "Fuel crisis deepens in Yemen as prices surge",
            "Fuel shortages and energy prices are rising.",
            "culture",
            "cnn.com",
        )
        self.assertEqual(result, "economy")

    def test_arabic_fuel_headline_can_override_incorrect_culture_feed(self):
        result = _classify_story(
            "أزمة الوقود تتفاقم مع ارتفاع الأسعار",
            "تواجه الأسواق ارتفاعاً في أسعار الوقود والطاقة.",
            "culture",
            "cnn.com",
        )
        self.assertEqual(result, "economy")

    def test_stored_misclassified_story_is_corrected_for_display(self):
        row = {
            "category": "culture",
            "source_domain": "cnn.com",
            "source_name": "CNN",
            "original_language": "en",
            "title_en": "Fuel crisis deepens in Yemen as prices surge",
            "summary_en": "Fuel shortages and energy prices are rising.",
        }
        # CNN is permitted in World News only under the curated publisher policy.
        self.assertEqual(_display_category(row, "en"), "world")

    def test_category_correction_respects_publisher_allowlist(self):
        row = {
            "category": "culture",
            "source_domain": "alqafilah.com",
            "source_name": "Al Qafilah",
            "original_language": "ar",
            "title_ar": "أزمة الوقود تتفاقم مع ارتفاع الأسعار",
            "summary_ar": "تواجه الأسواق ارتفاعاً في أسعار الوقود والطاقة.",
        }
        self.assertEqual(_display_category(row, "ar"), "culture")

    def test_image_match_rejects_single_common_word_for_long_query(self):
        self.assertEqual(
            _image_match_score("Trump tariff China", "China city skyline"),
            0.0,
        )

    def test_image_match_accepts_multiple_topic_terms(self):
        self.assertGreater(
            _image_match_score("Trump tariff China", "Trump tariff dispute with China"),
            0.0,
        )



    def test_publishing_tick_repairs_one_existing_story_without_using_new_story_slot(self):
        fresh = {
            "slug": "fresh-story",
            "source_url": "https://example.test/fresh-story",
            "category": "world",
            "original_language": "en",
        }
        old = {
            "slug": "old-thin-story",
            "source_url": "https://example.test/old-thin-story",
            "source_name": "Example News",
            "source_domain": "example.test",
            "original_language": "en",
        }
        old_raw = {
            "slug": "old-thin-story",
            "source_url": old["source_url"],
            "_database_backfill": True,
        }
        with patch.object(world_pulse, "MAX_ARTICLES_PER_REFRESH", 1):
            with patch.object(world_pulse, "_db_fetch_articles_needing_editorial", return_value=[old]):
                with patch.object(world_pulse, "_raw_from_stored_article", return_value=old_raw):
                    batch, selected_queue_keys = world_pulse._select_news_publication_batch([fresh])

        self.assertEqual(len(batch), 2)
        self.assertEqual(batch[0]["source_url"], fresh["source_url"])
        self.assertEqual(batch[1]["source_url"], old["source_url"])
        self.assertEqual(selected_queue_keys, {world_pulse._canonical_story_url(fresh["source_url"])})


    def test_editorial_response_cooldowns_are_prompt_version_scoped(self):
        key = world_pulse._gemini_editorial_response_cooldown_state_key("gemini-3.5-flash-lite")
        self.assertEqual(
            key,
            "gemini_cooldown:gemini-3.5-flash-lite:editorial:details-floor-v2",
        )


    def test_editorial_validation_measures_details_separately_from_summary(self):
        summary = "Officials announced the revised public program today."
        details = (
            "The ministry said regional offices will publish the implementation schedule next week. "
            "Local agencies must review existing applications and notify affected households before "
            "the new rules take effect. Officials said the transition will include updated guidance, "
            "a public information page, and a review process for cases that need additional support. "
            "The ministry expects agencies to report progress during the first month and will publish "
            "further operational details when the timetable is final."
        )
        fields = {
            "title_en": "Officials announce a revised public program",
            "summary_en": summary,
            "content_en": summary + " " + details,
        }
        metrics = world_pulse._editorial_validation_diagnostics(fields, "en")
        self.assertEqual(metrics["details_words_after_summary_removal"], len(details.split()))
        self.assertGreaterEqual(metrics["details_chars_after_summary_removal"], 320)
        self.assertGreaterEqual(metrics["details_words_after_summary_removal"], 45)
        self.assertTrue(metrics["details_meet_publication_floor"])

    def test_editorial_prompt_matches_publication_details_minimum(self):
        prompt = world_pulse._build_editorial_prompt([{
            "index": 0,
            "category": "world",
            "source": "Example",
            "source_url": "https://example.test/story",
            "headline": "A sufficiently descriptive example headline",
            "rss_excerpt": "A source excerpt with facts for an editorial brief.",
            "source_language": "ar",
        }])
        self.assertIn("45 whitespace-separated words", prompt)
        self.assertIn("320 characters", prompt)
        self.assertIn("never count the summary toward the details minimum", prompt)
        self.assertIn("leave the source-language details empty", prompt)

    def test_publishing_tick_does_not_rewrite_headline_only_publishers(self):
        fresh = {
            "slug": "fresh-story",
            "source_url": "https://example.test/fresh-story",
            "category": "world",
            "original_language": "en",
        }
        restricted = {
            "slug": "restricted-story",
            "source_url": "https://www.reuters.com/world/example",
            "source_name": "Reuters",
            "source_domain": "reuters.com",
            "original_language": "en",
        }
        with patch.object(world_pulse, "_db_fetch_articles_needing_editorial", return_value=[restricted]):
            with patch.object(world_pulse, "_is_headline_only_domain", return_value=True):
                batch, selected_queue_keys = world_pulse._select_news_publication_batch([fresh])

        self.assertEqual(len(batch), 1)
        self.assertEqual(batch[0]["source_url"], fresh["source_url"])
        self.assertEqual(selected_queue_keys, {world_pulse._canonical_story_url(fresh["source_url"])})

    def test_five_minute_publication_tick_matches_bounded_discovery_queue(self):
        self.assertEqual(world_pulse.NEWS_DISCOVERY_REFRESH_MINUTES, 15)
        self.assertEqual(world_pulse.NEWS_REFRESH_MINUTES, 5)
        self.assertEqual(world_pulse.NEWS_RETRY_MINUTES, 5)
        self.assertEqual(world_pulse.MAX_ARTICLES_PER_REFRESH, 1)
        self.assertEqual(world_pulse.MAX_QUEUE_ADDITIONS_PER_DISCOVERY, 3)

    def test_scheduled_archive_image_backfill_uses_catalogues_without_gemini_generation(self):
        row = {
            "slug": "archive-image-repair",
            "source_url": "https://example.test/archive-image-repair",
            "category": "technology",
            "source_name": "Example",
            "source_domain": "example.test",
            "original_language": "en",
            "title_en": "A new semiconductor research project",
            "summary_en": "The research team described a new semiconductor project and its next phase.",
        }
        with patch.object(world_pulse, "_db_fetch_articles_needing_images", return_value=[row]):
            with patch.object(world_pulse, "_enrich_article_images") as enrich:
                with patch.object(world_pulse, "_db_update_article_images", return_value=1):
                    world_pulse._backfill_missing_article_images(limit=1)
        enrich.assert_called_once()
        self.assertFalse(enrich.call_args.kwargs["allow_ai_generation"])


    def test_moderate_metadata_match_is_sent_to_vision_but_never_displayed_unreviewed(self):
        candidate = {
            "image_url": "https://images.example.test/loosely-related.jpg",
            "image_source": "wikimedia_relevant",
            "_image_relevance_score": 0.383,
            "_image_relevance_evidence": "Iran oil story with a generic portrait",
            "image_title": "A loosely related maritime news photograph",
            "image_credit": "Example contributor",
            "image_credit_url": "https://commons.wikimedia.org/wiki/Example",
            "image_provider_url": "https://commons.wikimedia.org/wiki/Example",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
        }
        with patch.object(world_pulse, "_image_search_query_variants", return_value=["Iran oil tanker blockade naval crisis"]):
            with patch.object(world_pulse, "_image_search_query", return_value="Iran oil tanker blockade naval crisis"):
                with patch.object(world_pulse, "_english_image_anchor_query", return_value=""):
                    with patch.object(world_pulse, "_search_any_reusable_image", return_value=candidate):
                        with patch.object(world_pulse, "_image_match_score", return_value=0.383):
                            result = world_pulse._search_article_image_with_variants(
                                "Iran oil tanker blockade naval crisis",
                                "A report about a maritime oil disruption.",
                                "en",
                                "world",
                            )

        self.assertEqual(result["image_source"], "wikimedia_relevant")
        self.assertTrue(result["image_relevance_verified"])
        self.assertFalse(result["image_safety_reviewed"])
        self.assertFalse(world_pulse._image_license_verified(result))
        self.assertEqual(world_pulse.MIN_IMAGE_RELEVANCE_SCORE, 0.35)


    def test_gemini_editorial_generation_uses_json_schema_contract(self):
        schema = world_pulse.GEMINI_EDITORIAL_JSON_SCHEMA
        self.assertEqual(schema["type"], "object")
        self.assertFalse(schema["additionalProperties"])
        story_schema = schema["properties"]["stories"]["items"]
        self.assertEqual(story_schema["type"], "object")
        self.assertFalse(story_schema["additionalProperties"])
        self.assertEqual(
            set(story_schema["required"]),
            {
                "index", "title_ar", "title_en", "summary_ar", "summary_en",
                "content_ar", "content_en",
            },
        )

        config = world_pulse.types.GenerateContentConfig(
            response_mime_type="application/json",
            response_json_schema=schema,
            temperature=0.2,
            max_output_tokens=8192,
        )
        self.assertEqual(config.response_json_schema["type"], "object")
        self.assertIsNone(config.response_schema)

    def test_news_queue_alternates_languages_when_both_are_waiting(self):
        english_first = {
            "source_url": "https://example.test/en-first",
            "original_language": "en",
        }
        arabic_second = {
            "source_url": "https://example.test/ar-second",
            "original_language": "ar",
        }
        with patch.object(world_pulse, "_db_fetch_articles_needing_editorial", return_value=[]):
            selected, _keys = world_pulse._select_news_publication_batch(
                [english_first, arabic_second],
                last_published_language="en",
            )
        self.assertEqual(selected[0]["source_url"], arabic_second["source_url"])

        with patch.object(world_pulse, "_db_fetch_articles_needing_editorial", return_value=[]):
            selected, _keys = world_pulse._select_news_publication_batch(
                [arabic_second, english_first],
                last_published_language="ar",
            )
        self.assertEqual(selected[0]["source_url"], english_first["source_url"])

if __name__ == "__main__":
    unittest.main()
