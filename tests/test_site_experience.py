"""Regression tests for fast article navigation and distinct editorial fields."""
import json
import unittest
import os
import tempfile
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from datetime import datetime, timezone, timedelta
from urllib.parse import parse_qs, urlparse
from unittest.mock import MagicMock, patch

import app as world_pulse


VALID_AR_BODY = "توضح المادة المنشورة أن التطور المعلن يرتبط بخطوة محددة يعمل عليها الفريق المعني، وتشرح المعلومات المتاحة الهدف المباشر من هذه الخطوة وما الذي سيجري في المرحلة التالية. ويعرض التقرير الوقائع التي ذكرها الناشر، ويفصل بين ما تم تأكيده وما لا يزال قيد الدراسة، من دون إضافة تواريخ أو أرقام أو تصريحات لم يوردها المصدر. كما يبيّن السياق الذي قدمته الجهة المعنية، والجهات المذكورة في الخبر، وطبيعة الإجراءات التي جرى الإعلان عنها. وتشير المادة إلى أن تفاصيل إضافية قد تصدر بعد استكمال المراجعة المحددة، لكنها لا تقدم موعداً نهائياً أو نتيجة لم تعلن بعد. لذلك يقتصر هذا العرض على المعلومات الواردة في النص الأصلي، ويوضح حدود ما تسمح به البيانات المتاحة للقارئ، ويشرح النقاط المؤكدة بصورة مرتبة ومباشرة دون أن ينسب إلى المصدر معلومات لم يذكرها."
VALID_EN_BODY = "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open."


