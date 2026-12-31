"""Image regressions: relevance, safe retention, quotas, and bounded work."""
import time
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import app as world_pulse


def approved_photo(source_url="https://example.org/news/one"):
    return {
        "source_url": source_url,
        "original_title": "NASA satellite enters orbit",
        "original_summary": "NASA confirms the satellite is collecting observations from orbit.",
        "original_language": "en",
        "category": "science",
        "image_url": "/media/catalogued/" + "a" * 40,
        "image_source": "wikimedia_relevant",
        "image_credit": "Example creator",
        "image_credit_url": "https://commons.wikimedia.org/wiki/File:Satellite.jpg",
        "image_provider_url": "https://commons.wikimedia.org/wiki/File:Satellite.jpg",
        "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
        "image_checked_at": datetime.now(timezone.utc) - timedelta(days=1),
        "image_safety_reviewed": True,
        "image_relevance_verified": True,
    }


class ImagePipelineReliabilityTests(unittest.TestCase):
    def test_interactions_quota_body_reports_zero_capacity_and_retry_without_secrets(self):
        body = {"error": {
            "message": "Private project project-123, key AIza-secret-should-not-appear",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{
                    "quotaMetric": "generativelanguage.googleapis.com/generate_images_free_tier_requests",
                    "quotaId": "GenerateImagesPerDayPerProjectPerModel-FreeTier",
                    "quotaValue": "0",
                    "quotaDimensions": {"model": "gemini-nano-banana-2.1", "location": "global", "project": "project-123"},
                    "subject": "projects/123456789",
                }]},
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "23.5s"},
            ],
        }}
        for payload in (body, json.dumps(body)):
            with self.subTest(payload_type=type(payload).__name__):
                diagnostic = world_pulse._gemini_quota_diagnostic(SimpleNamespace(body=payload))
                self.assertIn("capacity=zero_free_tier", diagnostic)
                self.assertIn("retry_after_seconds=23.5", diagnostic)
                self.assertIn("limit=0", diagnostic)
                self.assertIn("model=gemini-nano-banana-2.1", diagnostic)
                for private in ("project-123", "123456789", "AIza", "Private project", "subject"):
                    self.assertNotIn(private, diagnostic)

    def test_quota_diagnostic_does_not_guess_a_reason_from_raw_message(self):
        diagnostic = world_pulse._gemini_quota_diagnostic(SimpleNamespace(
            body="API key AIza-secret should not be printed",
            message="Project private-project billing issue; limit:0",
        ))
        self.assertEqual(diagnostic, "quota_details=unavailable")

    def test_arabic_context_contributes_event_terms_to_image_search(self):
        query = world_pulse._image_search_query(
            "إيران تعلن إجراءات جديدة", "ناقلات النفط مضيق هرمز إمدادات بحرية"
        )
        for term in ("إيران", "ناقلات", "النفط", "مضيق", "هرمز"):
            self.assertIn(term, query)

    def test_non_finite_out_of_range_or_boolean_confidence_never_approves_an_image(self):
        payload = {
            "safe_for_general_news_site": True,
            "sexual_or_nudity": False,
            "revealing_swimwear_or_underwear": False,
            "graphic_violence_or_gore": False,
            "hate_or_extremist_symbolism": False,
            "topic_match": True,
            "visual_summary": "A satellite above Earth.",
        }
        for confidence in (float("nan"), float("inf"), -1, 1.01, True, "0.95"):
            with self.subTest(confidence=confidence):
                client = MagicMock()
                client.models.generate_content.return_value = SimpleNamespace(
                    parsed={**payload, "confidence": confidence}
                )
                with (
                    patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("test-key",)),
                    patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")),
                    patch.object(world_pulse.genai, "Client", return_value=client),
                ):
                    approved, _reason = world_pulse._review_news_image_safety(
                        b"image", "image/jpeg", approved_photo()
                    )
                self.assertFalse(approved)

    def test_review_does_not_start_after_batch_deadline(self):
        with (
            patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("test-key",)),
            patch.object(world_pulse.genai, "Client") as factory,
        ):
            approved, reason = world_pulse._review_news_image_safety(
                b"image", "image/jpeg",
                {**approved_photo(), "_image_deadline": time.monotonic() - 1},
            )
        self.assertFalse(approved)
        self.assertEqual(reason, "review_deadline_reached")
        factory.assert_not_called()

    def test_review_can_reach_third_account_after_fast_quota_and_auth_failures(self):
        payload = {
            "safe_for_general_news_site": True,
            "sexual_or_nudity": False,
            "revealing_swimwear_or_underwear": False,
            "graphic_violence_or_gore": False,
            "hate_or_extremist_symbolism": False,
            "topic_match": True,
            "visual_summary": "A satellite above Earth.",
            "confidence": 0.95,
        }
        clients = [MagicMock(), MagicMock(), MagicMock()]
        clients[0].models.generate_content.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED")
        clients[1].models.generate_content.side_effect = RuntimeError("403 API_KEY_INVALID")
        clients[2].models.generate_content.return_value = SimpleNamespace(parsed=payload)
        with (
            patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("one", "two", "three")),
            patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")),
            patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True) as persist,
            patch.object(world_pulse.genai, "Client", side_effect=clients) as factory,
        ):
            approved, reason = world_pulse._review_news_image_safety(
                b"image", "image/jpeg", approved_photo()
            )
        self.assertTrue(approved)
        self.assertEqual(reason, "approved")
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(persist.call_count, 2)

    def test_provider_group_retains_multiple_candidates_from_the_same_catalogue(self):
        first = {
            "image_url": "https://upload.wikimedia.org/first.jpg",
            "image_source": "wikimedia_relevant", "_image_relevance_score": 0.9,
        }
        second = {**first, "image_url": "https://upload.wikimedia.org/second.jpg", "_image_relevance_score": 0.8}
        with patch.object(world_pulse, "_control_enabled", return_value=True):
            result = world_pulse._search_image_provider_group(
                "test", (("image:wikimedia_relevant", lambda: {**first, "_image_candidates": [second]}),)
            )
        self.assertEqual(result["image_url"], first["image_url"])
        self.assertEqual(result["_image_candidates"][0]["image_url"], second["image_url"])

    def test_generation_reaches_valid_third_key_without_global_auth_cooldown(self):
        import io
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (640, 360), "#234567").save(buffer, format="JPEG")
        clients = [MagicMock(), MagicMock(), MagicMock()]
        for client in clients[:2]:
            client.interactions.create.side_effect = RuntimeError("403 API_KEY_INVALID")
        clients[2].interactions.create.return_value = SimpleNamespace(
            output_image=SimpleNamespace(data=buffer.getvalue())
        )
        with (
            patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True),
            patch.object(world_pulse, "GEMINI_API_KEY", "one"),
            patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("one", "two", "three")),
            patch.object(world_pulse, "MAX_GEMINI_IMAGE_KEY_ATTEMPTS_PER_STORY", 2),
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")),
            patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True) as persist,
            patch.object(world_pulse.genai, "Client", side_effect=clients) as factory,
            patch.object(world_pulse, "_review_news_image_safety", return_value=(True, "approved")),
            patch.object(world_pulse, "_store_gemini_generated_image", return_value="b" * 32),
        ):
            result = world_pulse._generate_gemini_article_image(approved_photo())
        self.assertEqual(result["image_url"], "/media/generated/" + "b" * 32)
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(persist.call_count, 2)
        for call in persist.call_args_list:
            self.assertTrue(call.kwargs["state_key"].startswith("gemini_key_cooldown:"))

    def test_dedicated_image_key_and_legacy_429_do_not_block_available_budget(self):
        with (
            patch.object(world_pulse, "GEMINI_API_KEY", ""),
            patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("image-only-key",)),
            patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_REFRESH", 1),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_24H", 4),
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_db_count_gemini_images_last_24h", return_value=0),
            patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(100, "rate_limited_429")),
            patch.object(world_pulse, "_LAST_REFRESH_ATTEMPT", 123),
            patch.object(world_pulse, "_AI_IMAGE_REFRESH_MARKER", 122),
            patch.object(world_pulse, "_AI_IMAGE_CALLS_THIS_REFRESH", 0),
        ):
            self.assertEqual(world_pulse._reserve_gemini_image_slots(1), 1)

    def test_alternative_is_reviewed_after_top_candidate_is_unsafe(self):
        first = {
            "image_url": "https://upload.wikimedia.org/unsafe.jpg",
            "image_source": "wikimedia_relevant",
        }
        second = {
            "image_url": "https://upload.wikimedia.org/satellite.jpg",
            "image_source": "wikimedia_relevant",
        }
        safe = approved_photo()
        raw = {key: value for key, value in safe.items() if not key.startswith("image_")}
        with (
            patch.object(world_pulse, "_search_article_image_with_variants", return_value={**first, "_image_candidates": [second]}),
            patch.object(world_pulse, "_cache_reusable_image", side_effect=[
                {"image_url": "", "_image_review_reason": "unsafe_or_off_topic"}, safe,
            ]) as cache,
            patch.object(world_pulse, "_generate_gemini_article_image") as generate,
        ):
            result = world_pulse._resolve_article_image(raw)
        self.assertEqual(result["image_url"], safe["image_url"])
        self.assertEqual([call.args[0]["image_url"] for call in cache.call_args_list], [first["image_url"], second["image_url"]])
        generate.assert_not_called()

    def test_provider_alternatives_keep_story_level_relevance_gate(self):
        primary = {
            "image_url": "https://upload.wikimedia.org/satellite.jpg",
            "image_source": "wikimedia_relevant",
            "_image_relevance_score": 0.9,
            "_image_relevance_evidence": "NASA satellite orbit Earth spacecraft",
        }
        alternate = {
            **primary, "image_url": "https://api.openverse.org/satellite.jpg",
            "image_source": "openverse_licensed", "_image_relevance_score": 0.8,
        }
        unrelated = {
            **primary, "image_url": "https://api.openverse.org/portrait.jpg",
            "_image_relevance_evidence": "A portrait of a politician at an event",
        }
        with patch.object(world_pulse, "_search_any_reusable_image", return_value={
            **primary, "_image_candidates": [alternate, unrelated],
        }):
            result = world_pulse._search_article_image_with_variants(
                "NASA satellite orbit", "", "en", "science"
            )
        self.assertEqual(result["image_url"], primary["image_url"])
        self.assertEqual([item["image_url"] for item in result["_image_candidates"]], [alternate["image_url"]])
        self.assertFalse(result["image_safety_reviewed"])

    def test_periodic_review_outage_preserves_previously_approved_durable_photo(self):
        previous = approved_photo()
        raw = {**previous, "_revalidating_cached_image": True}
        with (
            patch.object(world_pulse, "_db_fetch_all", return_value=[dict(previous)]),
            patch.object(world_pulse, "_MEMORY_ARTICLES", {}),
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_reserve_gemini_image_slots", return_value=0),
            patch.object(world_pulse, "_read_catalogued_image", return_value=(b"stored-image", "image/jpeg")),
            patch.object(world_pulse, "_review_news_image_safety", return_value=(False, "review_provider_unavailable")),
            patch.object(world_pulse, "_search_article_image_with_variants") as search,
        ):
            world_pulse._enrich_article_images([raw])
        self.assertEqual(raw["image_url"], previous["image_url"])
        self.assertTrue(raw["image_safety_reviewed"])
        search.assert_not_called()

    def test_explicit_rejection_never_restores_previous_photo(self):
        previous = approved_photo()
        raw = {
            **previous, "image_url": "", "image_source": "none",
            "_fallback_cached_image": previous, "_revalidating_cached_image": True,
        }
        with (
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_read_catalogued_image", return_value=(b"stored-image", "image/jpeg")),
            patch.object(world_pulse, "_review_news_image_safety", return_value=(False, "unsafe_or_off_topic")),
            patch.object(world_pulse, "_search_article_image_with_variants", return_value={}),
        ):
            result = world_pulse._resolve_article_image(raw)
        self.assertEqual(result["image_url"], "")
        self.assertFalse(result["image_safety_reviewed"])

    def test_items_outside_batch_limit_keep_their_approved_photos(self):
        first = approved_photo("https://example.org/news/first")
        second = approved_photo("https://example.org/news/second")
        raw = [dict(first), dict(second)]
        with (
            patch.object(world_pulse, "MAX_IMAGE_LOOKUPS_PER_REFRESH", 1),
            patch.object(world_pulse, "_db_fetch_all", return_value=[first, second]),
            patch.object(world_pulse, "_MEMORY_ARTICLES", {}),
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_reserve_gemini_image_slots", return_value=0),
            patch.object(world_pulse, "_resolve_article_image", return_value={"image_url": "", "image_source": "none"}) as resolve,
        ):
            world_pulse._enrich_article_images(raw)
        self.assertEqual(resolve.call_count, 1)
        self.assertEqual(raw[1]["image_url"], second["image_url"])
        self.assertEqual(raw[1]["image_checked_at"], second["image_checked_at"])

    def test_failed_download_never_returns_an_already_flagged_external_hotlink(self):
        candidate = {
            **approved_photo(), "image_url": "https://upload.wikimedia.org/satellite.jpg",
        }
        with (
            patch.object(world_pulse, "_catalogued_image_exists", return_value=False),
            patch.object(world_pulse, "urlopen", side_effect=OSError("temporary outage")),
        ):
            result = world_pulse._cache_reusable_image(candidate, approved_photo())
        self.assertEqual(result["image_url"], "")
        self.assertFalse(result["image_safety_reviewed"])


if __name__ == "__main__":
    unittest.main()
