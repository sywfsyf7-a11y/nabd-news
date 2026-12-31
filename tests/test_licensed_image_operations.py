"""Rights, disabled-generation and catalogue-outage regressions."""
import io
import json
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import app as news
from image_sources import ImageProviderHealth, canonical_cc_license, origin_page_confirms_license, photographic_subject_query


class LicensedImageOperationsTests(unittest.TestCase):
    def setUp(self):
        health = patch.object(news, "_IMAGE_PROVIDER_HEALTH", ImageProviderHealth())
        health.start()
        self.addCleanup(health.stop)

    def test_disabled_generation_never_calls_model_or_quota_database(self):
        with (
            patch.object(news, "GEMINI_IMAGE_GENERATION_ENABLED", False),
            patch.object(news, "ADMIN_GEMINI_IMAGE_GENERATION_ENABLED", False),
            patch.object(news, "_db_count_gemini_images_last_24h") as auto_quota,
            patch.object(news, "_db_count_admin_gemini_images_last_24h") as admin_quota,
            patch.object(news.genai, "Client") as client,
        ):
            self.assertEqual(news._reserve_gemini_image_slots(1), 0)
            self.assertEqual(news._generate_gemini_article_image({"original_title": "NASA spacecraft"}), {})
            self.assertEqual(news._generate_gemini_article_image({"original_title": "NASA spacecraft"}, manual_admin=True), {})
            self.assertEqual(news._admin_generate_and_save_article_image("saved-story"), "disabled")
        client.assert_not_called()
        auto_quota.assert_not_called()
        admin_quota.assert_not_called()

    def test_duplicate_photo_removal_never_searches_or_reuses_old_trust_flags(self):
        photo = {
            "source_url": "https://example.test/news/tanker", "category": "world",
            "title_en": "An oil tanker enters the port", "original_language": "en",
            "image_url": "/media/catalogued/" + "a" * 40,
            "image_source": "openverse_licensed", "image_credit": "Reviewed creator",
            "image_provider_url": "https://www.flickr.com/photos/creator/123456/",
            "image_credit_url": "https://www.flickr.com/photos/creator/123456/",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_safety_reviewed": True, "image_relevance_verified": True,
            "image_license_name": "CC BY 4.0", "image_provider_name": "Openverse",
            "image_context_label": "Reference image", "image_edit_note": "Resized",
            "_image_rights_evidence": {"original_verification": "confirmed"},
            "image_rights_record": {"creator_credit": "Reviewed creator"},
            "published_at": datetime.now(timezone.utc),
        }
        newest = dict(photo)
        duplicate = {**photo, "published_at": photo["published_at"] - timedelta(minutes=1),
                     "_fallback_cached_image": dict(photo)}
        raw_alternative = {
            "image_url": "https://example.test/unreviewed.jpg", "image_source": "openverse_licensed",
            "image_credit": "Unreviewed creator", "image_provider_url": photo["image_provider_url"],
            "image_license_url": photo["image_license_url"],
        }
        with (
            patch.object(news, "MAX_IMAGE_LOOKUPS_PER_REFRESH", 8),
            patch.object(news, "_search_any_reusable_image", return_value=raw_alternative) as search,
            patch.object(news, "_cache_reusable_image") as review,
        ):
            news._avoid_repeated_news_photos([duplicate, newest])
        search.assert_not_called()
        review.assert_not_called()
        self.assertEqual(newest, photo)
        self.assertFalse(duplicate["image_safety_reviewed"])
        self.assertFalse(duplicate["image_relevance_verified"])
        self.assertFalse(news._image_license_verified(duplicate))
        for key in ("image_url", "image_credit", "image_credit_url", "image_provider_url", "image_license_url",
                    "image_license_name", "image_provider_name", "image_context_label", "image_edit_note"):
            self.assertEqual(duplicate[key], "")
        self.assertNotIn("_image_rights_evidence", duplicate)
        self.assertNotIn("image_rights_record", duplicate)
        self.assertNotIn("_fallback_cached_image", duplicate)
        public_story = news._normalise_story(duplicate, "en")
        self.assertTrue(public_story["image_url"].startswith("/media/editorial.svg?"))
        self.assertEqual(public_story["image_source"], "editorial_generated")
        self.assertEqual(public_story["image_context_label"], "")
        self.assertEqual(public_story["image_license_url"], "")

    def test_disabled_admin_template_hides_generation_form_and_creation_option(self):
        with news.app.test_request_context("/admin/articles"):
            template = news.app.jinja_env.get_template("admin_articles.html")
            html = template.render(
                rows=[], total=0, query="", active_category="all", category_names=news.CATEGORY_NAMES,
                category_keys=list(news.CATEGORY_NAMES), show_hidden=False, page=1, total_pages=1,
                edit_article={"slug": "existing", "image_url": "", "original_language": "en"},
                notice="", db_error="", csrf_token="test", admin_gemini_image_generation_limit=8,
                admin_gemini_image_generation_enabled=False,
            )
        self.assertNotIn('value="generate_ai_article_image"', html)
        self.assertNotIn('<option value="ai">', html)
        self.assertIn('value="retry_article_image"', html)
        self.assertIn("توليد الصور الجديدة معطّل", html)

    def test_source_controls_distinguish_disabled_generation_and_available_catalogues(self):
        with patch.object(news, "_control_enabled", return_value=True), patch.object(news, "GEMINI_IMAGE_GENERATION_ENABLED", False):
            controls = {row["key"]: row for row in news._known_source_controls()}
        self.assertTrue(controls["image:gemini_generated"]["generation_paused"])
        self.assertIn("الأرشيف السابق", controls["image:gemini_generated"]["configuration_note"])
        self.assertIn("image:smithsonian_open_access", controls)
        self.assertIn("image:smithsonian_open_access", news._known_control_cache_keys())

    def test_http_200_api_error_is_an_outage_not_an_empty_catalogue(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({"error": {
            "code": "cirrussearch-too-busy-error", "info": "untrusted sensitive body",
        }}).encode()
        with patch.object(news, "urlopen", return_value=response):
            self.assertEqual(news._image_catalogue_json(object(), "wikimedia_relevant"), {})
        news._IMAGE_PROVIDER_HEALTH.result("wikimedia_relevant", False, 1)
        row = news._image_provider_diagnostics_snapshot()[0]
        self.assertEqual(row["state"], "error")
        self.assertEqual(row["reason"], "upstream_api_error")
        self.assertEqual(row["empty"], 0)
        self.assertGreater(row["cooldown_remaining_seconds"], 0)
        self.assertNotIn("sensitive", json.dumps(row))

    def test_provider_cooldown_prevents_repeated_queries_in_same_batch(self):
        news._IMAGE_PROVIDER_HEALTH.record("wikimedia_relevant", "error", reason="rate_limited", cooldown=120)
        finder = MagicMock()
        with patch.object(news, "_control_enabled", return_value=True):
            self.assertEqual(news._search_image_provider_group("test", (("image:wikimedia_relevant", finder),)), {})
        finder.assert_not_called()

    def test_429_has_a_distinct_reason_without_response_body(self):
        error = HTTPError("https://api.openverse.org", 429, "private detail", {}, io.BytesIO(b"secret body"))
        with patch.object(news, "urlopen", side_effect=error):
            self.assertEqual(news._image_catalogue_json(object(), "openverse_licensed"), {})
        row = news._image_provider_diagnostics_snapshot()[0]
        self.assertEqual(row["reason"], "rate_limited")
        self.assertNotIn("secret", json.dumps(row))

    def test_politics_uses_general_catalogues_without_irrelevant_archives(self):
        with (
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_search_approved_presskit_image", return_value={}),
            patch.object(news, "_search_image_provider_group", return_value={}) as group,
        ):
            news._search_any_reusable_image("Election debate in France", "en", "politics")
        self.assertEqual(group.call_count, 1)
        providers = {key for key, _ in group.call_args.args[1]}
        self.assertEqual(providers, {"image:wikimedia_relevant", "image:openverse_licensed"})

    def test_space_search_reaches_nasa_in_first_pool_and_arabic_retry(self):
        with (
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_search_approved_presskit_image", return_value={}),
            patch.object(news, "_search_image_provider_group", return_value={}) as group,
        ):
            news._search_any_reusable_image("NASA Webb telescope", "ar", "science", open_only=True)
        self.assertIn("image:nasa_images", {key for key, _ in group.call_args_list[0].args[1]})

    def test_arabic_search_tries_translated_specific_subject_before_arabic(self):
        variants = news._image_search_query_variants("ناسا تكشف نتائج تلسكوب جيمس ويب", "صور جديدة للمجرات", "science")
        self.assertIn("Webb", variants[0])
        self.assertIn("telescope", variants[0])
        self.assertFalse(any("laboratory microscope" in query for query in variants))

    def test_short_object_query_comes_from_the_source_and_not_a_category_guess(self):
        self.assertEqual(photographic_subject_query("تتأثر ناقلات النفط في مضيق هرمز"), "oil tanker")
        self.assertEqual(photographic_subject_query("New technology innovation announced"), "")
        self.assertIn("oil tanker", news._image_search_query_variants(
            "أزمة بحرية وحصار نفطي في إيران", "تتأثر ناقلات النفط في مضيق هرمز", "world"))
        self.assertGreater(news._image_match_score("oil tankers", "An oil tanker at sea"), 0.9)
        self.assertEqual(news._image_match_score("oil tankers", "A portrait of an Iranian official"), 0)

    def test_nasa_insignia_and_third_party_copyright_are_rejected(self):
        for title, description in (("NASA Artemis mission patch", "NASA Artemis lunar rocket"),
                                   ("NASA Artemis lunar rocket", "Photo copyright a third-party photographer")):
            data = {"collection": {"items": [{"data": [{"title": title, "description": description,
                    "nasa_id": "one"}], "links": [{"rel": "preview", "href": "https://images-assets.nasa.gov/one.jpg"}]}]}}
            with patch.object(news, "_image_catalogue_json", return_value=data):
                self.assertEqual(news._search_nasa_image("NASA Artemis lunar rocket", "en", "science"), {})

    def test_cc_urls_do_not_accept_nc_nd_or_lookalike_hosts(self):
        for url in (
            "https://creativecommons.org/licenses/by-nc/4.0/",
            "https://creativecommons.org/licenses/by-nd/4.0/",
            "https://creativecommons.org.evil.test/licenses/by/4.0/",
        ):
            self.assertEqual(canonical_cc_license(url), "")
        self.assertEqual(canonical_cc_license("http://creativecommons.org/licenses/by-sa/4.0/deed.en"),
                         "https://creativecommons.org/licenses/by-sa/4.0/")
        for url in ("https://user:password@creativecommons.org/licenses/by/4.0/",
                    "https://api.openverse.org:9999/v1/images/", "https://api.openverse.org:invalid/v1/images/"):
            self.assertEqual(news._https_url(url), "")

    def test_indexed_license_requires_an_explicit_original_item_license_link(self):
        expected = "https://creativecommons.org/licenses/by/2.0/"
        self.assertFalse(origin_page_confirms_license('<script>{"license": "' + expected + '"}</script>', expected))
        self.assertFalse(origin_page_confirms_license('<a href="' + expected + '">A licence menu</a>', expected))
        self.assertFalse(origin_page_confirms_license('<a rel="license" href="https://creativecommons.org/licenses/by-nc/2.0/">NC</a>', expected))
        self.assertTrue(origin_page_confirms_license('<a href="' + expected + 'deed.en" rel="license noopener">CC BY</a>', expected))

    def test_unverified_openverse_origin_cannot_reach_image_download_or_storage(self):
        candidate = {
            "image_url": "https://images.example.test/a.jpg", "image_source": "openverse_licensed",
            "image_cache_url": "https://api.openverse.org/v1/images/abcd1234/thumb/",
            "image_credit": "Creator", "image_provider_url": "https://unverified.example.test/photo",
            "image_credit_url": "https://unverified.example.test/photo",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
        }
        with patch.object(news, "urlopen") as fetch, patch.object(news, "_catalogued_image_exists") as exists:
            result = news._cache_reusable_image(candidate, {"original_title": "An oil tanker"})
        self.assertEqual(result["image_url"], "")
        self.assertEqual(result["_image_review_reason"], "origin_license_unverified")
        fetch.assert_not_called()
        exists.assert_not_called()

    def test_flickr_original_item_confirms_the_indexed_license(self):
        candidate = {"image_provider_url": "https://www.flickr.com/photos/creator/123456/",
                     "image_license_url": "https://creativecommons.org/licenses/by/4.0/"}
        response = MagicMock()
        response.__enter__.return_value.geturl.return_value = candidate["image_provider_url"]
        response.__enter__.return_value.read.return_value = b'<a rel="license" href="https://creativecommons.org/licenses/by/4.0/deed.en">Licence</a>'
        with patch.object(news, "urlopen", return_value=response):
            self.assertTrue(news._verify_openverse_original_item(candidate, {}))
        self.assertEqual(candidate["_image_rights_evidence"]["original_verification"], "confirmed")

    def test_rights_snapshot_keeps_attribution_origin_license_and_changes(self):
        record = news._image_rights_record({
            "image_source": "wikimedia_relevant", "image_title": "An orbital observatory",
            "image_credit": "Example creator", "image_provider_url": "https://commons.wikimedia.org/wiki/File:One.jpg",
            "image_license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        }, "https://upload.wikimedia.org/original.jpg")
        self.assertEqual(record["creator_credit"], "Example creator")
        self.assertEqual(record["license_label"], "CC BY-SA 4.0")
        self.assertIn("resized_with_aspect_ratio", record["changes"])
        self.assertIn("recorded_at", record)
        self.assertEqual(record["usage"], "subject_reference_not_verified_event_photo")

    def test_warm_display_cache_adds_and_clears_reference_labels_with_the_photo(self):
        source_url = "https://example.test/news/observatory"
        story = {"source_url": source_url, "image_fallback_url": "/media/editorial.svg"}
        photo = {
            "source_url": source_url, "image_url": "/media/catalogued/" + "a" * 40,
            "image_source": "wikimedia_relevant", "image_credit": "Creator — Observatory",
            "image_provider_url": "https://commons.wikimedia.org/wiki/File:Observatory.jpg",
            "image_license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
            "image_safety_reviewed": True, "image_relevance_verified": True,
        }
        with (
            patch.object(news, "_DISPLAY_STORIES_CACHE", {"ar": (0, [story])}),
            patch.object(news, "_DB_ARTICLES_CACHE", None),
            patch.object(news, "_archive_file_lock", return_value=None),
            patch.object(news, "_archive_unlock"),
            patch.object(news, "_read_shared_archive_cache", return_value=None),
            patch.object(news, "_invalidate_public_api_cache_if_ready"),
        ):
            news._sync_cached_image_metadata([photo])
            self.assertIn("ليست توثيقًا", story["image_context_label"])
            self.assertIn("ترخيص الأصل", story["image_edit_note"])
            news._sync_cached_image_metadata([{"source_url": source_url, "image_source": "none"}])
            self.assertEqual(story["image_context_label"], "")
            self.assertEqual(story["image_edit_note"], "")


if __name__ == "__main__":
    unittest.main()