class SiteExperienceTests(unittest.TestCase):
    def setUp(self):
        self._display_cache_temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._display_cache_temp.cleanup)
        cache_path = os.path.join(self._display_cache_temp.name, "display-cache.json")
        patcher = patch.object(world_pulse, "_DISPLAY_SHARED_CACHE_PATH", cache_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        with world_pulse._DISPLAY_STORIES_CACHE_LOCK:
            world_pulse._DISPLAY_STORIES_CACHE.clear()
        with world_pulse._DISPLAY_STORIES_REFRESHING_LOCK:
            world_pulse._DISPLAY_STORIES_REFRESHING.clear()

    def test_editorial_standards_are_public_and_disclose_automated_workflows(self):
        client = world_pulse.app.test_client()
        arabic = client.get("/page/editorial?lang=ar")
        english = client.get("/page/editorial?lang=en")

        self.assertEqual(arabic.status_code, 200)
        self.assertEqual(english.status_code, 200)
        arabic_text = arabic.get_data(as_text=True)
        english_text = english.get_data(as_text=True)
        self.assertIn("المعايير التحريرية", arabic_text)
        self.assertIn("لا ندّعي أن كل مادة خضعت لمراجعة بشرية مستقلة", arabic_text)
        self.assertIn("Editorial Standards", english_text)
        self.assertIn("we do not claim that every item receives independent human review", english_text)
        self.assertIn("headline or short feed excerpt alone is not enough", english_text)

    def test_in_process_article_working_set_is_bounded_and_keeps_recent_stories(self):
        base = datetime(2026, 10, 1, tzinfo=timezone.utc)
        rows = [
            {
                "source_url": f"https://example.com/memory-{index}",
                "published_at": base + timedelta(days=index),
                "fetched_at": base + timedelta(days=index),
            }
            for index in range(7)
        ]
        with patch.object(world_pulse, "MAX_MEMORY_ARTICLES", 3):
            with patch.object(world_pulse, "_MEMORY_ARTICLES", {}):
                world_pulse._remember_articles(rows)
                memory = world_pulse._MEMORY_ARTICLES
                self.assertEqual(len(memory), 3)
                self.assertEqual(
                    set(memory),
                    {f"https://example.com/memory-{index}" for index in (4, 5, 6)},
                )

    def test_public_brand_is_localized_in_titles_and_metadata(self):
        for lang, expected_name in (("ar", "نبض نيوز"), ("en", "Nabd News")):
            with self.subTest(lang=lang):
                with patch.object(world_pulse, "_maybe_start_refresh"):
                    with patch.object(world_pulse, "_get_display_stories", return_value=[]):
                        response = world_pulse.app.test_client().get(f"/?lang={lang}")

                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn(f'<meta property="og:site_name" content="{expected_name}">', html)
                self.assertIn(f"<title>{expected_name}</title>", html)
                if lang == "ar":
                    self.assertIn("الأخبار · السياق · الرؤية", html)
                    self.assertNotIn("World Pulse", html)
                else:
                    self.assertIn("NEWS · CONTEXT · PERSPECTIVE", html)
                    self.assertNotIn("نبض العالم", html)

    def test_image_and_archive_memory_limits_remain_bounded(self):
        self.assertLessEqual(world_pulse.MAX_IMAGE_PIXELS, 8_000_000)
        self.assertLessEqual(world_pulse.MAX_SOURCE_IMAGE_BYTES, 20 * 1024 * 1024)
        self.assertLessEqual(world_pulse.MAX_IMAGE_UPLOAD_BYTES, 30 * 1024 * 1024)
        self.assertLessEqual(world_pulse.ARCHIVE_ROWS_PER_CATEGORY_LANGUAGE, 90)
        self.assertLessEqual(world_pulse._CATALOGUED_IMAGE_MEMORY_CACHE_MAX_BYTES, 16 * 1024 * 1024)
        self.assertLessEqual(
            world_pulse._CATALOGUED_IMAGE_MEMORY_CACHE_MAX_ITEM_BYTES,
            world_pulse._CATALOGUED_IMAGE_MEMORY_CACHE_MAX_BYTES,
        )

    def test_homepage_hides_manual_refresh_and_status_ui_but_keeps_compiled_css(self):
        template_path = os.path.join(os.path.dirname(world_pulse.__file__), "templates", "index.html")
        with open(template_path, encoding="utf-8") as handle:
            template = handle.read()
        self.assertNotIn('id="refreshNews"', template)
        self.assertNotIn('id="newsStatusText"', template)
        self.assertNotIn("/api/news-status", template)
        self.assertNotIn("/api/refresh", template)
        self.assertIn("filename='css/site.css'", template)
        self.assertNotIn("cdn.tailwindcss.com", template)
        self.assertNotIn('<img src="{{ story.image_fallback_url }}"', template)
        self.assertNotIn('<img src="{{ article.image_fallback_url }}"', template)
        self.assertEqual(template.count("data-fallback-src="), 3)
        self.assertNotIn("English edition", template)
        self.assertNotIn("article.slug, lang='ar'", template)
        self.assertIn("story.original_language", template)
        self.assertIn("loop.first", template)
        self.assertIn("fetchpriority=", template)
        self.assertIn("story.image_is_illustrative", template)
        self.assertIn("article.image_is_illustrative", template)
        self.assertNotIn('src="https://www.googletagmanager.com/', template)
        self.assertNotIn("gtag('config'", template)
        self.assertIn('id="analytics-config"', template)
        self.assertIn("filename='js/privacy-preferences.js'", template)
        self.assertIn("data-analytics-open", template)
        self.assertEqual(world_pulse.NEWS_REFRESH_MINUTES, 5)
        self.assertEqual(world_pulse.NEWS_DISCOVERY_REFRESH_MINUTES, 15)
        self.assertEqual(world_pulse.NEWS_RETRY_MINUTES, 5)
        self.assertEqual(world_pulse.MAX_QUEUE_ADDITIONS_PER_DISCOVERY, 3)
        self.assertEqual(world_pulse.MAX_ARTICLES_PER_REFRESH, 1)
        self.assertIn("الأخبار تتجدد باستمرار", world_pulse.UI_TEXT["ar"]["live"])
        self.assertIn("Continuously updated", world_pulse.UI_TEXT["en"]["live"])
        tailwind_config_path = os.path.join(os.path.dirname(world_pulse.__file__), "tailwind.config.js")
        self.assertTrue(os.path.exists(tailwind_config_path))

    def test_article_social_sharing_links_and_copy_control_are_available_without_third_party_scripts(self):
        template_path = os.path.join(
            os.path.dirname(world_pulse.__file__), "templates", "index.html"
        )
        with open(template_path, encoding="utf-8") as handle:
            template = handle.read()

        for share_endpoint in (
            "facebook.com/sharer/sharer.php",
            "twitter.com/intent/tweet",
            "api.whatsapp.com/send",
            "t.me/share/url",
            "linkedin.com/sharing/share-offsite",
            "reddit.com/submit",
            'href="mailto:?subject=',
        ):
            self.assertIn(share_endpoint, template)

        self.assertIn('id="copyArticleLink"', template)
        self.assertIn('data-copy-url="{{ share_article_url }}"', template)
        self.assertIn("navigator.clipboard.writeText(url)", template)
        self.assertIn("window.location.href", template)
        self.assertIn("rel=" + '"noopener noreferrer"', template)
        self.assertNotIn("addthis.com", template.casefold())
        self.assertNotIn("sharethis.com", template.casefold())

    def test_persistent_news_queue_serialises_metadata_without_losing_native_language(self):
        item = {
            "slug": "queue-story",
            "source_url": "https://saudigamer.com/story",
            "category": "gaming",
            "source_name": "Saudi Gamer",
            "source_domain": "saudigamer.com",
            "original_title": "عنوان من سعودي جيمر",
            "original_summary": "مقتطف قصير من المصدر",
            "published_at": datetime(2026, 10, 16, tzinfo=timezone.utc),
            "original_language": "ar",
            "headline_only": False,
            "image_url": "https://not-needed.example/photo.jpg",
            "content_en": "This body is intentionally not part of the pending queue.",
        }
        stored = world_pulse._serialise_news_queue_item(item)
        restored = world_pulse._deserialise_news_queue_item(stored)
        self.assertEqual(restored["source_url"], item["source_url"])
        self.assertEqual(restored["original_language"], "ar")
        self.assertEqual(restored["category"], "gaming")
        self.assertEqual(restored["published_at"], item["published_at"])
        self.assertNotIn("image_url", stored)
        self.assertNotIn("content_en", stored)

    def test_persistent_news_discovery_interval_is_separate_from_publish_interval(self):
        now = datetime(2026, 10, 16, 12, 30, tzinfo=timezone.utc)
        state = {"discovered_at": (now - timedelta(minutes=29)).isoformat(), "items": []}
        with patch.object(world_pulse, "NEWS_DISCOVERY_REFRESH_MINUTES", 30):
            self.assertFalse(world_pulse._news_queue_discovery_due(state, now))
            self.assertTrue(world_pulse._news_queue_discovery_due(
                {"discovered_at": (now - timedelta(minutes=31)).isoformat(), "items": []}, now
            ))

    def test_category_source_allowlists_match_the_curated_arabic_and_english_publishers(self):
        expected = {
            "politics": {
                "ar": {"aljazeera.net", "alarabiya.net", "skynewsarabia.com", "aawsat.com", "alquds.co.uk", "wam.ae", "spa.gov.sa"},
                "en": {"bbc.com", "reuters.com", "apnews.com", "politico.com", "theguardian.com"},
            },
            "economy": {
                "ar": {"asharqbusiness.com", "cnbcarabia.com", "mubasher.info", "argaam.com", "aawsat.com", "skynewsarabia.com"},
                "en": {"bloomberg.com", "ft.com", "wsj.com", "cnbc.com", "marketwatch.com"},
            },
            "technology": {
                "ar": {"aitnews.com", "tech-wd.com", "arabhardware.net", "aawsat.com"},
                "en": {"theverge.com", "techcrunch.com", "wired.com", "arstechnica.com"},
            },
            "gaming": {
                "ar": {"saudigamer.com", "arabhardware.net"},
                "en": {"ign.com", "gamespot.com", "polygon.com", "eurogamer.net", "kotaku.com"},
            },
            "sports": {
                "ar": {"filgoal.com", "kooora.com", "beinsports.com", "yallakora.com", "aawsat.com"},
                "en": {"bbc.com", "espn.com", "skysports.com", "theathletic.com"},
            },
            "science": {
                "ar": {"nationalgeographic.com", "aljazeera.net", "aawsat.com"},
                "en": {"nasa.gov", "jpl.nasa.gov", "space.com", "livescience.com", "scientificamerican.com", "nature.com"},
            },
            "culture": {
                "ar": {"alaraby.co.uk", "alarab.co.uk", "aawsat.com"},
                "en": {"lithub.com", "artsy.net", "theguardian.com", "newyorker.com"},
            },
            "world": {
                "ar": {"bbc.com", "france24.com", "dw.com", "aawsat.com", "skynewsarabia.com"},
                "en": {"bbc.com", "euronews.com", "apnews.com", "cnn.com"},
            },
        }
        actual = {
            category: {lang: set(domains) for lang, domains in languages.items()}
            for category, languages in world_pulse.CATEGORY_SOURCE_DOMAINS.items()
        }
        self.assertEqual(actual, expected)
        self.assertNotIn("npr.org", {d for langs in actual.values() for domains in langs.values() for d in domains})
        self.assertNotIn("cnn.com", actual["politics"]["ar"])
        self.assertNotIn("ign.com", actual["gaming"]["ar"])

    def test_art_institute_catalog_is_culture_only_and_requires_public_domain_records(self):
        import json
        from unittest.mock import MagicMock

        with patch.object(world_pulse, "urlopen") as network:
            self.assertEqual(world_pulse._search_art_institute_image(
                "Ancient Roman theatre exhibition", category="world"
            ), {})
            network.assert_not_called()

        response_data = {
            "data": [
                {
                    "id": 123,
                    "title": "Ancient Roman theatre exhibition",
                    "image_id": "a1b2c3d4",
                    "artist_title": "Museum collection",
                    "description": "An ancient Roman theatre exhibition.",
                    "date_display": "Ancient Rome",
                    "is_public_domain": True,
                },
                {
                    "id": 456,
                    "title": "Ancient Roman theatre exhibition copyrighted",
                    "image_id": "restricted-image",
                    "is_public_domain": False,
                },
            ]
        }
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(response_data).encode("utf-8")
        with patch.object(world_pulse, "urlopen", return_value=response):
            result = world_pulse._search_art_institute_image(
                "Ancient Roman theatre exhibition", category="culture"
            )
        self.assertEqual(result["image_source"], "artic_open_access")
        self.assertIn("/a1b2c3d4/", result["image_url"])
        self.assertEqual(result["image_license_url"], "https://creativecommons.org/publicdomain/zero/1.0/")
        self.assertIn("Art Institute of Chicago", result["image_credit"])

    def test_met_catalog_is_culture_only_and_rechecks_item_public_domain_flag(self):
        import json

        class FakeResponse:
            def __init__(self, value):
                self.value = value
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc, tb):
                return False
            def read(self, limit):
                return json.dumps(self.value).encode("utf-8")

        with patch.object(world_pulse, "urlopen") as network:
            self.assertEqual(world_pulse._search_met_open_access_image(
                "Ancient Roman theatre exhibition", category="technology"
            ), {})
            network.assert_not_called()

        def fake_urlopen(request, timeout):
            if "/v1.1/search?" in request.full_url:
                return FakeResponse({"objectIDs": [123]})
            return FakeResponse({
                "objectID": 123,
                "isPublicDomain": True,
                "primaryImage": "https://images.metmuseum.org/CRDImages/aa/original/test.jpg",
                "title": "Ancient Roman theatre exhibition",
                "artistDisplayName": "Museum collection",
                "objectName": "Sculpture",
                "culture": "Roman",
                "objectURL": "https://www.metmuseum.org/art/collection/search/123",
            })

        with patch.object(world_pulse, "urlopen", side_effect=fake_urlopen):
            result = world_pulse._search_met_open_access_image(
                "Ancient Roman theatre exhibition", category="culture"
            )
        self.assertEqual(result["image_source"], "met_open_access")
        self.assertEqual(result["image_url"], "https://images.metmuseum.org/CRDImages/aa/original/test.jpg")
        self.assertEqual(result["image_license_url"], "https://creativecommons.org/publicdomain/zero/1.0/")
        self.assertEqual(result["image_provider_url"], "https://www.metmuseum.org/art/collection/search/123")

    def test_article_metadata_card_has_clear_dark_high_contrast_style(self):
        source, _filename, _uptodate = world_pulse.app.jinja_env.loader.get_source(
            world_pulse.app.jinja_env, "index.html"
        )
        metadata_marker = "{{ 'عن هذا الخبر' if lang == 'ar' else 'Story details' }}"
        marker_pos = source.index(metadata_marker)
        section_start = source.rfind("<section", 0, marker_pos)
        section_end = source.index("</section>", marker_pos) + len("</section>")
        metadata_section = source[section_start:section_end]
        self.assertIn("border border-white/10 bg-ink p-5 text-white", metadata_section)
        self.assertIn("text-rose-300", metadata_section)
        self.assertNotIn("bg-slate-50", metadata_section)

    def test_native_language_story_stays_on_native_interface_without_translation(self):
        row = {
            "slug": "native-language-fallback",
            "source_url": "https://saudigamer.com/story",
            "source_name": "Saudi Gamer",
            "source_domain": "saudigamer.com",
            "category": "gaming",
            "original_language": "ar",
            "title_ar": "عنوان الخبر من سعودي جيمر",
            "title_en": "",
            "summary_ar": "يعرض المصدر إعلاناً محدداً ويشرح سياقه والمرحلة التالية التي ذكرها الناشر.",
            "summary_en": "",
            "content_ar": VALID_AR_BODY,
            "content_en": "",
            "image_url": "",
            "image_source": "none",
            "image_credit": "",
            "image_credit_url": "",
            "image_provider_url": "",
            "image_license_url": "",
        }
        story = world_pulse._normalise_story(row, "ar")
        self.assertEqual(story["title"], "عنوان الخبر من سعودي جيمر")
        self.assertEqual(story["display_language"], "ar")
        self.assertIn("يعرض المصدر إعلاناً محدداً", story["summary"])
        self.assertTrue(world_pulse._has_useful_article_details(row))
        self.assertFalse(story["source_only"])
        self.assertTrue(world_pulse._row_allowed_on_language_site(row, "ar"))
        self.assertTrue(world_pulse._row_allowed_on_language_site(row, "en"))
        self.assertTrue(world_pulse._story_allowed_in_display_language(row, "ar"))
        self.assertFalse(world_pulse._story_allowed_in_display_language(row, "en"))
        english_view = world_pulse._normalise_story(dict(row), "en")
        self.assertEqual(english_view["display_language"], "ar")
        self.assertTrue(english_view["translation_fallback"])

    def test_old_cross_language_bookmark_redirects_to_its_original_publisher(self):
        source_url = "https://www.theverge.com/2026/10/16/example-story"
        stored = {
            "slug": "old-international-story",
            "source_url": source_url,
            "source_name": "The Verge",
            "source_domain": "theverge.com",
            "category": "technology",
            "original_language": "en",
            "title_en": "An English-only technology headline",
            "title_ar": "",
            "summary_en": "A source-language summary for the archived story.",
            "summary_ar": "",
            "content_en": "A substantive English article body for the archived story, without an Arabic translation.",
            "content_ar": "",
        }
        from unittest.mock import patch
        with patch.object(world_pulse, "current_language", return_value="ar"):
            with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
                with patch.object(world_pulse, "_db_fetch_article_by_slug", return_value=stored):
                    response = world_pulse.app.test_client().get("/article/old-international-story?lang=ar")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), source_url)

    def test_headline_only_article_stays_native_language_and_is_not_translated(self):
        row = {
            "slug": "aljazeera-headline",
            "source_url": "https://www.aljazeera.net/news/world/example",
            "source_name": "Al Jazeera",
            "source_domain": "aljazeera.net",
            "category": "politics",
            "original_language": "ar",
            "title_ar": "عنوان عربي من الجزيرة",
            "title_en": "",
            "summary_ar": "يعرض نبض نيوز العنوان ورابط الناشر فقط لهذا المصدر. افتح المصدر الأصلي لقراءة التفاصيل والسياق وآخر التحديثات.",
            "summary_en": "",
            "content_ar": "",
            "content_en": "",
            "image_url": "",
            "image_source": "none",
            "image_credit": "",
            "image_credit_url": "",
            "image_provider_url": "",
            "image_license_url": "",
        }
        story = world_pulse._normalise_story(row, "ar")
        self.assertEqual(story["title"], row["title_ar"])
        self.assertEqual(story["display_language"], "ar")
        self.assertEqual(story["content"], "")
        self.assertTrue(story["headline_only"])
        self.assertTrue(world_pulse._row_allowed_on_language_site(row, "ar"))
        self.assertTrue(world_pulse._row_allowed_on_language_site(row, "en"))
        self.assertTrue(world_pulse._story_allowed_in_display_language(row, "ar"))
        self.assertFalse(world_pulse._story_allowed_in_display_language(row, "en"))
        english_view = world_pulse._normalise_story(dict(row), "en")
        self.assertEqual(english_view["display_language"], "ar")
        self.assertTrue(english_view["headline_only"])
        self.assertEqual(english_view["content"], "")

    def test_rss_excerpt_is_displayed_as_details_when_editorial_ai_is_unavailable(self):
        excerpt = (
            "The city council approved the transit plan after a public vote. "
            "The first phase will add three bus routes, according to the council's release."
        )
        raw = world_pulse._base_article({
            "slug": "rss-details-fallback",
            "source_url": "https://example.com/transit-plan",
            "category": "world",
            "source_name": "Example News",
            "source_domain": "example.com",
            "original_title": "City council approves transit plan",
            "original_summary": excerpt,
            "original_language": "en",
            "published_at": datetime(2026, 10, 16, tzinfo=timezone.utc),
        })

        story = world_pulse._normalise_story(raw, "en")

        self.assertEqual(raw["content_en"], excerpt)
        self.assertTrue(story["content"])
        self.assertIn("three bus routes", story["content"])
        self.assertTrue(story["details_from_source_excerpt"])
        self.assertTrue(story["source_only"])
        self.assertFalse(world_pulse._has_useful_article_details(raw))

    def test_single_sentence_excerpt_is_not_silently_hidden_as_details(self):
        excerpt = "The city council approved the plan after a public vote."
        raw = world_pulse._base_article({
            "slug": "single-sentence-details",
            "source_url": "https://example.com/one-sentence",
            "category": "world",
            "source_name": "Example News",
            "source_domain": "example.com",
            "original_title": "City council approves plan",
            "original_summary": excerpt,
            "original_language": "en",
            "published_at": datetime(2026, 10, 16, tzinfo=timezone.utc),
        })

        story = world_pulse._normalise_story(raw, "en")

        self.assertTrue(story["content"])
        self.assertIn("public vote", story["content"])
        self.assertTrue(story["details_from_source_excerpt"])
        self.assertTrue(story["source_only"])
        self.assertFalse(world_pulse._has_useful_article_details(raw))


    def test_missing_photo_uses_local_topic_art_fallback(self):
        published = datetime(2026, 10, 15, tzinfo=timezone.utc)
        common = {
            "slug": "fallback-story",
            "source_url": "https://example.com/fallback-story",
            "category": "world",
            "source_name": "Example publisher",
            "source_domain": "example.com",
            "title_en": "An example international story",
            "title_ar": "خبر دولي تجريبي",
            "summary_en": "A distinct English summary from the available source excerpt.",
            "summary_ar": "ملخص عربي مستقل من المقتطف المتاح للمصدر.",
            "content_en": "",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
            "published_at": published,
        }

        english = world_pulse._normalise_story(dict(common, original_language="en"), "en")
        arabic = world_pulse._normalise_story(dict(common, original_language="ar"), "ar")

        for story in (english, arabic):
            self.assertTrue(story["image_url"].startswith("/media/editorial.svg?"))
            self.assertEqual(story["image_url"], story["image_fallback_url"])
            self.assertIn("category=world", story["image_url"])
            self.assertEqual(story["image_source"], "editorial_generated")
        self.assertIn("lang=en", english["image_url"])
        self.assertIn("lang=ar", arabic["image_url"])


    def test_long_headline_is_shortened_and_duplicate_summary_is_repaired(self):
        headline = (
            "Government announces a major new energy support plan for households as "
            "fuel prices continue rising across several regions"
        )
        row = {
            "slug": "story-long-title",
            "source_url": "https://www.cnn.com/example-story",
            "category": "world",
            "source_name": "CNN",
            "source_domain": "cnn.com",
            "original_language": "en",
            "title_en": headline,
            "title_ar": "",
            "summary_en": headline,
            "summary_ar": "",
            "content_en": "",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
            "published_at": datetime.now(timezone.utc) - timedelta(hours=1),
        }

        story = world_pulse._normalise_story(row, "en")

        self.assertLessEqual(len(story["title"]), 92)
        self.assertTrue(story["title"].endswith("…"))
        self.assertFalse(world_pulse._summary_repeats_title(headline, story["summary"]))
        self.assertIn("original publisher", story["summary"])

    def test_distinct_details_can_be_used_as_summary_when_headline_and_summary_match(self):
        headline = "Central bank announces a new interest-rate decision"
        detail = (
            "The central bank said its policy committee voted to hold the benchmark rate. "
            "Officials said the next decision will depend on incoming inflation and employment data."
        )
        row = {
            "slug": "story-summary-details",
            "source_url": "https://www.cnn.com/example-story",
            "category": "economy",
            "source_name": "CNN",
            "source_domain": "cnn.com",
            "original_language": "en",
            "title_en": headline,
            "title_ar": "",
            "summary_en": headline,
            "summary_ar": "",
            "content_en": detail,
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
            "published_at": datetime(2026, 10, 15, tzinfo=timezone.utc),
        }

        story = world_pulse._normalise_story(row, "en")

        self.assertIn("central bank said", story["summary"].casefold())
        self.assertNotEqual(story["title"], story["summary"])
        self.assertTrue(story["content"])

    def test_category_photo_query_uses_topic_anchors_and_section_terms(self):
        cases = (
            ("technology", "New laptop chip launched", "computer technology circuit board"),
            ("gaming", "New console game release", "video game console controller gaming setup"),
            ("sports", "Football final match announced", "sports stadium football basketball athletes"),
            ("science", "Telescope discovers distant planet", "science laboratory telescope microscope astronomy"),
            ("culture", "New art exhibition opens", "art museum painting sculpture cultural heritage"),
        )
        for category, title, expected_terms in cases:
            with self.subTest(category=category):
                query = world_pulse._category_image_search_query(title, "", category).casefold()
                self.assertTrue(query)
                for term in expected_terms.split():
                    self.assertIn(term, query)
                self.assertTrue(any(token in query for token in title.casefold().split() if len(token) > 2))

    def test_weak_category_photo_is_rejected_instead_of_used_as_story_image(self):
        candidate = {
            "image_url": "https://images.example.test/category.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer Name",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_title": "Gaming setup with a controller",
            "_image_relevance_evidence": "Video game hardware console controller setup for gaming",
            "_image_relevance_score": 0.31,
        }
        with patch.object(world_pulse, "_image_search_query_variants", return_value=["specific story", "short headline"]):
            with patch.object(world_pulse, "_search_any_reusable_image", side_effect=[dict(candidate), dict(candidate)]) as search:
                result = world_pulse._search_article_image_with_variants(
                    "A specific new video game network feature", "", "en", "gaming"
                )
        self.assertEqual(result, {})
        self.assertEqual(search.call_count, 2)
        self.assertTrue(search.call_args_list[1].kwargs["open_only"])

    def test_long_headline_uses_local_art_when_specific_photo_match_is_unavailable(self):
        candidate = {
            "image_url": "https://images.example.test/gaming-category.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer Name",
            "image_credit_url": "https://photos.example.test/item",
            "image_provider_url": "https://photos.example.test/item",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_title": "Gaming setup with a controller",
            "_image_relevance_evidence": "Video game hardware console controller setup for gaming",
            "_image_relevance_score": 0.31,
        }
        long_headline = (
            "Several publishers describe a new console hardware and video game launch "
            "that expands the gaming market after a major studio announcement"
        )
        with patch.object(
            world_pulse,
            "_image_search_query_variants",
            return_value=["specific story query", "short headline query"],
        ):
            with patch.object(world_pulse, "_search_any_reusable_image", side_effect=[dict(candidate), dict(candidate)]):
                result = world_pulse._search_article_image_with_variants(
                    long_headline, "", "en", "gaming"
                )

        self.assertEqual(result, {})

    def test_unrelated_portrait_does_not_match_an_oil_and_maritime_story_by_country_name_alone(self):
        unrelated = {
            "image_url": "https://images.example.test/iranian-politician.jpg",
            "image_source": "wikimedia_relevant",
            "image_credit": "Photographer",
            "image_credit_url": "https://commons.wikimedia.org/wiki/File:Portrait.jpg",
            "image_provider_url": "https://commons.wikimedia.org/wiki/File:Portrait.jpg",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_title": "Iranian politician portrait at a public event",
            "_image_relevance_evidence": "Portrait of an Iranian politician speaking to an audience",
            "_image_relevance_score": 0.95,
        }
        headline = (
            "Iranian maritime blockade threatens oil tanker shipments and energy routes "
            "through a major shipping corridor"
        )
        with patch.object(
            world_pulse,
            "_image_search_query_variants",
            return_value=["Iran oil tanker maritime blockade"],
        ):
            with patch.object(world_pulse, "_category_image_search_query", return_value=""):
                with patch.object(
                    world_pulse, "_search_any_reusable_image", return_value=unrelated
                ):
                    result = world_pulse._search_article_image_with_variants(
                        headline, "", "en", "world"
                    )

        self.assertEqual(result, {})

    def test_article_route_reuses_warm_display_pool_without_database_scan(self):
        stories = [
            {
                "slug": "story-one", "category": "technology", "title": "Short title",
                "title_en": "A verified technology report", "summary_en": "The publisher describes the reported technology update and its stated context.",
                "content_en": VALID_EN_BODY, "content": VALID_EN_BODY, "original_language": "en", "display_language": "en",
                "source_url": "https://theverge.com/technology/story-one", "source_domain": "theverge.com", "source_name": "The Verge",
            },
            {
                "slug": "story-two", "category": "technology", "title": "Related story",
                "title_en": "A related technology report", "summary_en": "The publisher describes a separate reported technology development and its context.",
                "content_en": VALID_EN_BODY, "content": VALID_EN_BODY, "original_language": "en", "display_language": "en",
                "source_url": "https://theverge.com/technology/story-two", "source_domain": "theverge.com", "source_name": "The Verge",
            },
        ]
        warm_cache = {"en": (time.monotonic(), stories)}
        with patch.object(world_pulse, "_ensure_background_scheduler"):
            with patch.object(world_pulse, "current_language", return_value="en"):
                with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", warm_cache):
                    with patch.object(world_pulse, "_db_fetch_article_by_slug", side_effect=AssertionError("warm cache should win")):
                        with patch.object(world_pulse, "render_template", return_value="article rendered"):
                            response = world_pulse.app.test_client().get("/article/story-one?lang=en")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), "article rendered")

    def test_cold_article_route_reuses_shared_display_pool_before_database_reads(self):
        stories = [
            {
                "slug": "shared-story-one", "category": "technology", "title": "Shared article",
                "title_en": "A verified technology report", "summary_en": "The publisher describes the reported technology update and its stated context.",
                "content_en": VALID_EN_BODY, "content": VALID_EN_BODY, "original_language": "en", "display_language": "en",
                "source_url": "https://theverge.com/technology/shared-one", "source_domain": "theverge.com", "source_name": "The Verge",
            },
            {
                "slug": "shared-story-two", "category": "technology", "title": "Related shared article",
                "title_en": "A related technology report", "summary_en": "The publisher describes a separate reported technology development and its context.",
                "content_en": VALID_EN_BODY, "content": VALID_EN_BODY, "original_language": "en", "display_language": "en",
                "source_url": "https://theverge.com/technology/shared-two", "source_domain": "theverge.com", "source_name": "The Verge",
            },
        ]
        with patch.object(world_pulse, "_ensure_background_scheduler"):
            with patch.object(world_pulse, "current_language", return_value="en"):
                with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
                    with patch.object(world_pulse, "_read_shared_display_cache", return_value=(stories, 3.0, False)):
                        with patch.object(
                            world_pulse, "_db_fetch_article_by_slug",
                            side_effect=AssertionError("shared display snapshot should find the article"),
                        ) as article_lookup:
                            with patch.object(
                                world_pulse, "_db_fetch_related_articles",
                                side_effect=AssertionError("shared display snapshot should supply related stories"),
                            ) as related_lookup:
                                with patch.object(world_pulse, "render_template", return_value="article rendered") as render:
                                    response = world_pulse.app.test_client().get("/article/shared-story-one?lang=en")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), "article rendered")
        self.assertEqual(render.call_args.kwargs["article"]["slug"], "shared-story-one")
        self.assertEqual(render.call_args.kwargs["related_stories"][0]["slug"], "shared-story-two")
        article_lookup.assert_not_called()
        related_lookup.assert_not_called()

    def test_source_control_cache_primes_all_known_toggles_with_one_database_query(self):
        class FakeCursor:
            def __init__(self):
                self.query = None
                self.params = None
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, query, params=None):
                self.query, self.params = query, params
            def fetchall(self):
                return [
                    ("news:world:ar:bbc.com", False),
                    ("image:openverse_licensed", False),
                ]

        class FakeConnection:
            def __init__(self):
                self.cursor_instance = FakeCursor()
                self.closed = False
            def cursor(self):
                return self.cursor_instance
            def close(self):
                self.closed = True

        old_cache = dict(world_pulse._CONTROL_CACHE)
        connection = FakeConnection()
        try:
            with world_pulse._CONTROL_CACHE_LOCK:
                world_pulse._CONTROL_CACHE.clear()
            with patch.object(world_pulse, "_ensure_schema", return_value=True):
                with patch.object(world_pulse, "_connect_db", return_value=connection) as connect:
                    self.assertTrue(world_pulse._prime_source_control_cache())
                    self.assertFalse(world_pulse._control_enabled("news:world:ar:bbc.com"))
                    self.assertFalse(world_pulse._control_enabled("image:openverse_licensed"))
                    # An unset source retains the current default-on behavior.
                    self.assertTrue(world_pulse._control_enabled("news:world:ar:france24.com"))
            connect.assert_called_once()
            self.assertIn("SELECT control_key, enabled FROM world_pulse_controls", connection.cursor_instance.query)
            self.assertTrue(connection.closed)
        finally:
            with world_pulse._CONTROL_CACHE_LOCK:
                world_pulse._CONTROL_CACHE.clear()
                world_pulse._CONTROL_CACHE.update(old_cache)

    def test_rss_batch_timeout_keeps_completed_feed_results_without_waiting_for_pending_feeds(self):
        story = {
            "slug": "stalled-feed-story",
            "source_url": "https://example.com/stalled-feed-story",
            "original_title": "A completed feed returned this headline",
            "original_summary": "A short source excerpt.",
            "original_language": "en",
            "source_domain": "example.com",
            "source_name": "Example",
            "published_at": datetime.now(timezone.utc) - timedelta(hours=1),
        }

        class FakeFuture:
            def __init__(self, result=None, is_done=False):
                self._result = result
                self._done = is_done
                self._cancelled = False
            def done(self):
                return self._done
            def result(self):
                if not self._done:
                    raise AssertionError("pending future must not be awaited")
                return self._result
            def cancel(self):
                self._cancelled = True
                return True
            def cancelled(self):
                return self._cancelled

        class FakeExecutor:
            def __init__(self, max_workers):
                self.max_workers = max_workers
                self.futures = []
                self.shutdown_args = None
            def submit(self, fn, category, lang, source_group=()):
                if category == "world" and lang == "en":
                    future = FakeFuture(("world", "en", [dict(story)]), is_done=True)
                else:
                    future = FakeFuture(is_done=False)
                self.futures.append(future)
                return future
            def shutdown(self, wait, cancel_futures):
                self.shutdown_args = (wait, cancel_futures)

        executor = FakeExecutor(max_workers=20)

        def timed_out_as_completed(futures, timeout):
            yield next(future for future in futures if future.done())
            raise TimeoutError()

        with patch.object(world_pulse, "_prime_source_control_cache", return_value=True):
            with patch.object(world_pulse, "ThreadPoolExecutor", return_value=executor):
                with patch.object(world_pulse, "as_completed", side_effect=timed_out_as_completed):
                    with patch.object(world_pulse, "_classify_story", return_value="world"):
                        with patch.object(world_pulse, "_source_domain_for_category", return_value="example.com"):
                            with patch.object(world_pulse, "_stories_are_near_duplicates", return_value=False):
                                stories = world_pulse._collect_rss_articles()

        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0]["source_url"], story["source_url"])
        self.assertEqual(executor.shutdown_args, (False, True))
        self.assertTrue(all(future.cancelled() for future in executor.futures if not future.done()))

    def test_generic_feed_section_headlines_are_rejected_but_real_headlines_pass(self):
        self.assertTrue(world_pulse._looks_like_feed_section_title("Latest Nintendo Life News", "Nintendo Life"))
        self.assertTrue(world_pulse._looks_like_feed_section_title("مستجدات التكنولوجيا", ""))
        self.assertTrue(world_pulse._looks_like_feed_section_title("New York - The Guardian", "The Guardian"))
        self.assertTrue(world_pulse._looks_like_feed_section_title(
            "Breaking News, World News and Video from Al Jazeera - Al Jazeera", "Al Jazeera"
        ))
        self.assertTrue(world_pulse._looks_like_feed_section_title(
            "آخر الأخبار العربية والدولية - الجزيرة نت", "الجزيرة نت"
        ))
        self.assertFalse(world_pulse._looks_like_feed_section_title(
            "World News and Video: Negotiators begin new ceasefire talks in Cairo", "Al Jazeera"
        ))
        self.assertFalse(
            world_pulse._looks_like_feed_section_title(
                "Nintendo announces a new console and release window", "Nintendo Life"
            )
        )
        self.assertFalse(
            world_pulse._looks_like_feed_section_title(
                "New York transit authority announces a subway plan", "The Guardian"
            )
        )

    def test_google_news_rss_parser_skips_a_section_label_but_keeps_a_real_story(self):
        from io import BytesIO

        rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Google News</title>
          <item>
            <title>Latest Nintendo Life News</title>
            <link>https://www.nintendolife.com/news</link>
            <source url="https://www.nintendolife.com/">Nintendo Life</source>
          </item>
          <item>
            <title>Breaking News, World News and Video from Nintendo Life - Nintendo Life</title>
            <link>https://www.nintendolife.com/</link>
            <source url="https://www.nintendolife.com/">Nintendo Life</source>
          </item>
          <item>
            <title>Nintendo announces a new console and release window</title>
            <link>https://www.nintendolife.com/news/new-console-window</link>
            <description>Nintendo described a new console and release window.</description>
            <source url="https://www.nintendolife.com/">Nintendo Life</source>
          </item>
        </channel></rss>"""

        with patch.object(world_pulse, "urlopen", return_value=BytesIO(rss_xml)):
            with patch.object(world_pulse, "_source_domain_for_category", return_value="nintendolife.com"):
                with patch.object(world_pulse, "_control_enabled", return_value=True):
                    with patch.object(world_pulse, "_domain_needs_license", return_value=False):
                        with patch.object(world_pulse, "_publisher_requires_license", return_value=False):
                            with patch.object(world_pulse, "_is_headline_only_domain", return_value=False):
                                category, lang, items = world_pulse._parse_any_rss(
                                    "https://news.google.com/rss/search?q=test", "gaming", "en", "Google News"
                                )

        self.assertEqual((category, lang), ("gaming", "en"))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["original_title"], "Nintendo announces a new console and release window")

    def test_display_category_skips_classifier_for_single_section_publisher(self):
        row = {
            "category": "gaming",
            "original_language": "ar",
            "source_domain": "saudigamer.com",
            "source_name": "سعودي جيمر",
            "title_ar": "عنوان خبر ألعاب",
            "summary_ar": "ملخص خبر ألعاب",
        }
        with patch.object(
            world_pulse, "_classify_story",
            side_effect=AssertionError("single-section sources should not need keyword classification"),
        ):
            self.assertEqual(world_pulse._display_category(row, "ar"), "gaming")

    def test_incomplete_cross_language_story_is_hidden_from_other_language_feed(self):
        row = {
            "slug": "incomplete-legacy-translation",
            "source_url": "https://www.theverge.com/news/legacy-story",
            "source_domain": "theverge.com",
            "source_name": "The Verge",
            "category": "technology",
            "original_language": "en",
            "title_en": "A new artificial intelligence chip is announced",
            "summary_en": "The publisher reports a new artificial intelligence chip announcement.",
            "content_en": (
                "The available English story details are retained in the permanent archive. "
                "The short report stays limited to what the publisher actually supplied."
            ),
            "title_ar": "إعلان شريحة ذكاء اصطناعي جديدة",
            "summary_ar": "ملخص عربي قصير لا يكفي لنشر ترجمة مكتملة.",
            "content_ar": "تفاصيل عربية قصيرة.",
            "is_demo": False,
        }
        with patch.object(world_pulse, "_all_live_articles", return_value=[row]):
            with patch.object(world_pulse, "_display_category", return_value="technology"):
                stories = world_pulse._build_display_stories("ar")

        self.assertEqual(stories, [])
        # This is a display filter only; the saved archive row remains available.
        self.assertEqual(row["slug"], "incomplete-legacy-translation")

    def test_display_builder_hides_legacy_section_titles_without_deleting_archive_rows(self):
        rows = [
            {
                "slug": "real-story",
                "source_url": "https://www.nintendolife.com/news/new-console-window",
                "source_domain": "nintendolife.com",
                "source_name": "Nintendo Life",
                "category": "gaming",
                "original_language": "en",
                "title_en": "Nintendo announces a new console and release window",
                "summary_en": "Nintendo shared a concrete update about the planned console release window and explained the timing in the publisher's report.",
                "content_en": "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open.",
                "is_demo": False,
            },
            {
                "slug": "old-section-label",
                "source_url": "https://www.nintendolife.com/news",
                "source_domain": "nintendolife.com",
                "source_name": "Nintendo Life",
                "category": "gaming",
                "original_language": "en",
                "title_en": "Latest Nintendo Life News",
                "is_demo": False,
            },
            {
                "slug": "old-publisher-home-title",
                "source_url": "https://www.aljazeera.com/",
                "source_domain": "aljazeera.com",
                "source_name": "Al Jazeera",
                "category": "world",
                "original_language": "en",
                "title_en": "Breaking News, World News and Video from Al Jazeera - Al Jazeera",
                "is_demo": False,
            },
        ]
        with patch.object(world_pulse, "_all_live_articles", return_value=rows):
            with patch.object(world_pulse, "_display_category", side_effect=lambda row, lang: row["category"]):
                with patch.object(world_pulse, "_row_allowed_on_language_site", return_value=True):
                    with patch.object(world_pulse, "_stories_are_near_duplicates", return_value=False):
                        with patch.object(world_pulse, "_normalise_story", side_effect=lambda row, lang: dict(row)):
                            stories = world_pulse._build_display_stories("en")

        self.assertEqual([story["slug"] for story in stories], ["real-story"])
        self.assertEqual(len(rows), 3, "legacy archive rows must be hidden, not deleted")

    def test_direct_article_route_hides_legacy_publisher_seo_titles(self):
        row = {
            "slug": "legacy-seo-title",
            "source_url": "https://www.aljazeera.com/",
            "source_domain": "aljazeera.com",
            "source_name": "Al Jazeera",
            "category": "world",
            "original_language": "en",
            "title_en": "Breaking News, World News and Video from Al Jazeera - Al Jazeera",
            "summary_en": "A publisher landing-page label mistakenly stored as a headline.",
            "content_en": "",
            "is_demo": False,
        }
        with patch.object(world_pulse, "current_language", return_value="en"):
            with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
                with patch.object(world_pulse, "_db_fetch_article_by_slug", return_value=row):
                    with patch.object(world_pulse, "_row_allowed_on_language_site", return_value=True):
                        response = world_pulse.app.test_client().get(
                            "/article/legacy-seo-title?lang=en"
                        )
        self.assertEqual(response.status_code, 404)

    def test_google_news_rss_query_is_limited_to_recent_stories(self):
        with patch.object(world_pulse, "_control_enabled", return_value=True):
            with patch.object(world_pulse, "_parse_any_rss", return_value=("world", "ar", [])) as parser:
                world_pulse._parse_feed_task("world", "ar")
        feed_url = parser.call_args.args[0]
        query = parse_qs(urlparse(feed_url).query).get("q", [""])[0]
        self.assertIn("when:7d", query)
        self.assertNotIn("site:", query)

    def test_rss_feed_does_not_search_when_no_allowlisted_sources_are_enabled(self):
        with patch.object(world_pulse, "CATEGORY_SOURCE_DOMAINS", {"world": {"ar": []}}):
            with patch.object(world_pulse, "_parse_any_rss") as parser:
                result = world_pulse._parse_feed_task("world", "ar")
        self.assertEqual(result, ("world", "ar", []))
        parser.assert_not_called()

    def test_jpl_http_error_falls_back_only_to_allowlisted_google_news_domain(self):
        from io import BytesIO

        direct_url = "https://www.jpl.nasa.gov/feeds/news/"
        rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Google News</title>
          <item>
            <title>NASA JPL announces a new Mars research mission</title>
            <link>https://www.jpl.nasa.gov/news/example-mars-mission/</link>
            <description>The Jet Propulsion Laboratory described a new Mars research mission and its scientific goals.</description>
            <source url="https://www.jpl.nasa.gov/">NASA Jet Propulsion Laboratory</source>
            <pubDate>Fri, 16 Oct 2026 08:00:00 GMT</pubDate>
          </item>
        </channel></rss>"""
        requested_urls = []

        def fake_urlopen(request, timeout):
            requested_urls.append(request.full_url)
            if request.full_url == direct_url:
                raise world_pulse.HTTPError(direct_url, 403, "Forbidden", {}, None)
            return BytesIO(rss_xml)

        self.assertEqual(
            world_pulse._source_domain_for_category("science", "en", "jpl.nasa.gov"),
            "nasa.gov",
        )
        with patch.object(world_pulse, "urlopen", side_effect=fake_urlopen):
            with patch.object(world_pulse, "_control_enabled", return_value=True):
                result = world_pulse._parse_direct_rss_feed(
                    direct_url,
                    "science",
                    "en",
                    "jpl.nasa.gov",
                    "NASA Jet Propulsion Laboratory",
                )

        self.assertEqual((result[0], result[1]), ("science", "en"))
        self.assertEqual(len(result[2]), 1)
        self.assertEqual(result[2][0]["source_domain"], "nasa.gov")
        self.assertEqual(
            result[2][0]["source_url"],
            "https://www.jpl.nasa.gov/news/example-mars-mission/",
        )
        self.assertEqual(len(requested_urls), 2)
        fallback_query = parse_qs(urlparse(requested_urls[1]).query)["q"][0]
        self.assertIn("site:jpl.nasa.gov", fallback_query)
        self.assertIn("when:3d", fallback_query)

    def test_source_language_story_with_no_rss_excerpt_gets_transparent_summary(self):
        article = world_pulse._base_article({
            "slug": "headline-only-fallback",
            "source_url": "https://example.com/story",
            "category": "world",
            "source_name": "Example News",
            "source_domain": "example.com",
            "original_title": "New policy announced",
            "original_summary": "",
            "original_language": "en",
            "published_at": datetime(2026, 10, 15, tzinfo=timezone.utc),
        })
        self.assertTrue(article["summary_en"])
        self.assertIn("did not include an excerpt", article["summary_en"])
        self.assertEqual(article["summary_ar"], "")

    def test_shared_gemini_cooldown_is_respected_across_workers(self):
        class FakeCursor:
            def __init__(self, value):
                self.value = value
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, _sql, _params=None):
                pass
            def fetchone(self):
                return self.value

        class FakeConnection:
            def __init__(self, value):
                self.value = value
                self.closed = False
            def cursor(self):
                return FakeCursor(self.value)
            def close(self):
                self.closed = True

        connection = FakeConnection((
            "rate_limited_429",
            datetime.now(timezone.utc) - timedelta(minutes=5),
        ))
        with patch.object(world_pulse, "_ensure_schema", return_value=True):
            with patch.object(world_pulse, "_connect_db", return_value=connection):
                remaining, reason = world_pulse._shared_gemini_cooldown_remaining()
        self.assertEqual(reason, "rate_limited_429")
        self.assertGreater(remaining, 0)
        self.assertTrue(connection.closed)

    def test_gemini_bad_request_errors_are_classified_for_model_failover(self):
        class BadRequest(Exception):
            code = 400

        self.assertTrue(world_pulse._is_gemini_bad_request_error(BadRequest("invalid request")))
        self.assertFalse(world_pulse._is_gemini_bad_request_error(Exception("temporary network issue")))

    def test_gemini_quota_cooldowns_are_isolated_per_account_without_exposing_keys(self):
        first_key = "secret-account-one"
        second_key = "secret-account-two"
        first_state = world_pulse._gemini_key_cooldown_state_key("gemini-flash", first_key)
        second_state = world_pulse._gemini_key_cooldown_state_key("gemini-flash", second_key)

        self.assertNotEqual(first_state, second_state)
        self.assertTrue(first_state.startswith("gemini_key_cooldown:"))
        self.assertTrue(first_state.endswith(":gemini-flash"))
        self.assertNotIn(first_key, first_state)
        self.assertNotIn(second_key, second_state)

    def test_existing_image_query_includes_stale_matches_for_rotation(self):
        class FakeCursor:
            def __init__(self):
                self.query = ""
                self.params = None
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, query, params=None):
                self.query, self.params = query, params
            def fetchall(self):
                return []

        class FakeConnection:
            def __init__(self):
                self.cursor_instance = FakeCursor()
                self.closed = False
            def cursor(self, **kwargs):
                return self.cursor_instance
            def close(self):
                self.closed = True

        connection = FakeConnection()
        with patch.object(world_pulse, "_ensure_schema", return_value=True):
            with patch.object(world_pulse, "_connect_db", return_value=connection):
                result = world_pulse._db_fetch_articles_needing_images(limit=6)
        self.assertEqual(result, [])
        self.assertIn("COALESCE(image_url, '') <> ''", connection.cursor_instance.query)
        self.assertIn("INTERVAL '1 second'", connection.cursor_instance.query)
        self.assertEqual(connection.cursor_instance.params[0], world_pulse.IMAGE_RETRY_AFTER_HOURS)
        self.assertEqual(connection.cursor_instance.params[1], world_pulse.IMAGE_RETRY_AFTER_HOURS)
        self.assertEqual(connection.cursor_instance.params[2], world_pulse.IMAGE_CACHE_MAX_AGE_SECONDS)
        self.assertEqual(connection.cursor_instance.params[3], 6)
        self.assertTrue(connection.closed)

    def test_news_is_persisted_before_image_provider_calls(self):
        raw = {
            "slug": "fresh-news-first",
            "source_url": "https://euronews.com/fresh-news-first",
            "category": "world",
            "source_name": "Euronews",
            "source_domain": "euronews.com",
            "original_title": "A newly reported development",
            "original_summary": "The agency said the programme will begin a new phase this week, after researchers reviewed the published findings and checked the submitted data. Officials said the next assessment will examine the results, identify outstanding work, and prepare a further public update. The source describes the announced steps but does not provide a final outcome or a confirmed completion date.",
            "original_language": "en",
            "published_at": datetime.now(timezone.utc) - timedelta(hours=1),
            "image_url": "",
            "image_source": "none",
            "image_checked_at": None,
        }
        translation = {
            "title_ar": "تطور جديد",
            "title_en": "A newly reported development",
            "summary_ar": "موجز موجز يوضح ما ذكره المصدر.",
            "summary_en": "A short brief describing the source report.",
            "content_ar": "تفاصيل متاحة من المصدر لا تقل عن مئة حرف لاختبار حفظ الخبر قبل الصور.",
            "content_en": "Source-supported details long enough for the test to persist the new article before image fetching.",
        }
        events = []
        image_candidate = {
            "image_url": "https://images.example.com/news.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer",
            "image_credit_url": "https://photos.example.com/item",
            "image_provider_url": "https://photos.example.com/item",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_checked_at": datetime.now(timezone.utc),
        }

        def save_news(rows):
            events.append("save")
            self.assertEqual(rows[0]["source_url"], raw["source_url"])
            self.assertEqual(rows[0]["image_url"], "")
            return True

        def enrich(rows):
            self.assertIn("save", events, "news must be stored before calling image providers")
            events.append("images")
            rows[0].update(image_candidate)

        with tempfile.TemporaryDirectory() as tmp:
            lock_path = os.path.join(tmp, "news.lock")
            with patch.dict(os.environ, {"REFRESH_LOCK_FILE": lock_path}):
                with patch.object(world_pulse, "_ensure_schema", return_value=True):
                    with patch.object(world_pulse, "_load_persisted_news_queue", return_value={"discovered_at": "", "items": []}):
                        with patch.object(world_pulse, "_save_persisted_news_queue", return_value=True):
                            with patch.object(world_pulse, "_collect_rss_articles", return_value=[dict(raw)]):
                                with patch.object(world_pulse, "_db_fetch_articles_needing_editorial", return_value=[]):
                                    with patch.object(world_pulse, "_db_fetch_all", return_value=[]):
                                        with patch.object(world_pulse, "_translate_batch", return_value={0: translation}):
                                            with patch.object(world_pulse, "_db_upsert_many", side_effect=save_news):
                                                with patch.object(world_pulse, "_enrich_article_images", side_effect=enrich):
                                                    with patch.object(world_pulse, "_avoid_repeated_news_photos"):
                                                        with patch.object(world_pulse, "_db_update_article_images", return_value=1) as image_update:
                                                            with patch.object(world_pulse, "_backfill_missing_article_images", return_value=0) as image_backfill:
                                                                world_pulse._refresh_news_job()
        self.assertEqual(events, ["save", "images"])
        image_update.assert_called_once()
        image_backfill.assert_not_called()
        stored_in_memory = world_pulse._MEMORY_ARTICLES[raw["source_url"]]
        self.assertEqual(stored_in_memory["image_url"], image_candidate["image_url"])
        self.assertEqual(world_pulse._LAST_REFRESH_STATE, "success")
        world_pulse._MEMORY_ARTICLES.pop(raw["source_url"], None)

    def test_homepage_ticker_uses_latest_story_and_does_not_require_a_today_timestamp(self):
        latest = {
            "slug": "latest-story",
            "category": "world",
            "title": "Latest stored story",
            "published_at": datetime(2026, 10, 14, tzinfo=timezone.utc),
        }
        with patch.object(world_pulse, "_maybe_start_refresh"):
            with patch.object(world_pulse, "_get_display_stories", return_value=[latest]):
                with patch.object(world_pulse, "render_template", return_value="home") as render:
                    response = world_pulse.app.test_client().get("/?lang=ar")
        self.assertEqual(response.status_code, 200)
        self.assertIs(render.call_args.kwargs["breaking_story"], latest)

    def test_image_refresh_prioritises_stories_without_persisted_images(self):
        newest_with_image = {
            "slug": "newest-with-image",
            "image_url": "https://example.com/photo.jpg",
            "published_at": datetime(2026, 10, 15, tzinfo=timezone.utc),
        }
        newest_missing = {
            "slug": "newest-missing",
            "image_url": "",
            "published_at": datetime(2026, 10, 14, tzinfo=timezone.utc),
        }
        older_missing = {
            "slug": "older-missing",
            "image_url": "",
            "published_at": datetime(2026, 10, 13, tzinfo=timezone.utc),
        }
        older_with_image = {
            "slug": "older-with-image",
            "image_url": "https://example.com/older.jpg",
            "published_at": datetime(2026, 10, 12, tzinfo=timezone.utc),
        }
        rows = world_pulse._prioritise_missing_image_rows([
            newest_with_image, older_with_image, newest_missing, older_missing,
        ])
        self.assertEqual(
            [row["slug"] for row in rows],
            ["newest-missing", "older-missing", "newest-with-image", "older-with-image"],
        )

    def test_image_refresh_rotates_past_recently_checked_missing_photos(self):
        now = datetime(2026, 10, 15, 10, 0, tzinfo=timezone.utc)
        recent_failed = {
            "slug": "recent-failed",
            "image_url": "",
            "image_checked_at": now,
            "published_at": now,
        }
        older_unchecked = {
            "slug": "older-unchecked",
            "image_url": "",
            "image_checked_at": None,
            "published_at": datetime(2026, 10, 14, tzinfo=timezone.utc),
        }
        older_failed = {
            "slug": "older-failed",
            "image_url": "",
            "image_checked_at": datetime(2026, 10, 14, 8, 0, tzinfo=timezone.utc),
            "published_at": datetime(2026, 10, 13, tzinfo=timezone.utc),
        }
        existing_photo = {
            "slug": "existing-photo",
            "image_url": "https://example.com/photo.jpg",
            "image_checked_at": None,
            "published_at": now,
        }
        rows = world_pulse._prioritise_missing_image_rows([
            recent_failed, older_failed, existing_photo, older_unchecked,
        ])
        self.assertEqual(
            [row["slug"] for row in rows],
            ["older-unchecked", "older-failed", "recent-failed", "existing-photo"],
        )

    def test_image_search_query_uses_headline_and_source_excerpt_context(self):
        query = world_pulse._image_search_query(
            "Nvidia chip launched",
            "A new semiconductor prototype for artificial intelligence data centers.",
        )
        tokens = world_pulse._image_tokens(query)
        self.assertIn("nvidia", tokens)
        self.assertIn("chip", tokens)
        self.assertIn("semiconductor", tokens)
        self.assertLessEqual(len(tokens), 6)

    def test_image_search_query_falls_back_to_title_when_source_excerpt_is_empty(self):
        query = world_pulse._image_search_query(
            "New interest rate decision by central bank",
            "",
        )
        self.assertTrue(query)
        self.assertLessEqual(len(world_pulse._image_tokens(query)), 5)

    def test_image_enrichment_deadline_preserves_previous_safe_image_and_returns(self):
        now = datetime.now(timezone.utc)
        stale_checked = now - timedelta(days=10)
        first_url = "https://example.com/image-deadline-first"
        second_url = "https://example.com/image-deadline-second"
        stored = [
            {
                "slug": "first",
                "source_url": first_url,
                "image_url": "https://images.example.com/old-first.jpg",
                "image_source": "wikimedia_relevant",
                "image_credit": "Old photographer",
                "image_credit_url": "https://commons.wikimedia.org/wiki/Old_first",
                "image_provider_url": "https://commons.wikimedia.org/wiki/Old_first",
                "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
                "image_safety_reviewed": True,
                "image_relevance_verified": True,
                "image_checked_at": stale_checked,
            },
            {
                "slug": "second",
                "source_url": second_url,
                "image_url": "https://images.example.com/old-second.jpg",
                "image_source": "openverse_licensed",
                "image_credit": "Second photographer",
                "image_credit_url": "https://photos.example.org/old-second",
                "image_provider_url": "https://photos.example.org/old-second",
                "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
                "image_safety_reviewed": True,
                "image_relevance_verified": True,
                "image_checked_at": stale_checked,
            },
        ]
        raw = [
            {"source_url": first_url, "image_url": "", "image_source": "none", "image_checked_at": None,
             "image_search_title": "First story", "original_language": "en", "category": "world"},
            {"source_url": second_url, "image_url": "", "image_source": "none", "image_checked_at": None,
             "image_search_title": "Second story", "original_language": "en", "category": "world"},
        ]

        class FakeFuture:
            def __init__(self, result=None, complete=False):
                self._result = result
                self._complete = complete
                self.cancelled = False
            def cancel(self):
                self.cancelled = True
                return True
            def result(self):
                if not self._complete:
                    raise TimeoutError("still running")
                return self._result

        class FakeExecutor:
            def __init__(self, max_workers):
                self.max_workers = max_workers
                self.futures = []
                self.shutdown_args = None
            def submit(self, _fn, item):
                if item["source_url"] == first_url:
                    f = FakeFuture({
                        "image_url": "https://images.example.com/new-first.jpg",
                        "image_source": "openverse_licensed",
                        "image_credit": "New photographer",
                        "image_credit_url": "https://photos.example.org/new-first",
                        "image_provider_url": "https://photos.example.org/new-first",
                        "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
                        "image_safety_reviewed": True,
                        "image_relevance_verified": True,
                        "image_checked_at": now,
                    }, complete=True)
                else:
                    f = FakeFuture(complete=False)
                self.futures.append(f)
                return f
            def shutdown(self, wait, cancel_futures):
                self.shutdown_args = (wait, cancel_futures)

        executor = FakeExecutor(max_workers=3)
        def complete_then_timeout(futures, timeout):
            futures = list(futures)
            yield futures[0]
            raise TimeoutError("image batch expired")

        with patch.object(world_pulse, "MAX_IMAGE_LOOKUPS_PER_REFRESH", 12):
            with patch.object(world_pulse, "_db_fetch_all", return_value=stored):
                with patch.object(world_pulse, "_control_enabled", return_value=True):
                    with patch.object(world_pulse, "_reserve_gemini_image_slots", return_value=0):
                        with patch.object(world_pulse, "ThreadPoolExecutor", return_value=executor):
                            with patch.object(world_pulse, "as_completed", side_effect=complete_then_timeout):
                                world_pulse._enrich_article_images(raw, force_refresh=True, allow_ai_generation=False)
    
        self.assertEqual(raw[0]["image_url"], "https://images.example.com/new-first.jpg")
        self.assertEqual(raw[1]["image_url"], "https://images.example.com/old-second.jpg")
        self.assertEqual(raw[1]["image_source"], "openverse_licensed")
        self.assertEqual(executor.shutdown_args, (False, True))
        self.assertTrue(executor.futures[1].cancelled)
        self.assertEqual(world_pulse._LAST_IMAGE_STATUS["found"], 1)

    def test_display_stories_cache_reuses_builder_until_invalidated(self):
        stories = [{"slug": "cached-story", "title_ar": "عنوان", "title_en": "Headline"}]
        with patch.object(world_pulse, "_build_display_stories", return_value=stories) as builder:
            with world_pulse._DISPLAY_STORIES_CACHE_LOCK:
                world_pulse._DISPLAY_STORIES_CACHE.clear()
            first = world_pulse._get_display_stories("ar")
            second = world_pulse._get_display_stories("ar")
            self.assertEqual(first, second)
            builder.assert_called_once_with("ar")
            with patch.object(world_pulse, "_refresh_display_stories_cache_async") as refresh:
                world_pulse._invalidate_db_articles_cache()
                third = world_pulse._get_display_stories("ar")
                self.assertEqual(third, first)
                refresh.assert_called_once()
            self.assertEqual(builder.call_count, 1)

    def test_second_worker_reuses_shared_normalized_display_snapshot(self):
        story = {
            "slug": "shared-display-story",
            "title": "Cached normalized headline",
            "summary": "A separate summary describing the publisher's reported technology update and its context.",
            "content": "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open.",
            "title_en": "A verified technology report",
            "summary_en": "The publisher describes a reported technology update and explains the context it supplied.",
            "content_en": "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open.",
            "original_language": "en",
            "display_language": "en",
            "source_url": "https://theverge.com/technology/shared-display-story",
            "source_domain": "theverge.com",
            "source_name": "The Verge",
            "published_at": datetime(2026, 10, 18, tzinfo=timezone.utc),
            "fetched_at": datetime(2026, 10, 18, tzinfo=timezone.utc),
        }
        world_pulse._write_shared_display_cache("en", [story])
        with patch.object(world_pulse, "_build_display_stories", side_effect=AssertionError("must reuse shared cache")) as builder:
            result = world_pulse._get_display_stories("en")
        self.assertEqual(result, [story])
        builder.assert_not_called()

    def test_expired_shared_display_snapshot_is_served_while_refresh_is_scheduled(self):
        story = {
            "slug": "stale-display-story",
            "title": "Still usable",
            "summary": "The publisher describes a reported development and explains its confirmed context.",
            "content": "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open.",
            "title_en": "Still usable",
            "summary_en": "The publisher describes a reported development and explains its confirmed context.",
            "content_en": "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open.",
            "original_language": "en",
            "display_language": "en",
            "source_url": "https://theverge.com/world/stale-display-story",
            "source_domain": "theverge.com",
            "source_name": "The Verge",
        }
        world_pulse._write_shared_display_cache("en", [story])
        world_pulse._mark_shared_display_cache_stale()
        with patch.object(world_pulse, "_refresh_display_stories_cache_async") as refresh:
            with patch.object(world_pulse, "_build_display_stories", side_effect=AssertionError("refresh must be async")):
                result = world_pulse._get_display_stories("en")
        self.assertEqual(result, [story])
        refresh.assert_called_once()

    def test_hiding_an_article_discards_shared_display_snapshot(self):
        world_pulse._write_shared_display_cache("ar", [{"slug": "hidden-story"}])
        world_pulse._clear_display_stories_cache(hard=True)
        self.assertIsNone(world_pulse._read_shared_display_cache("ar"))

    def test_parallel_cold_display_requests_share_one_build_per_language(self):
        stories = [{"slug": "shared-cold-story", "title": "Headline"}]

        def slow_build(lang):
            self.assertEqual(lang, "en")
            time.sleep(0.05)
            return stories

        with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
            with patch.object(world_pulse, "_build_display_stories", side_effect=slow_build) as builder:
                with ThreadPoolExecutor(max_workers=6) as pool:
                    results = list(pool.map(lambda _index: world_pulse._get_display_stories("en"), range(6)))

        self.assertEqual(builder.call_count, 1)
        self.assertEqual(results, [stories] * 6)

    def test_expired_display_cache_is_served_while_background_refresh_runs(self):
        old_stories = [{"slug": "old-cache-story", "title": "Previously cached"}]
        new_stories = [{"slug": "fresh-cache-story", "title": "Newly refreshed"}]
        cache = {
            "en": (
                time.monotonic() - world_pulse._DISPLAY_STORIES_CACHE_TTL_SECONDS - 1,
                old_stories,
            )
        }
        refresh_started = threading.Event()
        release_refresh = threading.Event()

        def controlled_build(lang):
            self.assertEqual(lang, "en")
            refresh_started.set()
            release_refresh.wait(timeout=3)
            return new_stories

        with world_pulse._DISPLAY_STORIES_REFRESHING_LOCK:
            world_pulse._DISPLAY_STORIES_REFRESHING.discard("en")
        with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", cache):
            with patch.object(world_pulse, "_build_display_stories", side_effect=controlled_build) as builder:
                try:
                    displayed = world_pulse._get_display_stories("en")
                    self.assertEqual(displayed, old_stories)
                    self.assertTrue(refresh_started.wait(timeout=1))
                    self.assertEqual(builder.call_count, 1)
                finally:
                    release_refresh.set()

                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    with world_pulse._DISPLAY_STORIES_CACHE_LOCK:
                        current = cache.get("en")
                    if current and current[1] == new_stories:
                        break
                    time.sleep(0.01)

                self.assertEqual(cache["en"][1], new_stories)

    def test_news_status_poll_does_not_wait_for_database_or_read_provider_toggles(self):
        with patch.object(world_pulse, "_maybe_start_refresh") as maybe_refresh:
            with patch.object(world_pulse, "_db_last_fetched_at", return_value=None) as last_fetched:
                with patch.object(world_pulse, "_probe_database", return_value={"state": "not_configured", "error_code": "", "checked_at": None}):
                    with patch.object(world_pulse, "_database_url", return_value=""):
                        with patch.object(world_pulse, "_control_enabled", return_value=True) as control_enabled:
                            with patch.object(world_pulse, "_presskit_provider_configured", return_value=False):
                                with patch.object(world_pulse, "_news_setup_issues", return_value=[]):
                                    response = world_pulse.app.test_client().get("/api/news-status")
        self.assertEqual(response.status_code, 200)
        maybe_refresh.assert_not_called()
        last_fetched.assert_called_once_with(nonblocking=True)
        control_enabled.assert_not_called()

    def test_cached_control_status_never_opens_a_database_connection(self):
        with patch.object(world_pulse, "_CONTROL_CACHE", {}):
            with patch.object(world_pulse, "_ensure_schema") as ensure_schema:
                with patch.object(world_pulse, "_connect_db") as connect:
                    self.assertTrue(world_pulse._cached_control_enabled("image:openverse_licensed", True))
                    self.assertFalse(world_pulse._cached_control_enabled("image:openverse_licensed", False))
        ensure_schema.assert_not_called()
        connect.assert_not_called()

    def test_nonblocking_last_fetched_timestamp_returns_cached_value_and_refreshes_in_background(self):
        cached = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
        with patch.object(world_pulse, "_DB_LAST_FETCHED_VALUE", cached):
            with patch.object(world_pulse, "_DB_LAST_FETCHED_CHECKED", 0.0):
                with patch.object(world_pulse, "_DB_LAST_FETCHED_REFRESHING", False):
                    with patch.object(world_pulse, "_ensure_schema") as ensure_schema:
                        with patch.object(world_pulse.threading, "Thread") as thread:
                            result = world_pulse._db_last_fetched_at(nonblocking=True)
        self.assertEqual(result, cached)
        ensure_schema.assert_not_called()
        thread.assert_called_once()
        thread.return_value.start.assert_called_once()
        self.assertTrue(thread.call_args.kwargs["daemon"])

    def test_image_provider_group_prefers_higher_relevance_over_provider_order(self):
        low_relevance = {
            "image_url": "https://images.example.com/weak-match.jpg",
            "image_source": "wikimedia_relevant",
            "_image_relevance_score": 0.18,
        }
        high_relevance = {
            "image_url": "https://images.example.com/topic-match.jpg",
            "image_source": "openverse_licensed",
            "_image_relevance_score": 0.86,
        }
        finders = (
            ("image:wikimedia_relevant", lambda: low_relevance),
            ("image:openverse_licensed", lambda: high_relevance),
        )

        with patch.object(world_pulse, "_control_enabled", return_value=True):
            result = world_pulse._search_image_provider_group("test", finders)

        self.assertEqual(result["image_url"], high_relevance["image_url"])
        self.assertEqual(result["_image_relevance_score"], 0.86)

    def test_image_provider_group_returns_first_configured_priority_match(self):
        first = {"image_url": "https://images.example.com/commons.jpg", "image_source": "wikimedia_relevant"}
        second = {"image_url": "https://images.example.com/openverse.jpg", "image_source": "openverse_licensed"}
        finders = (
            ("image:wikimedia_relevant", lambda: first),
            ("image:openverse_licensed", lambda: second),
        )
        with patch.object(world_pulse, "_control_enabled", return_value=True):
            result = world_pulse._search_image_provider_group("test", finders)
        self.assertEqual(result, first)

    def test_image_provider_group_deadline_allows_processing_headroom(self):
        self.assertEqual(
            world_pulse.IMAGE_PROVIDER_GROUP_TIMEOUT_SECONDS,
            min(
                15,
                max(
                    world_pulse.IMAGE_SEARCH_TIMEOUT_SECONDS + 5,
                    world_pulse.IMAGE_SEARCH_TIMEOUT_SECONDS * 3,
                ),
            ),
        )
        self.assertLessEqual(world_pulse.IMAGE_PROVIDER_GROUP_TIMEOUT_SECONDS, 15)

        original_as_completed = world_pulse.as_completed
        observed_timeouts = []
        candidate = {
            "image_url": "https://images.example.com/timely-result.jpg",
            "image_source": "wikimedia_relevant",
            "_image_relevance_score": 0.8,
        }

        def record_timeout(futures, timeout):
            observed_timeouts.append(timeout)
            return original_as_completed(futures, timeout=timeout)

        with patch.object(world_pulse, "_control_enabled", return_value=True):
            with patch.object(world_pulse, "as_completed", side_effect=record_timeout):
                result = world_pulse._search_image_provider_group(
                    "test", (("image:wikimedia_relevant", lambda: candidate),)
                )

        self.assertEqual(observed_timeouts, [world_pulse.IMAGE_PROVIDER_GROUP_TIMEOUT_SECONDS])
        self.assertEqual(result["image_url"], candidate["image_url"])

    def test_forced_image_refresh_does_not_reuse_a_fresh_cached_photo_when_better_match_exists(self):
        checked_at = datetime.now(timezone.utc)
        source_url = "https://www.example.com/news/image-refresh"
        stored = {
            "slug": "image-refresh-story",
            "source_url": source_url,
            "category": "technology",
            "source_name": "Example News",
            "source_domain": "example.com",
            "image_url": "https://images.example.com/old-photo.jpg",
            "image_source": "wikimedia_relevant",
            "image_credit": "Old photographer",
            "image_credit_url": "https://commons.wikimedia.org/wiki/Old_photo",
            "image_provider_url": "https://commons.wikimedia.org/wiki/Old_photo",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_safety_reviewed": True,
            "image_relevance_verified": True,
            "image_checked_at": checked_at,
            "title_en": "New satellite technology launched",
            "title_ar": "",
            "summary_en": "A brief summary of a satellite technology launch.",
            "summary_ar": "",
            "content_en": "",
            "content_ar": "",
            "original_language": "en",
            "published_at": checked_at,
            "fetched_at": checked_at,
            "read_minutes": 1,
            "is_demo": False,
        }
        raw = {
            "slug": stored["slug"],
            "source_url": source_url,
            "category": "technology",
            "source_name": "Example News",
            "source_domain": "example.com",
            "original_title": stored["title_en"],
            "original_language": "en",
            "image_search_title": stored["title_en"],
            "image_url": "",
            "image_source": "none",
            "image_checked_at": None,
        }
        new_result = {
            "image_url": "/media/catalogued/" + ("f" * 40),
            "image_source": "openverse_licensed",
            "image_credit": "New photographer",
            "image_credit_url": "https://photos.example.org/item/new-photo",
            "image_provider_url": "https://photos.example.org/item/new-photo",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_safety_reviewed": True,
            "image_relevance_verified": True,
            "image_checked_at": checked_at,
            "image_title": "New satellite technology photo",
            "_image_relevance_evidence": "New satellite technology launch communications satellite",
            "_image_relevance_score": 0.82,
        }
        with patch.object(world_pulse, "_db_fetch_all", return_value=[stored]):
            with patch.object(world_pulse, "_control_enabled", return_value=True):
                with patch.object(world_pulse, "_search_any_reusable_image", return_value=new_result):
                    with patch.object(world_pulse, "_cache_reusable_image", return_value=new_result):
                        world_pulse._enrich_article_images([raw], force_refresh=True, allow_ai_generation=False)

        self.assertEqual(raw["image_url"], new_result["image_url"])
        self.assertEqual(raw["image_credit"], "New photographer")
        self.assertEqual(raw["image_source"], "openverse_licensed")



class PersistentPendingQueueTests(unittest.TestCase):
    def test_cleanup_deduplicates_without_dropping_oldest_or_newest_pending_items(self):
        items = [
            {
                "source_url": f"https://euronews.com/pending/{index}",
                "category": "world",
                "original_language": "en",
                "source_domain": "euronews.com",
                "original_title": f"Publisher reports a new development in story {index}",
                "original_summary": (
                    "Officials said the programme will begin the next phase this week, with research teams "
                    "reviewing the published findings, checking the submitted data, and preparing further "
                    "details for public release after the scheduled assessment."
                ),
                "sequence": index,
            }
            for index in range(65)
        ]
        items.extend([
            dict(items[10]),
            {
                "source_url": "https://euronews.com/already-published",
                "category": "world",
                "original_language": "en",
            },
        ])

        cleaned = world_pulse._clean_pending_news_queue(
            items,
            {"euronews.com/already-published"},
        )

        self.assertEqual(len(cleaned), 65)
        self.assertEqual(cleaned[0]["sequence"], 0)
        self.assertEqual(cleaned[-1]["sequence"], 64)
        self.assertEqual(
            [item["sequence"] for item in cleaned],
            list(range(65)),
        )



class BoundedImageProviderSearchTests(unittest.TestCase):
    def test_culture_specialist_catalogues_run_only_after_primary_catalogues_miss(self):
        selected = {
            "image_url": "https://images.example.test/artwork.jpg",
            "image_source": "met_open_access",
            "_image_relevance_score": 0.72,
        }
        with patch.object(
            world_pulse,
            "_search_image_provider_group",
            side_effect=[{}, selected],
        ) as search_group:
            result = world_pulse._search_any_reusable_image(
                "A major art exhibition opens", "en", "culture"
            )

        self.assertEqual(result, selected)
        self.assertEqual(search_group.call_count, 2)
        primary_name, primary_finders = search_group.call_args_list[0].args
        self.assertEqual(primary_name, "open_catalogues")
        self.assertEqual(
            [key for key, _finder in primary_finders],
            ["image:openverse_licensed", "image:wikimedia_relevant", "image:loc_open_access"],
        )
        specialist_name, specialist_finders = search_group.call_args_list[1].args
        self.assertEqual(specialist_name, "specialist_catalogues")
        self.assertEqual(
            {key for key, _finder in specialist_finders},
            {
                "image:artic_open_access",
                "image:met_open_access",
                "image:cleveland_museum_open_access",
                "image:wellcome_open_access",
            },
        )

    def test_non_cultural_stories_skip_museum_catalogues(self):
        selected = {
            "image_url": "https://images.example.test/nasa.jpg",
            "image_source": "nasa_images",
            "_image_relevance_score": 0.80,
        }
        with patch.object(
            world_pulse,
            "_search_image_provider_group",
            side_effect=[{}, selected],
        ) as search_group:
            result = world_pulse._search_any_reusable_image(
                "A satellite launches into orbit", "en", "science"
            )

        self.assertEqual(result, selected)
        self.assertEqual(search_group.call_count, 2)
        self.assertEqual(search_group.call_args_list[0].args[0], "open_catalogues")
        self.assertEqual(search_group.call_args_list[1].args[0], "specialist_catalogues")
        specialist_keys = {
            key for key, _finder in search_group.call_args_list[1].args[1]
        }
        self.assertEqual(specialist_keys, {"image:wellcome_open_access"})


    def test_archive_feed_query_reserves_a_bounded_window_per_category_and_language(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = []

        with patch.object(world_pulse, "_DB_ARTICLES_CACHE", None):
            with patch.object(world_pulse, "_DB_ARTICLES_CACHE_AT", 0.0):
                # Isolate this SQL-shape test from a shared archive file left by earlier tests.
                with patch.object(world_pulse, "_read_shared_archive_cache", return_value=None):
                    with patch.object(world_pulse, "_write_shared_archive_cache"):
                        with patch.object(world_pulse, "_ensure_schema", return_value=True):
                            with patch.object(world_pulse, "_connect_db", return_value=connection):
                                with patch.object(world_pulse, "_release_db_connection"):
                                    self.assertEqual(world_pulse._db_fetch_all(), [])

        query = cursor.execute.call_args.args[0]
        self.assertIn("ROW_NUMBER() OVER", query)
        self.assertEqual(query.count("PARTITION BY category"), 2)
        self.assertEqual(query.count("category_rank <= %s"), 2)
        self.assertNotIn("LIMIT 120", query)
        self.assertIn("SELECT * FROM (", query)
        self.assertIn("UNION ALL", query)
        self.assertIn("original_language = 'ar'", query)
        self.assertIn("original_language = 'en'", query)
        self.assertIn("LOWER(source_domain) = ANY(%s)", query)
        self.assertIn("LOWER(source_name) LIKE ANY(%s)", query)
        params = cursor.execute.call_args.args[1]
        self.assertEqual(len(params), 8)
        self.assertIn("aljazeera.net", params[0])
        self.assertIn("theverge.com", params[3])
        self.assertEqual(params[6], world_pulse.ARCHIVE_ROWS_PER_CATEGORY_LANGUAGE)
        self.assertEqual(params[7], world_pulse.ARCHIVE_ROWS_PER_CATEGORY_LANGUAGE)
        self.assertNotIn("npr.org", params[0] + params[3])

    def test_archive_snapshot_cache_keeps_each_section_represented(self):
        base = datetime(2026, 10, 1, tzinfo=timezone.utc)
        rows = []
        for category in ("world", "gaming", "science"):
            for index in range(5):
                rows.append({
                    "slug": f"{category}-{index}",
                    "source_url": f"https://example.test/{category}/{index}",
                    "category": category,
                    "original_language": "en",
                    "published_at": base + timedelta(days=index),
                    "fetched_at": base + timedelta(days=index),
                })
        selected = world_pulse._bounded_archive_snapshot_rows(rows, per_category_limit=2)
        counts = {}
        for row in selected:
            counts[(row["original_language"], row["category"])] = counts.get(
                (row["original_language"], row["category"]), 0
            ) + 1

        self.assertEqual(counts, {("en", "world"): 2, ("en", "gaming"): 2, ("en", "science"): 2})
        self.assertEqual(
            {row["slug"] for row in selected},
            {f"{category}-{index}" for category in ("world", "gaming", "science") for index in (3, 4)},
        )

    def test_category_fallback_photo_is_never_queried_as_a_third_variant(self):
        candidate = {
            "image_url": "https://images.example.test/category.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer Name",
            "image_credit_url": "https://photos.example.test/item",
            "image_provider_url": "https://photos.example.test/item",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_title": "Gaming setup with a controller",
            "_image_relevance_evidence": "Video game hardware console controller setup for gaming",
            "_image_relevance_score": 0.31,
        }
        with patch.object(world_pulse, "_image_search_query_variants", return_value=["specific story", "short headline"]):
            with patch.object(world_pulse, "_search_any_reusable_image", side_effect=[dict(candidate), dict(candidate)]) as search:
                result = world_pulse._search_article_image_with_variants(
                    "New video game hardware", "", "en", "gaming"
                )

        self.assertEqual(result, {})
        self.assertEqual(search.call_count, 2)
        self.assertTrue(search.call_args_list[1].kwargs["open_only"])

    def test_partial_translation_falls_back_to_cohesive_native_article(self):
        native_body = (
            "يتناول التقرير تفاصيل الحدث وسياقه بحسب المعلومات التي نشرها المصدر. "
            "وتوضح المادة ما جرى والخطوة التالية دون إضافة معلومات غير موجودة في المصدر."
        )
        row = {
            "slug": "partial-translation",
            "source_url": "https://www.saudigamer.com/example-story/",
            "source_name": "Saudi Gamer",
            "source_domain": "saudigamer.com",
            "category": "gaming",
            "original_language": "ar",
            "title_ar": "عنوان عربي أصلي واضح عن تطور جديد في الألعاب",
            "title_en": "A partial English translation",
            "summary_ar": "يلخص هذا الموجز الحدث ويوضح أبرز ما يورده المصدر عن تفاصيل التطور الجديد.",
            "summary_en": "A generated English summary exists but the translated details are incomplete.",
            "content_ar": native_body,
            "content_en": "Only a fragment.",
            "image_url": "",
            "image_source": "none",
        }

        story = world_pulse._normalise_story(row, "en")

        self.assertEqual(story["display_language"], "ar")
        self.assertTrue(story["translation_fallback"])
        self.assertEqual(story["title"], row["title_ar"])
        self.assertEqual(story["summary"], row["summary_ar"])
        self.assertTrue(story["content"])

    def test_headline_only_article_redirects_to_original_publisher_not_thin_internal_page(self):
        row = {
            "slug": "bbc-headline-only",
            "source_url": "https://www.bbc.com/news/example-story",
            "source_name": "BBC News",
            "source_domain": "bbc.com",
            "category": "world",
            "original_language": "en",
            "title_en": "A BBC publisher headline",
            "title_ar": "",
            "summary_en": "A restricted publisher headline has no reusable article text.",
            "summary_ar": "",
            "content_en": "This is a stored but restricted body which must never appear on our internal page.",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
            "is_demo": False,
        }

        with patch.object(world_pulse, "_ensure_background_scheduler"):
            with patch.object(world_pulse, "current_language", return_value="en"):
                with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
                    with patch.object(world_pulse, "_db_fetch_article_by_slug", return_value=row):
                        with patch.object(world_pulse, "_get_display_stories", side_effect=AssertionError("cold article should not rebuild homepage")):
                            with patch.object(world_pulse, "render_template") as render:
                                response = world_pulse.app.test_client().get("/article/bbc-headline-only?lang=en")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), row["source_url"])
        render.assert_not_called()

    def test_source_only_cards_link_to_publishers_and_keep_status_ui_hidden(self):
        template_path = os.path.join(os.path.dirname(world_pulse.__file__), "templates", "index.html")
        with open(template_path, encoding="utf-8") as handle:
            template = handle.read()

        self.assertIn("story.source_url if story.source_only", template)
        self.assertIn("breaking_story.source_url if breaking_story.source_only", template)
        self.assertIn('{% if story.source_only %}target="_blank" rel="noopener noreferrer"{% endif %}', template)
        self.assertIn("article.source_url", template)
        self.assertIn('id="latest-stories"', template)
        self.assertNotIn('id="refreshNews"', template)
        self.assertNotIn('id="newsStatusText"', template)
        self.assertNotIn("Last updated", template)
        self.assertNotIn("تحديث تلقائي كل", template)


    def test_stale_catalogued_images_are_eligible_for_periodic_revalidation(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = []
        with patch.object(world_pulse, "_ensure_schema", return_value=True):
            with patch.object(world_pulse, "_connect_db", return_value=connection):
                with patch.object(world_pulse, "_release_db_connection"):
                    self.assertEqual(world_pulse._db_fetch_articles_needing_images(limit=1), [])
        sql = cursor.execute.call_args.args[0]
        self.assertNotIn("image_url NOT LIKE '/media/catalogued/", sql)
        self.assertIn("image_checked_at < NOW() - (%s * INTERVAL '1 second')", sql)
        self.assertGreaterEqual(world_pulse.IMAGE_CACHE_MAX_AGE_SECONDS, 6 * 3600)

    def test_arabic_archive_image_revalidation_uses_native_arabic_title_and_summary(self):
        row = {
            "slug": "arabic-story",
            "source_url": "https://aitnews.com/2026/10/17/example",
            "category": "technology",
            "source_name": "AIT News",
            "source_domain": "aitnews.com",
            "original_language": "ar",
            "title_ar": "عنوان عربي عن إطلاق هاتف جديد",
            "summary_ar": "تفاصيل عربية عن الهاتف ومواصفاته المعلنة.",
            "content_ar": "تفاصيل إضافية موثقة من المصدر.",
            "title_en": "New phone announced",
            "summary_en": "An English summary about the announced phone.",
            "content_en": "Additional source-supported details.",
            "image_url": "",
            "image_source": "none",
            "image_checked_at": None,
        }
        captured = []

        def capture(items, **_kwargs):
            captured.extend(dict(item) for item in items)

        with patch.object(world_pulse, "_db_fetch_articles_needing_images", return_value=[row]):
            with patch.object(world_pulse, "_enrich_article_images", side_effect=capture):
                with patch.object(world_pulse, "_db_update_article_images", return_value=1):
                    world_pulse._backfill_missing_article_images(limit=1)

        self.assertEqual(captured[0]["image_search_title"], row["title_ar"])
        self.assertEqual(captured[0]["image_search_context"], row["summary_ar"])

    def test_periodic_image_revalidation_does_not_keep_a_stale_photo_when_no_match_exists(self):
        old_image = {
            "image_url": "/media/catalogued/" + ("a" * 40),
            "image_source": "wikimedia_relevant",
            "image_credit": "Old creator",
            "image_credit_url": "https://commons.wikimedia.org/wiki/Old_file",
            "image_provider_url": "https://commons.wikimedia.org/wiki/Old_file",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_checked_at": datetime.now(timezone.utc) - timedelta(days=2),
        }
        raw = {
            "slug": "old-story",
            "source_url": "https://example.com/old-story",
            "category": "world",
            "source_name": "Example News",
            "source_domain": "example.com",
            "original_title": "A distinct verified headline about a new development",
            "original_summary": "A short factual excerpt from the original publisher.",
            "original_language": "en",
            "image_url": "",
            "image_source": "none",
            "_fallback_cached_image": old_image,
            "_revalidating_cached_image": True,
        }
        with patch.object(world_pulse, "_search_article_image_with_variants", return_value={}):
            result = world_pulse._resolve_article_image(raw)

        self.assertEqual(result["image_url"], "")
        self.assertEqual(result["image_source"], "none")


    def test_privacy_policy_covers_advertising_cookies_and_identifiers_in_both_languages(self):
        privacy = world_pulse.STATIC_PAGES["privacy"]
        arabic = " ".join(body for _heading, body in privacy["sections_ar"])
        english = " ".join(body for _heading, body in privacy["sections_en"])

        self.assertIn("Google AdSense", arabic)
        self.assertIn("عناوين IP", arabic)
        self.assertIn("إشارات الويب", arabic)
        self.assertIn("Google AdSense", english)
        self.assertIn("cookies", english.casefold())
        self.assertIn("web beacons", english)
        self.assertIn("IP addresses", english)
        self.assertIn("consent mechanism", english)

        template, _filename, _uptodate = world_pulse.app.jinja_env.loader.get_source(
            world_pulse.app.jinja_env, "index.html"
        )
        self.assertIn("policies.google.com/technologies/partner-sites", template)
        self.assertIn("adssettings.google.com", template)

    def test_ai_enriched_badge_requires_recorded_origin_not_bilingual_completeness(self):
        row = {
            "slug": "ai-quality-check",
            "source_url": "https://www.theverge.com/news/ai-quality-check",
            "source_name": "The Verge",
            "source_domain": "theverge.com",
            "category": "technology",
            "original_language": "en",
            "title_ar": "تحديث تقني جديد",
            "title_en": "A new technology update",
            "summary_ar": "يعرض المصدر تحديثاً تقنياً محدداً.",
            "summary_en": "The source describes a specific technology update.",
            "content_ar": "تفاصيل مختصرة فقط.",
            "content_en": "A short detail.",
            "image_url": "",
            "image_source": "none",
            "is_demo": False,
        }
        short_story = world_pulse._normalise_story(dict(row), "en")
        self.assertFalse(short_story["ai_enriched"])

        long_ar = VALID_AR_BODY
        long_en = VALID_EN_BODY
        complete_story = world_pulse._normalise_story(
            dict(row, content_ar=long_ar, content_en=long_en), "en"
        )
        self.assertFalse(complete_story["ai_enriched"])
        self.assertFalse(complete_story["details_from_source_excerpt"])
        recorded_ai_story = world_pulse._normalise_story(
            dict(row, content_en=long_en, content_origin_en="ai_assisted"), "en"
        )
        self.assertTrue(recorded_ai_story["ai_enriched"])

    def test_sitemaps_exclude_short_or_headline_only_article_pages(self):
        published = datetime.now(timezone.utc)
        eligible = {
            "slug": "eligible-story",
            "source_url": "https://www.theverge.com/news/eligible-story",
            "title": "A substantive technology report",
            "summary": "A separate executive summary about the reported development.",
            "content": VALID_EN_BODY,
            "display_language": "en",
            "original_language": "en",
            "published_at": published,
            "headline_only": False,
            "source_only": False,
            "is_demo": False,
        }
        thin = dict(
            eligible,
            slug="thin-story",
            source_url="https://www.theverge.com/news/thin-story",
            title="A thin item",
            content="A few words only.",
            source_only=True,
        )
        headline_only = dict(
            eligible,
            slug="headline-only-story",
            source_url="https://www.bbc.com/news/headline-only-story",
            title="Headline-only item",
            headline_only=True,
            source_only=True,
            content="",
        )
        rows = [eligible, thin, headline_only]
        with patch.object(world_pulse, "_get_display_stories", side_effect=lambda _lang: rows):
            with patch.object(world_pulse, "STATIC_PAGES", {}):
                client = world_pulse.app.test_client()
                sitemap_response = client.get("/sitemap.xml")
                news_sitemap_response = client.get("/news-sitemap.xml")

        self.assertEqual(sitemap_response.status_code, 200)
        sitemap_body = sitemap_response.get_data(as_text=True)
        self.assertIn("eligible-story", sitemap_body)
        self.assertNotIn("thin-story", sitemap_body)
        self.assertNotIn("headline-only-story", sitemap_body)
        news_body = news_sitemap_response.get_data(as_text=True)
        self.assertIn("eligible-story", news_body)
        self.assertNotIn("thin-story", news_body)
        self.assertNotIn("headline-only-story", news_body)

    def test_thin_or_headline_only_article_pages_are_not_indexed_as_full_articles(self):
        source, _filename, _uptodate = world_pulse.app.jinja_env.loader.get_source(
            world_pulse.app.jinja_env, "index.html"
        )
        self.assertIn("article.headline_only", source)
        self.assertIn("article.source_only", source)
        self.assertIn("(article.content|length < 320 or article.content.split()|length < 45)", source)
        self.assertIn('content="noindex,follow"', source)

    def test_content_audit_treats_google_news_url_as_wrapper_not_publisher(self):
        now = datetime(2026, 10, 17, tzinfo=timezone.utc)
        row = {
            "slug": "google-news-wrapper",
            "source_url": "https://news.google.com/rss/articles/example",
            "source_domain": "bbc.com",
            "source_name": "BBC News",
            "category": "politics",
            "original_language": "en",
            "title_en": "Government announces new election policy",
            "summary_en": "The government announced a new election policy today.",
            "content_en": "",
            "title_ar": "",
            "summary_ar": "",
            "content_ar": "",
            "image_url": "",
            "image_source": "",
            "image_license_url": "",
            "image_checked_at": None,
            "published_at": now,
            "is_demo": False,
        }
        issues = world_pulse._content_quality_audit_issues(row, now=now)
        self.assertNotIn("source_domain_mismatch", issues)
        self.assertNotIn("source_not_allowlisted_for_category_language", issues)

    def test_content_audit_still_flags_wrong_direct_publisher_domain(self):
        now = datetime(2026, 10, 17, tzinfo=timezone.utc)
        row = {
            "slug": "wrong-direct-host",
            "source_url": "https://example.invalid/news/story",
            "source_domain": "bbc.com",
            "source_name": "BBC News",
            "category": "politics",
            "original_language": "en",
            "title_en": "Government announces new election policy",
            "summary_en": "The government announced a new election policy today.",
            "content_en": "",
            "title_ar": "",
            "summary_ar": "",
            "content_ar": "",
            "image_url": "",
            "image_source": "",
            "image_license_url": "",
            "image_checked_at": None,
            "published_at": now,
            "is_demo": False,
        }
        issues = world_pulse._content_quality_audit_issues(row, now=now)
        self.assertIn("source_domain_mismatch", issues)


    def test_editorial_prompt_requires_original_source_supported_reports(self):
        prompt = world_pulse._build_editorial_prompt([{
            "index": 0,
            "category": "world",
            "source": "Example News",
            "source_url": "https://example.com/story",
            "headline": "Government announces a new policy",
            "rss_excerpt": "The government announced the policy on Tuesday.",
            "source_language": "en",
        }])
        self.assertIn("independent editorial synthesis", prompt)
        self.assertIn("not a line-by-line paraphrase", prompt)
        self.assertIn("45 whitespace-separated words", prompt)
        self.assertIn("65–90 words", prompt)
        self.assertIn("320 characters", prompt)
        self.assertIn("rather than padding, guessing or inventing", prompt)



    def test_rss_excerpt_uses_the_richest_content_and_detail_fields(self):
        excerpt = world_pulse._rss_excerpt_from_entry({
            "summary": "موجز قصير عن القرار.",
            "description_detail": {"value": "<p>تفاصيل موسعة حول القرار تشمل الخطوات المعلنة والجهات المعنية والآثار المتوقعة وفق النص المنشور.</p>"},
            "content": [{"value": "<p>تفاصيل إضافية عن القرار والمرحلة التالية التي أعلنتها الجهة المعنية.</p>"}],
        })
        self.assertIn("تفاصيل موسعة", excerpt)
        self.assertNotIn("<p>", excerpt)
        self.assertGreater(len(excerpt), len("موجز قصير عن القرار."))

    def test_editorial_parser_prefers_sdk_structured_payload(self):
        response = MagicMock()
        response.parsed = {
            "stories": [{
                "index": 0,
                "title_ar": "عنوان الخبر",
                "summary_ar": "يعرض التقرير تفاصيل التطور المعلن والجهات المعنية والخطوات التالية الواردة في النص.",
                "content_ar": VALID_AR_BODY,
            }]
        }
        response.text = ""
        stories = world_pulse._parse_editorial_response(response)
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0]["title_ar"], "عنوان الخبر")

    def test_native_language_editorial_can_pass_without_optional_translation(self):
        story = {
            "index": 0,
            "title_ar": "تطور جديد في المشروع",
            "summary_ar": "يعرض التقرير تفاصيل التطور المعلن والجهات المعنية والخطوات التالية الواردة في النص.",
            "content_ar": VALID_AR_BODY,
        }
        self.assertTrue(world_pulse._editorial_batch_response_complete(
            [story], 0, 1, raw_articles=[{"original_language": "ar", "original_title": "تطور جديد في المشروع"}]
        ))
        story["content_ar"] = "تفاصيل قصيرة لا تكفي لصياغة تقرير خبري مستقل."
        self.assertFalse(world_pulse._editorial_batch_response_complete(
            [story], 0, 1, raw_articles=[{"original_language": "ar", "original_title": "تطور جديد في المشروع"}]
        ))

    def test_gemini_schema_requires_all_fields_and_prompt_does_not_duplicate_schema(self):
        story_schema = world_pulse.EDITORIAL_RESPONSE_SCHEMA["properties"]["stories"]["items"]
        self.assertEqual(
            set(story_schema["required"]),
            {"index", "title_ar", "title_en", "summary_ar", "summary_en", "content_ar", "content_en"},
        )
        self.assertFalse(story_schema["additionalProperties"])
        prompt = world_pulse._build_editorial_prompt([{
            "index": 0,
            "headline": "عنوان",
            "rss_excerpt": "مقتطف",
            "source_language": "ar",
        }])
        self.assertNotIn("Return valid JSON only", prompt)
        self.assertIn("API's structured-output schema", prompt)

    def test_editorial_payload_conversion_handles_nested_sdk_objects(self):
        nested = MagicMock()
        nested.model_dump.return_value = {"title_ar": "عنوان", "content_ar": "تفاصيل"}
        converted = world_pulse._editorial_payload_to_plain({"stories": [nested]})
        self.assertEqual(converted, {"stories": [{"title_ar": "عنوان", "content_ar": "تفاصيل"}]})

    def test_groq_fallback_returns_valid_native_language_story(self):
        story = {
            "index": 0,
            "title_ar": "تطور جديد في المشروع",
            "title_en": "",
            "summary_ar": "يعرض التقرير تفاصيل التطور المعلن والجهات المعنية والخطوات التالية الواردة في النص.",
            "summary_en": "",
            "content_ar": VALID_AR_BODY,
            "content_en": "",
        }
        payload = {"choices": [{"message": {"content": json.dumps({"stories": [story]}, ensure_ascii=False)}}]}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(payload, ensure_ascii=False).encode("utf-8")

        article = {
            "category": "technology",
            "source_name": "ناشر تجريبي",
            "source_url": "https://example.test/story",
            "original_title": "تطور جديد في المشروع",
            "original_summary": "مقتطف عربي كافٍ يدعم صياغة التقرير.",
            "original_language": "ar",
        }
        with (
            patch.object(world_pulse, "GROQ_API_KEY", "test-groq-key"),
            patch.object(world_pulse, "_reserve_groq_fallback_slot", return_value=True),
            patch.object(world_pulse, "urlopen", return_value=FakeResponse()) as open_url,
        ):
            result = world_pulse._groq_editorial_fallback([article], 0, 1)

        self.assertIn(0, result)
        self.assertEqual(result[0]["title_ar"], story["title_ar"])
        self.assertEqual(result[0]["title_en"], "")
        request = open_url.call_args.args[0]
        request_body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(request_body["model"], world_pulse.GROQ_MODEL)
        self.assertTrue(request_body["response_format"]["json_schema"]["strict"])

    def test_groq_fallback_is_disabled_without_a_key(self):
        with (
            patch.object(world_pulse, "GROQ_API_KEY", ""),
            patch.object(world_pulse, "_reserve_groq_fallback_slot") as reserve,
        ):
            self.assertEqual(world_pulse._groq_editorial_fallback([], 0, 0), {})
        reserve.assert_not_called()

    def test_arabic_news_topics_are_translated_into_specific_image_search_anchors(self):
        anchors = world_pulse._english_image_anchor_query(
            "تراجع التضخم في الأسواق بعد قرار البنك المركزي بشأن أسعار الفائدة"
        ).casefold()
        self.assertIn("inflation", anchors)
        self.assertIn("markets", anchors)
        self.assertTrue("central bank" in anchors or "interest rates" in anchors)
        election_anchors = world_pulse._english_image_anchor_query("إعلان نتائج الانتخابات البرلمانية").casefold()
        self.assertIn("elections", election_anchors)

    def test_shared_archive_snapshot_serves_a_warm_worker_without_database_query(self):
        row = {
            "slug": "shared-archive-story",
            "source_url": "https://www.theverge.com/shared-archive-story",
            "source_domain": "theverge.com",
            "source_name": "The Verge",
            "category": "technology",
            "original_language": "en",
            "title_en": "A stored technology headline",
            "summary_en": "A stored summary that makes the story eligible for the current feed.",
            "content_en": "Saved detail text.",
            "published_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
            "fetched_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
            "is_demo": False,
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = os.path.join(temp_dir, "archive.json")
            with patch.object(world_pulse, "_ARCHIVE_SHARED_CACHE_PATH", cache_path):
                with patch.object(world_pulse, "_DB_ARTICLE_CACHE_TTL_SECONDS", 60):
                    with patch.object(world_pulse, "_DB_ARTICLES_CACHE", None):
                        with patch.object(world_pulse, "_DB_ARTICLES_CACHE_AT", 0.0):
                            with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
                                world_pulse._write_shared_archive_cache([row])
                                with patch.object(
                                    world_pulse, "_query_persistent_archive_rows",
                                    side_effect=AssertionError("warm shared cache must prevent a database query"),
                                ) as query:
                                    result = world_pulse._db_fetch_all()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["slug"], "shared-archive-story")
        self.assertIsInstance(result[0]["published_at"], datetime)
        query.assert_not_called()

    def test_archive_cache_merge_preserves_a_licensed_photo_and_adds_the_new_story(self):
        older = {
            "slug": "existing-ait-story",
            "source_url": "https://aitnews.com/existing-story",
            "source_domain": "aitnews.com",
            "source_name": "AIT News",
            "category": "technology",
            "original_language": "ar",
            "title_ar": "عنوان سابق",
            "summary_ar": "ملخص سابق يفي بشرط العرض",
            "content_ar": "تفاصيل الخبر السابق.",
            "title_en": "",
            "summary_en": "",
            "content_en": "",
            "image_url": "https://images.example.test/licensed.jpg",
            "image_source": "wikimedia_relevant",
            "image_credit": "Creator name",
            "image_credit_url": "https://commons.wikimedia.org/wiki/File:licensed.jpg",
            "image_provider_url": "https://commons.wikimedia.org/wiki/File:licensed.jpg",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_checked_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
            "published_at": datetime(2026, 10, 16, tzinfo=timezone.utc),
            "fetched_at": datetime(2026, 10, 16, tzinfo=timezone.utc),
            "is_demo": False,
        }
        updated_existing = {
            **older,
            "title_ar": "عنوان محرر جديد",
            "summary_ar": "ملخص مستقل جديد من مصدر مسموح.",
            "content_ar": "تفاصيل إضافية مسموح بها.",
            "image_url": "",
            "image_source": "none",
            "image_credit": "",
            "image_credit_url": "",
            "image_provider_url": "",
            "image_license_url": "",
            "fetched_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
        }
        new_story = {
            **older,
            "slug": "new-ait-story",
            "source_url": "https://aitnews.com/new-story",
            "title_ar": "خبر تقني جديد",
            "summary_ar": "ملخص جديد لخبر تقني.",
            "content_ar": "تفاصيل الخبر التقني الجديد.",
            "image_url": "",
            "image_source": "none",
            "image_credit": "",
            "image_credit_url": "",
            "image_provider_url": "",
            "image_license_url": "",
            "published_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
            "fetched_at": datetime(2026, 10, 17, tzinfo=timezone.utc),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(world_pulse, "_ARCHIVE_SHARED_CACHE_PATH", os.path.join(temp_dir, "archive.json")):
                with patch.object(world_pulse, "_ARCHIVE_SHARED_CACHE_MAX_STALE_SECONDS", 300):
                    with patch.object(world_pulse, "_DB_ARTICLES_CACHE", [older]):
                        with patch.object(world_pulse, "_DB_ARTICLES_CACHE_AT", time.monotonic()):
                            self.assertTrue(world_pulse._merge_article_rows_into_archive_cache([updated_existing, new_story]))
                            cached = [dict(row) for row in world_pulse._DB_ARTICLES_CACHE]
                            shared = world_pulse._read_shared_archive_cache(max_age_seconds=60)

        by_url = {row["source_url"]: row for row in cached}
        saved_old = by_url[older["source_url"]]
        self.assertEqual(saved_old["title_ar"], "عنوان محرر جديد")
        self.assertEqual(saved_old["image_url"], older["image_url"])
        self.assertEqual(saved_old["image_source"], "wikimedia_relevant")
        self.assertIn(new_story["source_url"], by_url)
        self.assertIsNotNone(shared)
        self.assertEqual(len(world_pulse._DISPLAY_STORIES_CACHE), 0)

    def test_image_metadata_sync_keeps_the_archive_cache_warm(self):
        source_url = "https://aitnews.com/image-sync-story"
        stored = {
            "slug": "image-sync-story",
            "source_url": source_url,
            "source_domain": "aitnews.com",
            "source_name": "AIT News",
            "category": "technology",
            "original_language": "ar",
            "title_ar": "خبر تقني",
            "summary_ar": "ملخص قصير",
            "image_url": "",
            "image_source": "none",
            "image_credit": "",
            "image_credit_url": "",
            "image_provider_url": "",
            "image_license_url": "",
            "image_checked_at": None,
            "is_demo": False,
        }
        candidate = {
            **stored,
            "image_url": "https://images.example.test/new.jpg",
            "image_source": "wikimedia_relevant",
            "image_credit": "Creator",
            "image_credit_url": "https://commons.wikimedia.org/wiki/File:new.jpg",
            "image_provider_url": "https://commons.wikimedia.org/wiki/File:new.jpg",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_safety_reviewed": True,
            "image_relevance_verified": True,
            "image_checked_at": datetime.now(timezone.utc),
        }
        cache_time = time.monotonic() - 1.0
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(world_pulse, "_ARCHIVE_SHARED_CACHE_PATH", os.path.join(temp_dir, "archive.json")):
                with patch.object(world_pulse, "_DB_ARTICLES_CACHE", [dict(stored)]):
                    with patch.object(world_pulse, "_DB_ARTICLES_CACHE_AT", cache_time):
                        with patch.object(
                            world_pulse, "_DISPLAY_STORIES_CACHE",
                            {"ar": (time.monotonic(), [{**stored, "title": "خبر تقني", "image_fallback_url": "/static/images/fallback-ar.svg"}])},
                        ):
                            world_pulse._sync_cached_image_metadata([candidate])
                            self.assertEqual(world_pulse._DB_ARTICLES_CACHE_AT, cache_time)
                            self.assertEqual(world_pulse._DB_ARTICLES_CACHE[0]["image_url"], candidate["image_url"])
                            self.assertEqual(world_pulse._DISPLAY_STORIES_CACHE["ar"][1][0]["image_url"], candidate["image_url"])
                            self.assertEqual(
                                world_pulse._DISPLAY_STORIES_CACHE["ar"][1][0]["image_credit"],
                                "Creator",
                            )




class ProductionAuditRegressionTests(unittest.TestCase):
    def test_admin_login_accepts_unicode_password_without_500(self):
        password = "نبض-Admin-كلمةسر-2026"
        with patch.dict(os.environ, {"ADMIN_PANEL_PASSWORD": password}):
            with patch.object(world_pulse, "_ensure_background_scheduler"):
                client = world_pulse.app.test_client()
                response = client.post("/admin/login", data={"password": password})

        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/monitor", response.headers.get("Location", ""))

    def test_admin_login_wrong_unicode_password_returns_regular_login_page(self):
        with patch.dict(os.environ, {"ADMIN_PANEL_PASSWORD": "كلمةسر-صحيحة"}):
            with patch.object(world_pulse, "_ensure_background_scheduler"):
                response = world_pulse.app.test_client().post(
                    "/admin/login", data={"password": "كلمةسر-خاطئة"}
                )

        self.assertEqual(response.status_code, 200)
        self.assertIn("كلمة المرور غير صحيحة", response.get_data(as_text=True))

    def test_stored_story_permalink_survives_current_ingestion_allowlist_change(self):
        now = datetime.now(timezone.utc)
        archived = {
            "slug": "legacy-publisher-story",
            "source_url": "https://retired-publisher.example/news/legacy-story",
            "source_name": "Retired Publisher",
            "source_domain": "retired-publisher.example",
            "category": "world",
            "original_language": "en",
            "title_en": "A permanent archived news story",
            "title_ar": "",
            "summary_en": "The publisher reported a concrete development and supplied the main verified facts.",
            "summary_ar": "",
            "content_en": (
                "The saved report describes the development and the details available when it was published. "
                "The brief retains the source attribution and does not add names, figures, causes, or other facts "
                "that are not supported by the stored material. Readers can follow the original publisher link "
                "for subsequent updates and any additional context."
            ),
            "content_ar": "",
            "published_at": now,
            "fetched_at": now,
            "read_minutes": 1,
            "is_demo": False,
            "is_hidden": False,
        }
        with patch.object(world_pulse, "_ensure_background_scheduler"):
            with patch.object(world_pulse, "current_language", return_value="ar"):
                with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
                    with patch.object(world_pulse, "_db_fetch_article_by_slug", return_value=archived) as lookup:
                        with patch.object(world_pulse, "_row_allowed_on_language_site", return_value=False):
                            with patch.object(world_pulse, "_display_category", return_value="world"):
                                with patch.object(world_pulse, "_db_fetch_related_articles", return_value=[]):
                                    with patch.object(world_pulse, "render_template", return_value="archive story rendered") as render:
                                        response = world_pulse.app.test_client().get(
                                            "/article/legacy-publisher-story?lang=ar"
                                        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), archived["source_url"])
        lookup.assert_called_once_with("legacy-publisher-story")
        render.assert_not_called()

    def test_saved_archive_permalink_rejects_mismatched_host_and_hidden_rows(self):
        base = {
            "source_url": "https://one-publisher.example/article/1",
            "source_domain": "one-publisher.example",
            "source_name": "One Publisher",
            "original_language": "en",
            "title_en": "A real archived headline",
            "category": "world",
            "is_demo": False,
            "is_hidden": False,
        }
        self.assertTrue(world_pulse._safe_saved_article_permalink(base))
        self.assertFalse(world_pulse._safe_saved_article_permalink(dict(
            base, source_url="https://another-site.example/article/1"
        )))
        self.assertFalse(world_pulse._safe_saved_article_permalink(dict(base, is_hidden=True)))

    def test_legacy_restricted_publishers_do_not_render_old_full_bodies(self):
        row = {
            "slug": "legacy-reuters-story",
            "source_url": "https://www.reuters.com/world/example-story",
            "source_name": "Reuters",
            "source_domain": "reuters.com",
            "category": "world",
            "original_language": "en",
            "title_en": "A Reuters headline",
            "title_ar": "عنوان رويترز",
            "summary_en": "A stored historic summary that is no longer eligible for article-text reuse.",
            "summary_ar": "ملخص محفوظ قديم لم يعد مؤهلاً لإعادة استخدام نص المقال.",
            "content_en": "Legacy body content. " * 20,
            "content_ar": "نص قديم للمقال. " * 30,
        }
        story = world_pulse._normalise_story(row, "ar")
        self.assertTrue(story["headline_only"])
        self.assertEqual(story["content"], "")
        self.assertTrue(story["source_only"])




class CataloguedImageMemoryCacheTests(unittest.TestCase):
    def _fake_connection(self, image_bytes):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (image_bytes, "image/jpeg")
        return connection

    def test_repeat_image_request_uses_bounded_memory_cache(self):
        image_id = "a" * 40
        image_bytes = b"licensed-image-bytes"
        connection = self._fake_connection(image_bytes)
        with patch.object(world_pulse, "_CATALOGUED_IMAGE_MEMORY_CACHE", OrderedDict()):
            with patch.object(world_pulse, "_CATALOGUED_IMAGE_MEMORY_CACHE_BYTES", 0):
                with patch.object(world_pulse, "_CATALOGUED_IMAGE_MEMORY_CACHE_MAX_BYTES", 1024):
                    with patch.object(world_pulse, "_ensure_schema", return_value=True):
                        with patch.object(world_pulse, "_connect_db", return_value=connection) as connect:
                            with patch.object(world_pulse, "_release_db_connection"):
                                first = world_pulse._read_catalogued_image(image_id)
                                second = world_pulse._read_catalogued_image(image_id)

        self.assertEqual(first, (image_bytes, "image/jpeg"))
        self.assertEqual(second, first)
        connect.assert_called_once()

    def test_image_memory_cache_evicts_oldest_entry_when_byte_limit_is_reached(self):
        first_id, second_id = "1" * 40, "2" * 40
        first_bytes, second_bytes = b"123456", b"abcdef"
        first_connection = self._fake_connection(first_bytes)
        second_connection = self._fake_connection(second_bytes)
        refetched_first = self._fake_connection(first_bytes)
        with patch.object(world_pulse, "_CATALOGUED_IMAGE_MEMORY_CACHE", OrderedDict()):
            with patch.object(world_pulse, "_CATALOGUED_IMAGE_MEMORY_CACHE_BYTES", 0):
                with patch.object(world_pulse, "_CATALOGUED_IMAGE_MEMORY_CACHE_MAX_BYTES", 10):
                    with patch.object(world_pulse, "_ensure_schema", return_value=True):
                        with patch.object(
                            world_pulse, "_connect_db",
                            side_effect=[first_connection, second_connection, refetched_first],
                        ) as connect:
                            with patch.object(world_pulse, "_release_db_connection"):
                                self.assertEqual(
                                    world_pulse._read_catalogued_image(first_id),
                                    (first_bytes, "image/jpeg"),
                                )
                                self.assertEqual(
                                    world_pulse._read_catalogued_image(second_id),
                                    (second_bytes, "image/jpeg"),
                                )
                                self.assertEqual(
                                    world_pulse._read_catalogued_image(first_id),
                                    (first_bytes, "image/jpeg"),
                                )

        self.assertEqual(connect.call_count, 3)
        self.assertLessEqual(world_pulse._CATALOGUED_IMAGE_MEMORY_CACHE_BYTES, 10)



    def test_unverified_legacy_photo_is_replaced_with_topic_illustration(self):
        row = {
            "slug": "legacy-photo-unverified",
            "source_url": "https://www.theverge.com/2026/10/17/legacy-photo-unverified",
            "source_name": "The Verge",
            "source_domain": "theverge.com",
            "category": "technology",
            "original_language": "en",
            "title_en": "Oil tankers face new maritime blockade near Iran",
            "summary_en": "Officials described changes to tanker routes and shipping restrictions near Iran.",
            "content_en": "Officials described changes to tanker routes and shipping restrictions near Iran. The source says that the situation could affect shipping schedules and energy markets.",
            "image_url": "https://images.example.test/irrelevant-portrait.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer Name",
            "image_credit_url": "https://openverse.org/image/example",
            "image_provider_url": "https://openverse.org/image/example",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_relevance_verified": False,
        }

        story = world_pulse._normalise_story(row, "en")

        self.assertNotEqual(story["image_url"], row["image_url"])
        self.assertTrue(story["image_url"].startswith("/media/editorial.svg?"))
        self.assertEqual(story["image_source"], "editorial_generated")

    def test_topic_verified_licensed_photo_remains_visible(self):
        row = {
            "slug": "verified-photo",
            "source_url": "https://www.theverge.com/2026/10/17/verified-photo",
            "source_name": "The Verge",
            "source_domain": "theverge.com",
            "category": "technology",
            "original_language": "en",
            "title_en": "Satellite images show a tanker route",
            "summary_en": "New satellite images show changes to a tanker route.",
            "content_en": "New satellite images show changes to a tanker route. The publisher's report describes the shipping changes and their possible impact.",
            "image_url": "https://images.example.test/tanker-route.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer Name",
            "image_credit_url": "https://openverse.org/image/tanker-route",
            "image_provider_url": "https://openverse.org/image/tanker-route",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_safety_reviewed": True,
            "image_relevance_verified": True,
        }

        story = world_pulse._normalise_story(row, "en")

        self.assertEqual(story["image_url"], row["image_url"])
        self.assertEqual(story["image_source"], "openverse_licensed")

    def test_article_route_recovers_a_permalink_derived_from_source_url(self):
        source_url = "https://www.theverge.com/2026/10/17/derived-permalink"
        slug = world_pulse._slug_for_url(source_url)
        row = {
            "slug": "",
            "source_url": source_url,
            "source_name": "The Verge",
            "source_domain": "theverge.com",
            "category": "technology",
            "original_language": "en",
            "title_en": "Satellite imagery shows a new tanker route",
            "title_ar": "",
            "summary_en": "Satellite imagery shows a change in a shipping route near an important maritime passage.",
            "summary_ar": "",
            "content_en": "Satellite imagery shows a change in a shipping route near an important maritime passage. The available source excerpt says the development may affect transit planning and shipping schedules.",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
            "image_relevance_verified": False,
            "is_demo": False,
        }

        with patch.object(world_pulse, "current_language", return_value="en"):
            with patch.object(world_pulse, "_DISPLAY_STORIES_CACHE", {}):
                with patch.object(world_pulse, "_db_fetch_article_by_slug", return_value=None):
                    with patch.object(world_pulse, "_all_live_articles", return_value=[row]):
                        with patch.object(world_pulse, "_db_fetch_related_articles", return_value=[]):
                            with patch.object(world_pulse, "render_template", return_value="article recovered"):
                                response = world_pulse.app.test_client().get(f"/article/{slug}?lang=en")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), source_url)


class AdminImageWorkflowTests(unittest.TestCase):
    def test_admin_offers_both_licensed_photo_search_and_one_click_ai_illustration(self):
        template_path = os.path.join(
            os.path.dirname(world_pulse.__file__), "templates", "admin_articles.html"
        )
        with open(template_path, encoding="utf-8") as handle:
            template = handle.read()

        self.assertIn("البحث الذكي عن صورة حقيقية مناسبة ومرخّصة", template)
        self.assertIn("ابحث تلقائيًا عن صورة مرخّصة", template)
        self.assertIn('name="action" value="retry_article_image"', template)
        self.assertIn('value="auto" selected>البحث التلقائي عن صورة حقيقية مرخّصة', template)
        self.assertIn("رفع صورة يدويًا (صورة مرخّصة أو صورة مولّدة بالذكاء الاصطناعي)", template)
        self.assertIn('name="upload_image_mode"', template)
        self.assertIn('name="ai_generated_confirmed"', template)
        self.assertIn("إنشاء صورة تلقائيًا بالذكاء الاصطناعي", template)
        self.assertIn('name="action" value="generate_ai_article_image"', template)
        self.assertIn('<option value="ai">', template)
        self.assertIn("لن تحتاج إلى كتابة وصف أو تفاصيل للصورة", template)

    def test_admin_image_search_path_explicitly_disables_image_generation(self):
        source_path = os.path.join(os.path.dirname(world_pulse.__file__), "app.py")
        with open(source_path, encoding="utf-8") as handle:
            source = handle.read()
        helper_start = source.index("def _refresh_existing_article_images_job")
        helper_end = source.index("NEWS_QUEUE_STATE_KEY", helper_start)
        helper = source[helper_start:helper_end]

        self.assertIn("_enrich_article_images(candidates, force_refresh=True, allow_ai_generation=False)", helper)
        template_path = os.path.join(
            os.path.dirname(world_pulse.__file__), "templates", "admin_articles.html"
        )
        with open(template_path, encoding="utf-8") as handle:
            template = handle.read()
        self.assertIn('name="action" value="retry_article_image"', template)


class AdSenseConsentReadinessTests(unittest.TestCase):
    def test_adsense_and_ads_txt_are_disabled_by_default(self):
        with patch.dict(os.environ, {
            "ADSENSE_ENABLED": "false",
            "ADSENSE_CONSENT_READY": "false",
            "ADSENSE_PUBLISHER_ID": "",
        }):
            settings = world_pulse._adsense_settings()
            self.assertFalse(settings["enabled"])
            response = world_pulse.app.test_client().get("/ads.txt")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_data(as_text=True),
                "google.com, pub-8286658574742244, DIRECT, f08c47fec0942fa0\n",
            )

    def test_adsense_requires_valid_publisher_id_and_confirmed_cmp_setup(self):
        environment = {
            "ADSENSE_ENABLED": "true",
            "ADSENSE_CONSENT_READY": "false",
            "ADSENSE_PUBLISHER_ID": "ca-pub-1234567890123456",
        }
        with patch.dict(os.environ, environment):
            # The consent gate must keep advertising disabled...
            self.assertFalse(world_pulse._adsense_settings()["enabled"])
            # ...but it must not hide a valid ads.txt seller declaration.
            response = world_pulse.app.test_client().get("/ads.txt")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_data(as_text=True),
                "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n",
            )

        with patch.dict(os.environ, {**environment, "ADSENSE_CONSENT_READY": "true"}):
            settings = world_pulse._adsense_settings()
            self.assertTrue(settings["enabled"])
            self.assertEqual(settings["publisher_id"], "ca-pub-1234567890123456")
            response = world_pulse.app.test_client().get("/ads.txt")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_data(as_text=True),
                "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n",
            )

    def test_ads_txt_accepts_pub_prefix_and_normalizes_ad_tag_id(self):
        with patch.dict(os.environ, {
            "ADSENSE_ENABLED": "false",
            "ADSENSE_CONSENT_READY": "false",
            "ADSENSE_PUBLISHER_ID": "pub-1234567890123456",
        }):
            response = world_pulse.app.test_client().get("/ads.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_data(as_text=True),
            "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n",
        )

    def test_ads_txt_does_not_enable_ads_or_publish_placeholder_without_real_id(self):
        with patch.dict(os.environ, {
            "ADSENSE_ENABLED": "true",
            "ADSENSE_CONSENT_READY": "true",
            "ADSENSE_PUBLISHER_ID": "replace-me",
        }):
            self.assertFalse(world_pulse._adsense_settings()["enabled"])
            response = world_pulse.app.test_client().get("/ads.txt")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.get_data(as_text=True), "")

    def test_ads_txt_is_available_while_ad_script_is_disabled(self):
        with patch.dict(os.environ, {
            "ADSENSE_ENABLED": "false",
            "ADSENSE_CONSENT_READY": "false",
            "ADSENSE_PUBLISHER_ID": "ca-pub-1234567890123456",
        }):
            self.assertFalse(world_pulse._adsense_settings()["enabled"])
            response = world_pulse.app.test_client().get("/ads.txt")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_data(as_text=True),
                "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n",
            )

    def test_template_gates_google_ads_script_on_explicit_readiness(self):
        template_path = os.path.join(
            os.path.dirname(world_pulse.__file__), "templates", "index.html"
        )
        with open(template_path, encoding="utf-8") as handle:
            template = handle.read()
        self.assertIn('name="google-adsense-account" content="{{ adsense_account_id }}"', template)
        self.assertIn("{% if adsense_account_id %}", template)
        self.assertIn("{% if adsense_enabled %}", template)
        self.assertIn(
            "pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={{ adsense_account_id }}",
            template,
        )
        self.assertNotIn("adsbygoogle.js?client={{ adsense_account_id }}", template.split("{% if adsense_enabled %}", 1)[0])



    def test_related_article_pool_is_cached_and_excludes_clicked_slug_per_request(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [
            {"slug": "story-a", "category": "world", "original_language": "en"},
            {"slug": "story-b", "category": "world", "original_language": "en"},
            {"slug": "story-c", "category": "world", "original_language": "en"},
        ]
        world_pulse._clear_related_article_cache()

        with patch.object(world_pulse, "_ensure_schema", return_value=True):
            with patch.object(world_pulse, "_connect_db", return_value=connection) as connect:
                with patch.object(world_pulse, "_release_db_connection"):
                    first = world_pulse._db_fetch_related_articles("world", "en", "story-a", limit=12)
                    second = world_pulse._db_fetch_related_articles("world", "en", "story-b", limit=12)

        self.assertEqual([row["slug"] for row in first], ["story-b", "story-c"])
        self.assertEqual([row["slug"] for row in second], ["story-a", "story-c"])
        connect.assert_called_once()
        self.assertNotIn("slug <>", cursor.execute.call_args.args[0])
        world_pulse._clear_related_article_cache()


    def test_article_permalink_resolves_legacy_url_hash_when_stored_slug_differs(self):
        from unittest.mock import MagicMock
        import hashlib

        source_url = "https://example.test/archive/story"
        requested_slug = "story-" + hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:18]
        archived = {
            "slug": "legacy-publisher-slug",
            "source_url": source_url,
            "category": "world",
            "source_name": "Example News",
            "source_domain": "example.test",
            "original_language": "en",
            "title_en": "A saved headline",
            "title_ar": "",
            "summary_en": "A distinct saved summary.",
            "summary_ar": "",
            "content_en": "Saved details about this story are available in the persistent archive.",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
            "image_license_url": "",
            "published_at": None,
            "fetched_at": None,
            "read_minutes": 1,
            "source_only": False,
        }
        with patch.object(world_pulse, "_ensure_background_scheduler"):
            with patch.object(world_pulse, "current_language", return_value="en"):
                with patch.object(
                    world_pulse, "_DISPLAY_STORIES_CACHE",
                    {"en": (world_pulse.time.monotonic(), [archived])},
                ):
                    with patch.object(world_pulse, "render_template", return_value="article rendered") as render:
                        response = world_pulse.app.test_client().get(
                            f"/article/{requested_slug}?lang=en"
                        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), source_url)

    def test_database_permalink_lookup_recovers_url_hash_alias_from_full_persistent_archive(self):
        import hashlib

        source_url = "https://example.test/archive/old-story"
        requested_slug = "story-" + hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:18]
        archived = {
            "slug": "previous-slug-value",
            "source_url": source_url,
            "category": "world",
            "source_name": "Example News",
            "source_domain": "example.test",
            "image_url": "",
            "image_source": "none",
            "image_credit": "",
            "image_credit_url": "",
            "image_provider_url": "",
            "image_license_url": "",
            "image_checked_at": None,
            "image_relevance_verified": False,
            "title_ar": "",
            "title_en": "An archived headline",
            "summary_ar": "",
            "summary_en": "A saved summary.",
            "content_ar": "",
            "content_en": "Saved story details from the persistent archive.",
            "published_at": None,
            "fetched_at": None,
            "read_minutes": 1,
            "original_language": "en",
            "is_demo": False,
        }

        class FakeCursor:
            def __init__(self):
                self.one = None
                self.many = []
                self.calls = []
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def execute(self, query, params=None):
                self.calls.append((query, params))
                if "SELECT slug, source_url" in query:
                    self.many = [{"slug": archived["slug"], "source_url": source_url}]
                    self.one = None
                elif "WHERE source_url = %s" in query:
                    self.one = dict(archived)
                    self.many = []
                elif "WHERE slug = %s" in query:
                    self.one = None
                    self.many = []
                else:
                    raise AssertionError("Unexpected archive lookup query")
            def fetchone(self):
                return self.one
            def fetchall(self):
                return self.many

        class FakeConnection:
            def __init__(self):
                self.fake_cursor = FakeCursor()
            def cursor(self, **_kwargs):
                return self.fake_cursor

        connection = FakeConnection()
        with patch.object(world_pulse, "_ensure_schema", return_value=True):
            with patch.object(world_pulse, "_connect_db", return_value=connection):
                with patch.object(world_pulse, "_release_db_connection") as release:
                    result = world_pulse._db_fetch_article_by_slug(requested_slug)

        self.assertEqual(result["source_url"], source_url)
        self.assertEqual(result["slug"], "previous-slug-value")
        self.assertEqual(len(connection.fake_cursor.calls), 3)
        release.assert_called_once_with(connection)

    def test_favicon_ico_uses_existing_svg_instead_of_returning_404(self):
        response = world_pulse.app.test_client().get("/favicon.ico")
        self.assertEqual(response.status_code, 200)
        self.assertIn("<svg", response.get_data(as_text=True)[:300])

if __name__ == "__main__":
    unittest.main()
