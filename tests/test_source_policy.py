import json
import os
import tempfile
import unittest
from unittest.mock import patch

import app as world_pulse


VALID_AR_BODY = "توضح المادة المنشورة أن التطور المعلن يرتبط بخطوة محددة يعمل عليها الفريق المعني، وتشرح المعلومات المتاحة الهدف المباشر من هذه الخطوة وما الذي سيجري في المرحلة التالية. ويعرض التقرير الوقائع التي ذكرها الناشر، ويفصل بين ما تم تأكيده وما لا يزال قيد الدراسة، من دون إضافة تواريخ أو أرقام أو تصريحات لم يوردها المصدر. كما يبيّن السياق الذي قدمته الجهة المعنية، والجهات المذكورة في الخبر، وطبيعة الإجراءات التي جرى الإعلان عنها. وتشير المادة إلى أن تفاصيل إضافية قد تصدر بعد استكمال المراجعة المحددة، لكنها لا تقدم موعداً نهائياً أو نتيجة لم تعلن بعد. لذلك يقتصر هذا العرض على المعلومات الواردة في النص الأصلي، ويوضح حدود ما تسمح به البيانات المتاحة للقارئ، ويشرح النقاط المؤكدة بصورة مرتبة ومباشرة دون أن ينسب إلى المصدر معلومات لم يذكرها."
VALID_EN_BODY = "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open."


class SourcePolicyTests(unittest.TestCase):
    def setUp(self):
        self._display_cache_temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._display_cache_temp.cleanup)
        cache_path = os.path.join(self._display_cache_temp.name, "display-cache.json")
        patcher = patch.object(world_pulse, "_DISPLAY_SHARED_CACHE_PATH", cache_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        with world_pulse._DISPLAY_STORIES_CACHE_LOCK:
            world_pulse._DISPLAY_STORIES_CACHE.clear()

    def test_rss_freshness_window_rejects_stale_and_implausibly_future_items(self):
        from datetime import datetime, timedelta, timezone

        now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(world_pulse._rss_publication_is_fresh(now - timedelta(hours=24), now=now))
        self.assertTrue(world_pulse._rss_publication_is_fresh(None, now=now))
        self.assertFalse(world_pulse._rss_publication_is_fresh(now - timedelta(hours=73), now=now))
        self.assertFalse(world_pulse._rss_publication_is_fresh(now + timedelta(hours=13), now=now))
        self.assertEqual(world_pulse.RSS_MAX_AGE_HOURS, 72)

    def test_rss_queue_rejects_thin_and_headline_only_items(self):
        base = {
            "source_domain": "example.com",
            "original_language": "en",
            "original_title": "Agency confirms next phase of the research programme",
        }
        self.assertFalse(world_pulse._rss_candidate_is_queueable(dict(base, original_summary="")))
        self.assertFalse(world_pulse._rss_candidate_is_queueable(dict(
            base,
            headline_only=True,
            original_summary="Officials announced the programme and linked to the source report.",
        )))
        self.assertFalse(world_pulse._rss_candidate_is_queueable(dict(
            base,
            original_summary="A brief update was announced.",
        )))

        detailed_excerpt = (
            "Officials said the agency will begin the next phase of the programme this week, "
            "with research teams reviewing the published findings, checking the submitted data, "
            "and preparing further details for public release after the scheduled assessment."
        )
        self.assertTrue(world_pulse._rss_candidate_is_queueable(dict(
            base,
            original_summary=detailed_excerpt,
        )))

    def test_rss_queue_candidates_are_ranked_globally_by_newest_publication_time(self):
        from datetime import datetime, timedelta, timezone

        now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        candidates = [
            {"category": "politics", "original_language": "ar", "published_at": now - timedelta(hours=30)},
            {"category": "technology", "original_language": "en", "published_at": now - timedelta(minutes=8)},
            {"category": "sports", "original_language": "ar", "published_at": now - timedelta(hours=2)},
        ]
        ranked = sorted(candidates, key=world_pulse._rss_candidate_sort_key, reverse=True)
        self.assertEqual([item["category"] for item in ranked], ["technology", "sports", "politics"])
        self.assertEqual(world_pulse.MAX_RSS_CANDIDATES, 96)

    def test_persisted_news_queue_prunes_unpublishable_legacy_items(self):
        valid = {
            "source_url": "https://euronews.com/story-valid",
            "source_domain": "euronews.com",
            "category": "world",
            "original_language": "en",
            "original_title": "Agency announces the next research phase",
            "original_summary": (
                "Officials said the agency will begin the next phase of the programme this week, "
                "with research teams reviewing the published findings, checking the submitted data, "
                "and preparing further details for public release after the scheduled assessment."
            ),
        }
        thin = {
            "source_url": "https://euronews.com/story-thin",
            "source_domain": "euronews.com",
            "category": "world",
            "original_language": "en",
            "original_title": "Short update announced",
            "original_summary": "A brief update was announced.",
        }
        headline_only = dict(
            valid,
            source_url="https://euronews.com/story-headline-only",
            headline_only=True,
        )
        duplicate = dict(valid, source_url="https://euronews.com/story-known")
        cleaned = world_pulse._clean_pending_news_queue(
            [thin, headline_only, duplicate, valid],
            {world_pulse._canonical_story_url(duplicate["source_url"])},
        )
        self.assertEqual([item["source_url"] for item in cleaned], [valid["source_url"]])

    def test_public_article_body_gate_requires_distinct_native_language_detail(self):
        self.assertTrue(world_pulse._editorial_body_is_substantive(VALID_AR_BODY, "ar"))
        self.assertTrue(world_pulse._editorial_body_is_substantive(VALID_EN_BODY, "en"))
        self.assertFalse(world_pulse._editorial_body_is_substantive("تفاصيل قصيرة عن الخبر.", "ar"))
        self.assertFalse(world_pulse._editorial_body_is_substantive("repeated " * 100, "en"))
        self.assertFalse(world_pulse._editorial_body_is_substantive(VALID_EN_BODY, "ar"))

    def test_category_publisher_allowlist_accepts_subdomains(self):
        self.assertEqual(
            world_pulse._source_domain_for_category("technology", "en", "www.theverge.com"),
            "theverge.com",
        )
        self.assertEqual(
            world_pulse._source_domain_for_category("technology", "en", "news.unknown.test"),
            "",
        )

    def test_shared_display_cache_filters_foreign_source_language_rows(self):
        arabic_story = {
            "slug": "arabic-cache-story",
            "source_url": "https://aitnews.com/story",
            "source_name": "AIT News",
            "source_domain": "aitnews.com",
            "category": "technology",
            "original_language": "ar",
            "title_ar": "تطور تقني جديد في المنطقة",
            "summary_ar": "يعرض المصدر تفاصيل التطور التقني الجديد للمستخدمين ويشرح السياق المتاح.",
            "content_ar": VALID_AR_BODY,
        }
        english_story = {
            "slug": "english-cache-story",
            "source_url": "https://www.theverge.com/story",
            "source_name": "The Verge",
            "source_domain": "theverge.com",
            "category": "technology",
            "original_language": "en",
            "title_en": "A new technology update is announced",
            "summary_en": "The publisher describes a specific update to its technology product and the context supplied.",
            "content_en": VALID_EN_BODY,
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "display-cache.json")
            with open(cache_path, "w", encoding="utf-8") as handle:
                json.dump({
                    "languages": {
                        "ar": {
                            "cached_at": world_pulse.time.time(),
                            "stale": False,
                            "stories": [arabic_story, english_story],
                        }
                    }
                }, handle, ensure_ascii=False)
            with patch.object(world_pulse, "_DISPLAY_SHARED_CACHE_PATH", cache_path):
                cached = world_pulse._read_shared_display_cache("ar")

        self.assertIsNotNone(cached)
        stories, _age, stale = cached
        self.assertEqual([row["slug"] for row in stories], ["arabic-cache-story"])
        self.assertTrue(stale)

    def test_arabic_and_english_feeds_are_source_language_separated(self):
        arabic_story = {
            "category": "technology",
            "original_language": "ar",
            "source_domain": "aitnews.com",
            "source_name": "AIT News",
            "title_ar": "عنوان تقني",
            "title_en": "",
            "summary_ar": "موجز المصدر",
            "summary_en": "",
            "content_ar": "تفاصيل موثقة للخبر باللغة العربية تتضمن سياقاً إضافياً من المقتطف المتاح دون إضافة معلومات غير مؤكدة.",
            "content_en": "",
        }
        # The curated publisher allowlist validates source/category policy, while
        # public display policy separately limits each interface to its source language.
        self.assertTrue(world_pulse._row_allowed_on_language_site(arabic_story, "ar"))
        self.assertTrue(world_pulse._row_allowed_on_language_site(arabic_story, "en"))
        self.assertTrue(world_pulse._story_allowed_in_display_language(arabic_story, "ar"))
        self.assertFalse(world_pulse._story_allowed_in_display_language(arabic_story, "en"))

        english_story = {
            "category": "technology",
            "original_language": "en",
            "source_domain": "theverge.com",
            "source_name": "The Verge",
            "title_en": "New technology update",
            "summary_en": "The company reported a specific update to its technology product.",
            "content_en": (
                "The source says the company reported a concrete technology update. "
                "The available report gives the basic development and its stated context, "
                "without adding unverified dates, figures, or claims."
            ),
            "title_ar": "",
            "summary_ar": "",
            "content_ar": "",
        }
        self.assertTrue(world_pulse._row_allowed_on_language_site(english_story, "en"))
        self.assertTrue(world_pulse._row_allowed_on_language_site(english_story, "ar"))
        self.assertTrue(world_pulse._story_allowed_in_display_language(english_story, "en"))
        self.assertFalse(world_pulse._story_allowed_in_display_language(english_story, "ar"))

        # A verified translation is kept in the archive, but it does not move a
        # foreign-language source into the other language's public feed.
        translated_arabic = dict(
            arabic_story,
            title_en="New technology update",
            summary_en="The company reported a specific update to its technology product.",
            content_en=(
                "The source says the company reported a concrete technology update. "
                "The available report gives the basic development and its stated context, "
                "without adding unverified dates, figures, claims, or unsupported background."
            ),
        )
        self.assertFalse(world_pulse._story_allowed_in_display_language(translated_arabic, "en"))

        headline_only = dict(
            english_story,
            category="world",
            source_domain="bbc.com",
            title_en="International report",
            title_ar="تقرير دولي",
            summary_ar="لا يتوفر نص مرخّص لإعادة النشر.",
            content_ar="",
        )
        self.assertTrue(world_pulse._story_allowed_in_display_language(headline_only, "en"))
        self.assertFalse(world_pulse._story_allowed_in_display_language(headline_only, "ar"))

        unapproved = dict(arabic_story, source_domain="unknown.example")
        self.assertFalse(world_pulse._row_allowed_on_language_site(unapproved, "ar"))
        self.assertFalse(world_pulse._row_allowed_on_language_site(unapproved, "en"))


    def test_display_pools_contain_only_their_source_language(self):
        arabic_body = VALID_AR_BODY
        english_body = VALID_EN_BODY
        rows = [
            {
                "slug": "ar-translated", "source_url": "https://aitnews.com/story-a",
                "source_name": "AIT News", "source_domain": "aitnews.com",
                "category": "technology", "original_language": "ar",
                "title_ar": "أداة تقنية تطلق مزايا جديدة للمستخدمين",
                "summary_ar": "يوضح المصدر أبرز المزايا الجديدة التي أطلقتها الأداة التقنية.",
                "content_ar": arabic_body,
                "title_en": "Technology tool launches new user features",
                "summary_en": "The report describes new features introduced by a technology tool.",
                "content_en": english_body,
            },
            {
                "slug": "ar-only", "source_url": "https://saudigamer.com/story-b",
                "source_name": "Saudi Gamer", "source_domain": "saudigamer.com",
                "category": "gaming", "original_language": "ar",
                "title_ar": "تفاصيل لعبة جديدة من سعودي جيمر",
                "summary_ar": "يتناول الخبر إعلاناً جديداً في عالم الألعاب ويشرح التحديث وسياقه وما ذكره الناشر.",
                "content_ar": arabic_body,
                "title_en": "", "summary_en": "", "content_en": "",
            },
            {
                "slug": "en-translated", "source_url": "https://www.theverge.com/story-c",
                "source_name": "The Verge", "source_domain": "theverge.com",
                "category": "technology", "original_language": "en",
                "title_en": "A global platform announces a system update",
                "summary_en": "The report describes a new system update announced by a global platform.",
                "content_en": english_body,
                "title_ar": "منصة عالمية تعلن تحديثاً جديداً للنظام",
                "summary_ar": "يعرض التقرير تفاصيل تحديث النظام الذي أعلنت عنه المنصة العالمية.",
                "content_ar": arabic_body,
            },
            {
                "slug": "en-only", "source_url": "https://www.ign.com/story-d",
                "source_name": "IGN", "source_domain": "ign.com",
                "category": "gaming", "original_language": "en",
                "title_en": "A new game update is announced",
                "summary_en": "The publisher shared details of an upcoming game update.",
                "content_en": english_body,
                "title_ar": "", "summary_ar": "", "content_ar": "",
            },
            {
                "slug": "bbc-headline", "source_url": "https://www.bbc.com/news/story-e",
                "source_name": "BBC News", "source_domain": "bbc.com",
                "category": "world", "original_language": "en",
                "title_en": "International report from the BBC",
                "summary_en": "Publisher headline and source link only.",
                "content_en": "",
                "title_ar": "تقرير دولي من بي بي سي",
                "summary_ar": "عنوان ورابط المصدر فقط.",
                "content_ar": "",
            },
        ]

        with patch.object(world_pulse, "_all_live_articles", return_value=rows):
            with patch.object(world_pulse, "_display_category", side_effect=lambda row, lang: row["category"]):
                arabic = world_pulse._build_display_stories("ar")
                english = world_pulse._build_display_stories("en")

        arabic_slugs = {story["slug"] for story in arabic}
        english_slugs = {story["slug"] for story in english}
        self.assertEqual(arabic_slugs, {"ar-translated", "ar-only"})
        self.assertEqual(english_slugs, {"en-translated", "en-only"})
        self.assertTrue(all(story["original_language"] == "ar" for story in arabic))
        self.assertTrue(all(story["display_language"] == "ar" for story in arabic))
        self.assertTrue(all(story["original_language"] == "en" for story in english))
        self.assertTrue(all(story["display_language"] == "en" for story in english))


    def test_requested_editorial_priorities_are_allowlisted_by_section_and_language(self):
        for (category, lang), domains in world_pulse.PRIORITY_SOURCE_DOMAINS.items():
            for domain in domains:
                self.assertEqual(
                    world_pulse._source_domain_for_category(category, lang, domain),
                    domain,
                    (category, lang, domain),
                )
        self.assertIn("aljazeera.net", world_pulse.PRIORITY_SOURCE_DOMAINS[("politics", "ar")])
        self.assertIn("reuters.com", world_pulse.PRIORITY_SOURCE_DOMAINS[("politics", "en")])
        self.assertIn("aitnews.com", world_pulse.PRIORITY_SOURCE_DOMAINS[("technology", "ar")])
        self.assertIn("theverge.com", world_pulse.PRIORITY_SOURCE_DOMAINS[("technology", "en")])
        self.assertIn("saudigamer.com", world_pulse.PRIORITY_SOURCE_DOMAINS[("gaming", "ar")])
        self.assertIn("ign.com", world_pulse.PRIORITY_SOURCE_DOMAINS[("gaming", "en")])

    def test_saudi_gamer_is_in_the_arabic_gaming_source_catalog(self):
        self.assertEqual(
            world_pulse._source_domain_for_category("gaming", "ar", "www.saudigamer.com"),
            "saudigamer.com",
        )

    def test_bbc_al_jazeera_and_cnn_catalog_policies(self):
        self.assertEqual(world_pulse._source_domain_for_category("politics", "ar", "www.aljazeera.net"), "aljazeera.net")
        self.assertEqual(world_pulse._source_domain_for_category("world", "ar", "www.france24.com"), "france24.com")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "www.bbc.com"), "bbc.com")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "edition.cnn.com"), "cnn.com")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "www.aljazeera.com"), "")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "www.bbc.co.uk"), "")
        self.assertTrue(world_pulse._is_headline_only_domain("www.bbc.com"))
        self.assertTrue(world_pulse._is_headline_only_domain("aljazeera.com"))
        self.assertFalse(world_pulse._is_headline_only_domain("cnn.com"))

    def test_headline_only_sources_do_not_copy_rss_text_or_generate_ai_article(self):
        row = {
            "slug": "bbc-headline",
            "source_url": "https://www.bbc.com/news/world-example",
            "category": "world",
            "source_domain": "www.bbc.com",
            "source_name": "BBC News",
            "original_language": "en",
            "title_en": "A verified BBC headline",
            "title_ar": "",
            "summary_en": "Publisher headline and source link only.",
            "summary_ar": "",
            "content_en": "This full text must not be displayed on the site.",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
        }
        story = world_pulse._normalise_story(row, "en")
        self.assertTrue(story["headline_only"])
        self.assertTrue(story["source_only"])
        self.assertEqual(story["content"], "")
        self.assertIn("Publisher headline only", story["summary"])
    def test_major_publishers_are_configured_with_safe_rights_modes(self):
        self.assertEqual(world_pulse._source_domain_for_category("politics", "ar", "www.aljazeera.net"), "aljazeera.net")
        self.assertEqual(world_pulse._source_domain_for_category("world", "ar", "www.france24.com"), "france24.com")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "www.bbc.com"), "bbc.com")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "edition.cnn.com"), "cnn.com")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "www.aljazeera.com"), "")
        self.assertEqual(world_pulse._source_domain_for_category("world", "en", "www.bbc.co.uk"), "")
        self.assertTrue(world_pulse._is_headline_only_domain("www.bbc.com"))
        self.assertTrue(world_pulse._is_headline_only_domain("aljazeera.com"))
        self.assertFalse(world_pulse._is_headline_only_domain("cnn.com"))

    def test_headline_only_story_suppresses_body_and_uses_source_notice(self):
        row = {
            "slug": "publisher-headline",
            "source_url": "https://www.bbc.com/news/example",
            "category": "world",
            "source_domain": "www.bbc.com",
            "source_name": "BBC News",
            "original_language": "en",
            "title_en": "Publisher headline",
            "title_ar": "",
            "summary_en": "Old description",
            "summary_ar": "",
            "content_en": "Stored body text",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
        }
        story = world_pulse._normalise_story(row, "en")
        self.assertTrue(story["headline_only"])
        self.assertTrue(story["source_only"])
        self.assertEqual(story["content"], "")
        self.assertIn("Publisher headline only", story["summary"])

    def test_missing_images_use_topic_specific_local_editorial_art(self):
        base = {
            "slug": "story-fallback",
            "source_url": "https://example.test/story",
            "category": "science",
            "title_ar": "إطلاق مهمة القمر",
            "title_en": "Lunar mission launch",
            "summary_ar": "",
            "summary_en": "",
            "content_ar": "",
            "content_en": "",
            "original_language": "ar",
            "image_url": "",
            "image_source": "none",
        }
        arabic = world_pulse._normalise_story(dict(base), "ar")
        english = world_pulse._normalise_story(dict(base, original_language="en"), "en")
        for story in (arabic, english):
            self.assertTrue(story["image_url"].startswith("/media/editorial.svg?"))
            self.assertIn("category=science", story["image_url"])
            self.assertEqual(story["image_source"], "editorial_generated")
        self.assertIn("lang=ar", arabic["image_url"])
        self.assertIn("lang=en", english["image_url"])

    def test_headline_image_query_removes_editorial_filler(self):
        query = world_pulse._image_search_phrase(
            "Breaking: NASA announces Artemis moon mission today"
        )
        self.assertIn("NASA", query)
        self.assertIn("Artemis", query)
        self.assertNotIn("Breaking", query)
        self.assertNotIn("today", query.casefold())

    def test_image_search_variants_retry_the_short_headline_after_context_query(self):
        variants = world_pulse._image_search_query_variants(
            "NASA Artemis mission",
            "The spacecraft carries astronauts around the Moon and returns near Earth.",
        )
        self.assertEqual(len(variants), 2)
        self.assertTrue(variants[0].startswith("NASA Artemis"))
        self.assertIn("astronauts", variants[0].casefold())
        self.assertEqual(variants[1], "NASA Artemis mission")
        self.assertFalse(any("computer technology" in query.casefold() for query in variants))

    def test_image_match_score_needs_topic_overlap_not_just_a_country_name(self):
        self.assertEqual(
            world_pulse._image_match_score("Iran oil tanker blockade naval crisis", "Portrait of an Iran official"),
            0.0,
        )
        self.assertGreater(
            world_pulse._image_match_score("Mourinho Vinicius", "Vinicius Jr football portrait"),
            0,
        )

    def test_image_search_falls_back_to_short_headline_for_open_catalogues(self):
        from unittest.mock import patch

        match = {
            "image_url": "https://images.example.test/vinicius.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer",
            "image_credit_url": "https://openverse.example.test/item",
            "image_provider_url": "https://openverse.example.test/item",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "_image_relevance_evidence": "Vinicius Jr football portrait; player suspension ban; Mourinho",
            "_image_relevance_score": 0.75,
        }
        article = {
            "slug": "story-image-retry",
            "source_url": "https://example.test/story",
            "category": "sports",
            "original_title": "Mourinho Vinicius ban timing",
            "original_summary": "The football manager commented on the player's suspension.",
            "image_search_title": "Mourinho Vinicius ban timing",
            "image_search_context": "The football manager commented on the player's suspension.",
            "original_language": "en",
        }
        safe_match = dict(
            match,
            image_url="/media/catalogued/" + "d" * 40,
            image_safety_reviewed=True,
            image_relevance_verified=True,
        )
        with patch.object(world_pulse, "_search_any_reusable_image", side_effect=[{}, match]) as search:
            with patch.object(world_pulse, "_cache_reusable_image", return_value=safe_match):
                result = world_pulse._resolve_article_image(article)
        self.assertEqual(result["image_source"], "openverse_licensed")
        self.assertEqual(result["image_url"], safe_match["image_url"])
        self.assertEqual(search.call_count, 2)
        self.assertEqual(search.call_args_list[1].kwargs, {"open_only": True})

    def test_image_search_rejects_weak_matches_instead_of_showing_unrelated_photos(self):
        from unittest.mock import patch

        weak_match = {
            "image_url": "https://images.example.test/unrelated.jpg",
            "image_source": "openverse_licensed",
            "_image_relevance_score": 0.18,
        }
        with patch.object(world_pulse, "_search_any_reusable_image", return_value=weak_match):
            result = world_pulse._search_article_image_with_variants(
                "Immigration and asylum policy", 
                "A short source excerpt about immigration and asylum policy changes.",
                "en",
                "world",
            )
        self.assertEqual(result, {})

    def test_story_image_relevance_rejects_portrait_that_matches_only_the_country(self):
        from unittest.mock import patch

        portrait = {
            "image_url": "https://images.example.test/iran-official.jpg",
            "image_source": "openverse_licensed",
            "image_title": "Iranian official portrait",
            "_image_relevance_evidence": "Portrait of an Iranian official speaking at a conference",
            "_image_relevance_score": 0.95,
        }
        with patch.object(
            world_pulse, "_image_search_query_variants",
            return_value=["Iran oil tanker blockade maritime crisis", "Iran", "Iran oil tanker"],
        ):
            with patch.object(world_pulse, "_category_image_search_query", return_value=""):
                with patch.object(world_pulse, "_search_any_reusable_image", return_value=portrait):
                    result = world_pulse._search_article_image_with_variants(
                        "Iran oil tanker blockade maritime crisis",
                        "Ships and oil supplies are affected by the maritime blockade near the Strait of Hormuz.",
                        "en",
                        "world",
                    )
        self.assertEqual(result, {})

    def test_arabic_image_anchors_include_the_reported_subject_not_only_the_country(self):
        query = world_pulse._english_image_anchor_query(
            "أزمة بحرية وحصار نفطي في إيران",
            "تتأثر ناقلات النفط وإمداداته في مضيق هرمز",
        ).casefold()
        self.assertIn("iran", query)
        self.assertIn("oil", query)
        self.assertIn("blockade", query)
        self.assertIn("maritime", query)
        self.assertIn("strait of hormuz", query)

    def test_image_match_score_prefers_related_metadata(self):
        self.assertGreater(
            world_pulse._image_match_score("NASA Artemis mission", "NASA Artemis rocket launch"),
            0,
        )
        self.assertEqual(
            world_pulse._image_match_score("NASA Artemis mission", "football stadium referee"),
            0,
        )




    def test_gemini_quota_diagnostic_extracts_only_safe_quota_fields(self):
        from types import SimpleNamespace

        error = SimpleNamespace(details={
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "Quota exceeded",
                "details": [{
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [{
                        "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                        "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                        "quotaValue": "0",
                        "quotaDimensions": {"model": "gemini-nano-banana-2.1", "location": "global"},
                    }],
                }],
            },
        })
        result = world_pulse._gemini_quota_diagnostic(error)
        self.assertIn("quota_id=GenerateRequestsPerDayPerProjectPerModel-FreeTier", result)
        self.assertIn("limit=0", result)
        self.assertIn("model=gemini-nano-banana-2.1", result)
        self.assertNotIn("api_key", result.casefold())
        self.assertNotIn("project_id", result.casefold())

    def test_gemini_quota_diagnostic_does_not_log_full_error_body(self):
        from types import SimpleNamespace

        result = world_pulse._gemini_quota_diagnostic(SimpleNamespace(details={
            "error": {
                "message": "The API key is secret-do-not-log",
                "details": [],
            }
        }))
        self.assertEqual(result, "quota_details=unavailable")
        self.assertNotIn("secret-do-not-log", result)

    def test_image_safety_reviewer_accepts_only_safe_and_story_matched_images(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        approved_payload = {
            "safe_for_general_news_site": True,
            "sexual_or_nudity": False,
            "revealing_swimwear_or_underwear": False,
            "graphic_violence_or_gore": False,
            "hate_or_extremist_symbolism": False,
            "topic_match": True,
            "visual_summary": "A close-up of a modern network antenna and radio equipment.",
            "confidence": 0.94,
        }
        fake_client = MagicMock()
        fake_client.models.generate_content.return_value = SimpleNamespace(parsed=approved_payload)
        story = {
            "category": "technology",
            "original_language": "en",
            "original_title": "A new 6G network test begins",
            "original_summary": "Researchers are testing a 6G radio antenna.",
        }
        with patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("test-vision-key",)):
            with patch.object(world_pulse, "GEMINI_IMAGE_REVIEW_MODEL", "gemini-3.8-flash"):
                with patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")):
                    with patch.object(world_pulse.genai, "Client", return_value=fake_client):
                        approved, reason = world_pulse._review_news_image_safety(
                            b"test-image-bytes", "image/jpeg", story
                        )
        self.assertTrue(approved)
        self.assertEqual(reason, "approved")
        fake_client.models.generate_content.assert_called_once()

    def test_image_safety_reviewer_uses_a_fallback_model_after_primary_503(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        approved_payload = {
            "safe_for_general_news_site": True,
            "sexual_or_nudity": False,
            "revealing_swimwear_or_underwear": False,
            "graphic_violence_or_gore": False,
            "hate_or_extremist_symbolism": False,
            "topic_match": True,
            "visual_summary": "A satellite and solar panels in orbit.",
            "confidence": 0.91,
        }
        primary_client = MagicMock()
        primary_client.models.generate_content.side_effect = RuntimeError("503 Service Unavailable")
        fallback_client = MagicMock()
        fallback_client.models.generate_content.return_value = SimpleNamespace(parsed=approved_payload)
        client_factory = MagicMock(side_effect=[primary_client, fallback_client])
        story = {
            "category": "science",
            "original_language": "en",
            "original_title": "A new Earth-observation satellite enters orbit",
            "original_summary": "The mission will collect climate and ocean data.",
        }
        with patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("key-one", "key-two")):
            with patch.object(world_pulse, "GEMINI_IMAGE_REVIEW_MODEL", "review-primary"):
                with patch.object(world_pulse, "GEMINI_FALLBACK_MODEL_2", "review-fallback"):
                    with patch.object(world_pulse, "GEMINI_MODEL", "review-other"):
                        with patch.object(world_pulse, "GEMINI_FALLBACK_MODEL", "review-other"):
                            with patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")):
                                with patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True):
                                    with patch.object(world_pulse.genai, "Client", client_factory):
                                        approved, reason = world_pulse._review_news_image_safety(
                                            b"test-image-bytes", "image/jpeg", story
                                        )
        self.assertTrue(approved)
        self.assertEqual(reason, "approved")
        self.assertEqual(client_factory.call_count, 2)
        self.assertEqual(
            [
                primary_client.models.generate_content.call_args.kwargs["model"],
                fallback_client.models.generate_content.call_args.kwargs["model"],
            ],
            ["review-primary", "review-fallback"],
        )

    def test_image_safety_reviewer_rejects_swimwear_and_off_topic_images(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        unsafe_payload = {
            "safe_for_general_news_site": False,
            "sexual_or_nudity": False,
            "revealing_swimwear_or_underwear": True,
            "graphic_violence_or_gore": False,
            "hate_or_extremist_symbolism": False,
            "topic_match": False,
            "visual_summary": "Swimmers wearing swimsuits in a pool.",
            "confidence": 0.98,
        }
        fake_client = MagicMock()
        fake_client.models.generate_content.return_value = SimpleNamespace(parsed=unsafe_payload)
        story = {
            "category": "technology",
            "original_language": "ar",
            "original_title": "إعلان عن اختبار شبكات الجيل السادس",
            "original_summary": "تجربة تقنية لشبكة اتصالات جديدة.",
        }
        with patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("test-vision-key",)):
            with patch.object(world_pulse, "GEMINI_IMAGE_REVIEW_MODEL", "gemini-3.8-flash"):
                with patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")):
                    with patch.object(world_pulse.genai, "Client", return_value=fake_client):
                        approved, reason = world_pulse._review_news_image_safety(
                            b"test-image-bytes", "image/jpeg", story
                        )
        self.assertFalse(approved)
        self.assertEqual(reason, "unsafe_or_off_topic")

    def test_image_safety_reviewer_fails_closed_when_no_review_credentials_exist(self):
        with patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ()):
            approved, reason = world_pulse._review_news_image_safety(
                b"test-image-bytes", "image/jpeg",
                {"original_title": "A relevant story", "category": "world"},
            )
        self.assertFalse(approved)
        self.assertEqual(reason, "review_not_configured")

    def test_smithsonian_adapter_accepts_only_item_level_cc0_image_media(self):
        import json
        from unittest.mock import MagicMock, patch

        payload = {
            "response": {
                "rows": [{
                    "title": "Antenna research image",
                    "content": {
                        "descriptiveNonRepeating": {
                            "title": "Sixth-generation wireless antenna",
                            "record_link": "https://www.si.edu/object/example",
                            "online_media": {
                                "media": [
                                    {
                                        "type": "Images",
                                        "content": "https://ids.si.edu/ids/deliveryService?id=copyrighted",
                                        "usage": {"access": "Usage conditions apply"},
                                    },
                                    {
                                        "type": "Images",
                                        "content": "https://ids.si.edu/ids/deliveryService?id=cc0",
                                        "usage": {"access": "CC0"},
                                        "caption": "Antenna array used in a wireless research installation",
                                    },
                                ]
                            },
                        },
                        "freetext": {
                            "topic": [{"content": "wireless communications"}],
                            "objectType": [{"content": "research equipment"}],
                        },
                    },
                }],
            },
        }
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(payload).encode("utf-8")
        with patch.object(world_pulse, "SMITHSONIAN_API_KEY", "test-smithsonian-key"):
            with patch.object(world_pulse, "_image_search_phrase", return_value="sixth generation wireless antenna"):
                with patch.object(world_pulse, "_image_match_score", return_value=0.86):
                    with patch.object(world_pulse, "urlopen", return_value=response):
                        result = world_pulse._search_smithsonian_open_access_image(
                            "Sixth-generation wireless antenna research", "technology"
                        )
        self.assertEqual(result["image_source"], "smithsonian_open_access")
        self.assertIn("id=cc0", result["image_url"])
        self.assertEqual(result["image_license_url"], "https://creativecommons.org/publicdomain/zero/1.0/")



    def test_gemini_image_generation_uses_a_bounded_number_of_fallback_keys(self):
        from unittest.mock import MagicMock, patch

        class RateLimitError(Exception):
            status_code = 429

        fake_client = MagicMock()
        fake_client.interactions.create.side_effect = RateLimitError("quota")
        client_factory = MagicMock(return_value=fake_client)
        article = {
            "original_title": "A relevant technology story",
            "original_summary": "A short source excerpt.",
            "original_language": "en",
            "category": "technology",
        }
        with patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", tuple(f"key-{i}" for i in range(6))):
            with patch.object(world_pulse, "GEMINI_API_KEY", "key-0"):
                with patch.object(world_pulse, "MAX_GEMINI_IMAGE_KEY_ATTEMPTS_PER_STORY", 2):
                    with patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True):
                        with patch.object(world_pulse, "_control_enabled", return_value=True):
                            with patch.object(world_pulse, "_build_gemini_image_prompt", return_value="safe illustration prompt"):
                                with patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")):
                                    with patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True):
                                        with patch.object(world_pulse.genai, "Client", client_factory):
                                            result = world_pulse._generate_gemini_article_image(article)
        self.assertEqual(result, {})
        # A 429 is a fast per-account failure; try every independent account once.
        self.assertEqual(client_factory.call_count, 6)
        self.assertEqual(fake_client.interactions.create.call_count, 6)
        first_options = client_factory.call_args_list[0].kwargs["http_options"]
        self.assertEqual(first_options.retry_options.attempts, 1)
        self.assertNotIn(429, first_options.retry_options.http_status_codes)
        self.assertIn(504, first_options.retry_options.http_status_codes)
        self.assertEqual(world_pulse.MAX_GEMINI_IMAGE_RATE_LIMIT_FAILOVER_ATTEMPTS_PER_STORY, 6)

    def test_gemini_image_generation_timeout_fits_the_bounded_image_batch(self):
        self.assertLessEqual(world_pulse.GEMINI_IMAGE_TIMEOUT_SECONDS, 15)
        self.assertEqual(world_pulse.MAX_GEMINI_IMAGE_KEY_ATTEMPTS_PER_STORY, 2)
        self.assertLessEqual(
            world_pulse.GEMINI_IMAGE_TIMEOUT_SECONDS * world_pulse.MAX_GEMINI_IMAGE_KEY_ATTEMPTS_PER_STORY
            + world_pulse.GEMINI_IMAGE_REVIEW_TIMEOUT_SECONDS,
            world_pulse.IMAGE_ENRICHMENT_BATCH_TIMEOUT_SECONDS,
        )

    def test_gemini_prompt_is_topic_specific_and_brand_aligned(self):
        prompt = world_pulse._build_gemini_image_prompt({
            "category": "technology",
            "original_language": "ar",
            "original_title": "شركة تكشف عن أجهزة منزل ذكية جديدة",
            "original_summary": "أجهزة جديدة تتصل بالشبكة وتعمل مع المنزل الذكي.",
        })
        self.assertIn("شركة تكشف عن أجهزة منزل ذكية جديدة", prompt)
        self.assertIn("نبض نيوز", prompt)
        self.assertIn("2D vector infographic", prompt)
        self.assertIn("generic smart devices", prompt)
        self.assertIn("third-party brand logos", prompt)
        self.assertIn("Arabic", prompt)

    def test_gemini_image_generation_uses_the_configured_model_and_persists_jpeg(self):
        import base64
        import io
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        from PIL import Image

        png_buffer = io.BytesIO()
        Image.new("RGB", (640, 360), "white").save(png_buffer, format="PNG")
        encoded_png = base64.b64encode(png_buffer.getvalue()).decode("ascii")
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(
            output_image=SimpleNamespace(data=encoded_png, mime_type="image/png")
        )
        article = {
            "category": "technology",
            "original_language": "ar",
            "original_title": "أجهزة منزل ذكية جديدة",
            "original_summary": "ملخص قصير عن الأجهزة المتصلة",
        }
        with patch.object(world_pulse.genai, "Client", return_value=fake_client):
            with patch.object(world_pulse, "GEMINI_API_KEY", "test-key"), patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("test-key",)), patch.object(world_pulse, "MAX_GEMINI_API_CALLS_PER_REFRESH", 4):
                with patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True):
                    with patch.object(world_pulse, "_control_enabled", return_value=True):
                        with patch.object(world_pulse, "_review_news_image_safety", return_value=(True, "approved")):
                            with patch.object(world_pulse, "_store_gemini_generated_image", return_value="b" * 32) as store:
                                with patch.object(
                                    world_pulse, "_GEMINI_TRANSIENT_ERROR_UNTIL",
                                    world_pulse.time.monotonic() + 600,
                                ):
                                    result = world_pulse._generate_gemini_article_image(article)

        self.assertEqual(result["image_source"], "gemini_generated")
        self.assertEqual(result["image_url"], "/media/generated/" + "b" * 32)
        store.assert_called_once()
        self.assertTrue(store.call_args.args[0].startswith(b"\xff\xd8"))
        call = fake_client.interactions.create.call_args.kwargs
        self.assertEqual(call["model"], world_pulse.GEMINI_IMAGE_MODEL)
        self.assertEqual(call["response_format"]["aspect_ratio"], "16:9")
        self.assertEqual(call["response_format"]["image_size"], "1K")

    def test_reusable_licensed_images_are_tried_before_any_optional_generator(self):
        match = {
            "image_url": "https://images.example.test/technology.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Photographer",
            "image_credit_url": "https://openverse.example.test/item",
            "image_provider_url": "https://openverse.example.test/item",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_checked_at": None,
            "_image_relevance_evidence": "Generic technology story hardware devices processor",
            "_image_relevance_score": 0.82,
        }
        article = {
            "original_title": "Generic technology story",
            "image_search_title": "Generic technology story",
            "original_language": "en",
            "category": "technology",
            "_allow_ai_image_generation": True,
        }
        from unittest.mock import patch
        safe_match = dict(
            match,
            image_url="/media/catalogued/" + "e" * 40,
            image_safety_reviewed=True,
            image_relevance_verified=True,
        )
        with patch.object(world_pulse, "_generate_gemini_article_image", return_value={}) as generator:
            with patch.object(world_pulse, "_search_any_reusable_image", return_value=match) as reusable:
                with patch.object(world_pulse, "_cache_reusable_image", return_value=safe_match):
                    result = world_pulse._resolve_article_image(article)
        generator.assert_not_called()
        reusable.assert_called_once()
        self.assertEqual(reusable.call_args.args, ("Generic technology story", "en", "technology"))
        self.assertEqual(result["image_source"], "openverse_licensed")
        self.assertEqual(result["image_url"], safe_match["image_url"])
        self.assertTrue(result["image_safety_reviewed"])

    def test_gemini_illustration_is_used_only_after_reusable_image_search_fails(self):
        generated = {
            "image_url": "/media/generated/" + "c" * 32,
            "image_source": "gemini_generated",
            "image_credit": "AI-generated illustration with Google Gemini",
            "image_credit_url": "",
            "image_provider_url": "https://ai.google.dev/gemini-api/docs/image-generation",
            "image_license_url": "",
            "image_checked_at": None,
            "image_safety_reviewed": True,
        }
        article = {
            "original_title": "Generic technology story",
            "image_search_title": "Generic technology story",
            "original_language": "en",
            "category": "technology",
            "_allow_ai_image_generation": True,
        }
        from unittest.mock import patch
        with patch.object(world_pulse, "_search_any_reusable_image", return_value={}) as reusable:
            with patch.object(world_pulse, "_generate_gemini_article_image", return_value=generated) as generator:
                result = world_pulse._resolve_article_image(article)
        expected_queries = world_pulse._image_search_query_variants(
            article["image_search_title"], "", article["category"]
        )
        self.assertEqual(reusable.call_count, len(expected_queries))
        generator.assert_called_once_with(article)
        self.assertEqual(result["image_source"], "gemini_generated")
        self.assertEqual(result["image_url"], generated["image_url"])

    def test_gemini_image_reservation_reports_disabled_control(self):
        from unittest.mock import patch

        with (
            patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True),
            patch.object(world_pulse, "GEMINI_API_KEY", "test-key"),
            patch.object(world_pulse, "genai", object()),
            patch.object(world_pulse, "types", object()),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_REFRESH", 1),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_24H", 4),
            patch.object(world_pulse, "_control_enabled", return_value=False),
            patch.object(world_pulse, "_shared_gemini_cooldown_remaining") as cooldown,
            self.assertLogs("world_pulse", level="INFO") as captured,
        ):
            self.assertEqual(world_pulse._reserve_gemini_image_slots(1), 0)

        cooldown.assert_not_called()
        self.assertIn("provider_disabled_in_controls", "\\n".join(captured.output))

    def test_gemini_image_reservation_reports_daily_limit(self):
        from unittest.mock import patch

        with (
            patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True),
            patch.object(world_pulse, "GEMINI_API_KEY", "test-key"),
            patch.object(world_pulse, "genai", object()),
            patch.object(world_pulse, "types", object()),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_REFRESH", 1),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_24H", 4),
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")),
            patch.object(world_pulse, "_db_count_gemini_images_last_24h", return_value=4),
            patch.object(world_pulse, "_LAST_REFRESH_ATTEMPT", 12345.0),
            patch.object(world_pulse, "_AI_IMAGE_REFRESH_MARKER", 0.0),
            patch.object(world_pulse, "_AI_IMAGE_CALLS_THIS_REFRESH", 0),
            self.assertLogs("world_pulse", level="INFO") as captured,
        ):
            self.assertEqual(world_pulse._reserve_gemini_image_slots(1), 0)

        self.assertIn("daily_limit_reached", "\\n".join(captured.output))

    def test_gemini_image_reservation_fails_closed_when_daily_quota_is_unavailable(self):
        from unittest.mock import patch

        with (
            patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True),
            patch.object(world_pulse, "GEMINI_API_KEY", "test-key"),
            patch.object(world_pulse, "genai", object()),
            patch.object(world_pulse, "types", object()),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_REFRESH", 1),
            patch.object(world_pulse, "MAX_GEMINI_IMAGES_PER_24H", 4),
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")),
            patch.object(world_pulse, "_db_count_gemini_images_last_24h", return_value=None),
            self.assertLogs("world_pulse", level="WARNING") as captured,
        ):
            self.assertEqual(world_pulse._reserve_gemini_image_slots(1), 0)

        self.assertIn("persistent_daily_quota_unavailable", "\\n".join(captured.output))

    def test_all_jinja_templates_compile(self):
        for template_name in world_pulse.app.jinja_env.list_templates():
            with self.subTest(template=template_name):
                world_pulse.app.jinja_env.get_template(template_name)

    def test_generated_image_route_serves_persistent_asset_bytes(self):
        from unittest.mock import patch
        with patch.object(world_pulse, "_read_gemini_generated_image", return_value=(b"fake-jpeg-bytes", "image/jpeg")):
            response = world_pulse.app.test_client().get("/media/generated/" + "a" * 32)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/jpeg")
        self.assertIn("immutable", response.headers.get("Cache-Control", ""))

    def test_public_mutation_apis_require_csrf(self):
        client = world_pulse.app.test_client()
        refresh = client.post("/api/refresh", headers={"X-CSRF-Token": "not-a-valid-token"})
        self.assertEqual(refresh.status_code, 400)

        ask = client.post(
            "/api/ask",
            json={"slug": "not-a-real-story", "lang": "en", "question": "What happened?"},
        )
        self.assertEqual(ask.status_code, 404)

    def test_original_language_story_can_be_persisted_without_gemini(self):
        article = world_pulse._base_article({
            "slug": "story-test",
            "source_url": "https://aitnews.com/example",
            "category": "technology",
            "source_name": "AIT News",
            "source_domain": "aitnews.com",
            "original_title": "عنوان تقني",
            "original_summary": "ملخص الخبر",
            "original_language": "ar",
        })
        self.assertEqual(article["title_ar"], "عنوان تقني")
        self.assertEqual(article["summary_ar"], "ملخص الخبر")
        self.assertEqual(article["title_en"], "")
        self.assertEqual(article["original_language"], "ar")
        self.assertEqual(article["content_ar"], "ملخص الخبر")

    def test_curated_publisher_catalog_is_bounded_and_language_scoped(self):
        catalog = world_pulse.CATEGORY_SOURCE_DOMAINS
        entry_count = sum(len(domains) for langs in catalog.values() for domains in langs.values())
        self.assertEqual(entry_count, 73)
        self.assertEqual(len({domain for langs in catalog.values() for domains in langs.values() for domain in domains}), 57)
        self.assertEqual(len(world_pulse.DIRECT_RSS_FEEDS), 19)
        self.assertIn("skynewsarabia.com", catalog["sports"]["ar"])
        self.assertIn("skynewsarabia.com", catalog["economy"]["ar"])
        self.assertIn("skynewsarabia.com", catalog["world"]["ar"])
        self.assertIn("reuters.com", catalog["politics"]["en"])
        self.assertIn("spa.gov.sa", catalog["politics"]["ar"])
        self.assertIn("nasa.gov", catalog["science"]["en"])
        self.assertNotIn("thenationalnews.com", catalog["world"]["en"])
        self.assertNotIn("noaa.gov", catalog["science"]["en"])
        self.assertEqual(
            world_pulse._source_domain_for_category("science", "en", "www.noaa.gov"),
            "",
        )
        self.assertEqual(
            world_pulse._source_domain_for_category("sports", "ar", "www.espn.com"),
            "",
        )

    def test_editorial_prompt_forbids_invented_details_and_generic_padding(self):
        prompt = world_pulse._build_editorial_prompt([{
            "index": 0,
            "category": "world",
            "source": "Example News",
            "source_url": "https://example.test/story",
            "headline": "Headline only",
            "rss_excerpt": "A brief excerpt",
            "source_language": "en",
        }])
        self.assertIn("Never invent or infer names, dates, places, numbers", prompt)
        self.assertIn("not a line-by-line paraphrase and not a synonym swap", prompt)
        self.assertIn("rather than padding a thin on-site page", prompt)
        self.assertIn("headline and RSS excerpt", prompt)
        self.assertIn("at least 45 whitespace-separated words", prompt)
        self.assertIn("65–90 words", prompt)
        self.assertIn("320 characters", prompt)
        self.assertIn("rather than padding, guessing or inventing", prompt)

    def test_library_of_congress_image_search_accepts_only_item_level_open_rights(self):
        import io
        import json
        from unittest.mock import patch

        payload = {
            "results": [
                {
                    "title": "NASA Artemis launch",
                    "id": "https://www.loc.gov/item/example-open/",
                    "image_url": ["//cdn.loc.gov/images/artemis.jpg"],
                    "rights": ["No known restrictions on publication"],
                    "contributor": ["Library of Congress"],
                    "description": "NASA Artemis rocket launch",
                    "access_restricted": False,
                },
                {
                    "title": "NASA Artemis launch photo",
                    "id": "https://www.loc.gov/item/example-restricted/",
                    "image_url": ["//cdn.loc.gov/images/restricted.jpg"],
                    "rights": ["In copyright; permission required"],
                    "contributor": ["Restricted photographer"],
                    "description": "NASA Artemis rocket launch",
                    "access_restricted": False,
                },
            ]
        }
        fake_response = io.BytesIO(json.dumps(payload).encode("utf-8"))
        with patch.object(world_pulse, "urlopen", return_value=fake_response):
            result = world_pulse._search_loc_open_access_image("NASA Artemis launch", "en", "science")
        self.assertEqual(result["image_source"], "loc_open_access")
        self.assertEqual(result["image_url"], "https://cdn.loc.gov/images/artemis.jpg")
        self.assertIn("example-open", result["image_license_url"])


    def test_database_errors_are_classified_without_returning_secret_details(self):
        self.assertEqual(
            world_pulse._database_error_code(
                RuntimeError("FATAL: (EMAXCONNSESSION) max clients are limited to pool_size: 15")
            ),
            "max_clients_reached",
        )
        self.assertEqual(
            world_pulse._database_error_code(
                RuntimeError("password authentication failed for user postgres")
            ),
            "authentication_failed",
        )

    def test_gemini_429_cools_down_each_credential_model_pair_and_stops_remaining_batches(self):
        from unittest.mock import MagicMock, patch

        fake_client = MagicMock()
        fake_client.models.generate_content.side_effect = RuntimeError("HTTP/1.1 429 Too Many Requests")
        articles = [
            {
                "source_url": f"https://example.test/story-{i}",
                "source_name": "Example News",
                "category": "world",
                "original_title": f"Headline {i}",
                "original_summary": f"Short source excerpt for story {i}",
                "original_language": "en",
            }
            for i in range(8)
        ]
        with patch.object(world_pulse.genai, "Client", return_value=fake_client):
            with patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True) as persist:
                with patch.object(world_pulse, "GEMINI_API_KEY", "test-key"), patch.object(world_pulse, "MAX_GEMINI_API_CALLS_PER_REFRESH", 4):
                    with patch.object(world_pulse, "_GEMINI_RATE_LIMIT_UNTIL", 0.0):
                        with patch.object(world_pulse, "GEMINI_429_COOLDOWN_MINUTES", 60):
                            result = world_pulse._translate_batch(articles)
                            self.assertEqual(result, {})
                            self.assertEqual(fake_client.models.generate_content.call_count, 3)
                            self.assertEqual(
                                fake_client.models.generate_content.call_args_list[0].kwargs["model"],
                                world_pulse.GEMINI_MODEL,
                            )
                            self.assertEqual(
                                fake_client.models.generate_content.call_args_list[1].kwargs["model"],
                                world_pulse.GEMINI_FALLBACK_MODEL_2,
                            )
                            self.assertEqual(
                                fake_client.models.generate_content.call_args_list[2].kwargs["model"],
                                world_pulse.GEMINI_FALLBACK_MODEL,
                            )
                            self.assertEqual(world_pulse._GEMINI_RATE_LIMIT_UNTIL, 0.0)
                            self.assertEqual(persist.call_count, 3)
                            self.assertEqual(
                                [call.kwargs["state_key"] for call in persist.call_args_list],
                                [
                                    world_pulse._gemini_key_cooldown_state_key(model, "test-key")
                                    for model in (
                                        world_pulse.GEMINI_MODEL,
                                        world_pulse.GEMINI_FALLBACK_MODEL_2,
                                        world_pulse.GEMINI_FALLBACK_MODEL,
                                    )
                                ],
                            )

    def test_gemini_503_or_504_trips_short_circuit_breaker_and_stops_batches(self):
        from unittest.mock import MagicMock, patch

        fake_client = MagicMock()
        fake_client.models.generate_content.side_effect = RuntimeError("HTTP/1.1 504 Gateway Timeout")
        articles = [
            {
                "source_url": f"https://example.test/server-error-{i}",
                "source_name": "Example News",
                "category": "world",
                "original_title": f"Headline {i}",
                "original_summary": f"Short source excerpt for story {i}",
                "original_language": "en",
            }
            for i in range(12)
        ]
        with patch.object(world_pulse.genai, "Client", return_value=fake_client):
            with patch.object(world_pulse, "GEMINI_API_KEY", "test-key"), patch.object(world_pulse, "MAX_GEMINI_API_CALLS_PER_REFRESH", 4):
                with patch.object(world_pulse, "_GEMINI_RATE_LIMIT_UNTIL", 0.0):
                    with patch.object(world_pulse, "_GEMINI_TRANSIENT_ERROR_UNTIL", 0.0):
                        with patch.object(world_pulse, "GEMINI_TRANSIENT_ERROR_COOLDOWN_MINUTES", 10):
                            result = world_pulse._translate_batch(articles)
                            self.assertEqual(result, {})
                            # A transient 5xx advances through the configured model chain once per model, then stops.
                            self.assertEqual(fake_client.models.generate_content.call_count, 3)
                            self.assertEqual(
                                fake_client.models.generate_content.call_args_list[0].kwargs["model"],
                                world_pulse.GEMINI_MODEL,
                            )
                            self.assertEqual(
                                fake_client.models.generate_content.call_args_list[1].kwargs["model"],
                                world_pulse.GEMINI_FALLBACK_MODEL_2,
                            )
                            self.assertEqual(
                                fake_client.models.generate_content.call_args_list[2].kwargs["model"],
                                world_pulse.GEMINI_FALLBACK_MODEL,
                            )
                            self.assertGreater(
                                world_pulse._GEMINI_TRANSIENT_ERROR_UNTIL,
                                world_pulse.time.monotonic(),
                            )
        self.assertTrue(world_pulse._is_gemini_transient_server_error(RuntimeError("503 Service Unavailable")))
        self.assertTrue(world_pulse._is_gemini_transient_server_error(RuntimeError("504 Gateway Timeout")))
        self.assertFalse(world_pulse._is_gemini_transient_server_error(RuntimeError("invalid JSON")))

    def test_database_source_language_brief_stays_archived_without_a_substantive_body(self):
        from unittest.mock import patch

        article = {
            "slug": "source-only-brief",
            "source_url": "https://www.theverge.com/example-story",
            "category": "technology",
            "source_name": "The Verge",
            "source_domain": "theverge.com",
            "original_language": "en",
            "title_en": "A verified source headline",
            "summary_en": "A short source-language excerpt about the reported development.",
            "content_en": "",
            "title_ar": "",
            "summary_ar": "",
            "content_ar": "",
            "image_url": "",
            "image_source": "none",
        }
        with patch.object(world_pulse, "_all_live_articles", return_value=[article]):
            stories = world_pulse._get_display_stories("en")
        self.assertEqual(stories, [])
        self.assertEqual(article["title_en"], "A verified source headline")
        self.assertEqual(article["summary_en"], "A short source-language excerpt about the reported development.")

    def test_image_storage_diagnostic_saves_and_reads_without_gemini(self):
        from unittest.mock import patch

        with patch.object(world_pulse, "_store_gemini_generated_image", return_value="d" * 32) as store:
            with patch.object(
                world_pulse,
                "_read_gemini_generated_image",
                return_value=(b"diagnostic-jpeg-bytes", "image/jpeg"),
            ) as read:
                result = world_pulse._run_image_storage_probe()
        self.assertTrue(result["ok"])
        self.assertEqual(result["image_url"], "/media/generated/" + "d" * 32)
        self.assertEqual(result["mime_type"], "image/jpeg")
        store.assert_called_once()
        self.assertEqual(store.call_args.args[1], "diagnostic:world-pulse-image-storage-test")
        read.assert_called_once_with("d" * 32)

    def test_admin_monitor_login_and_dashboard_render_without_revealing_database_url(self):
        from unittest.mock import patch

        client = world_pulse.app.test_client()
        safe_db_state = {
            "state": "error",
            "error_code": "max_clients_reached",
            "checked_at": "2026-10-14T00:00:00+00:00",
            "checked_monotonic": world_pulse.time.monotonic(),
        }
        with patch.object(world_pulse, "_admin_password", return_value="test-admin-password"):
            with patch.object(world_pulse, "_probe_database", return_value=safe_db_state):
                with patch.object(world_pulse, "_database_url", return_value="postgresql://secret-user:secret-password@secret-host/db"):
                    response = client.post(
                        "/admin/login",
                        data={"password": "test-admin-password"},
                        follow_redirects=True,
                    )
        self.assertEqual(response.status_code, 200)
        self.assertIn("لوحة المراقبة".encode("utf-8"), response.data)
        self.assertIn("max_clients_reached".encode("utf-8"), response.data)
        self.assertNotIn("secret-password".encode("utf-8"), response.data)
        self.assertNotIn("secret-host".encode("utf-8"), response.data)


    def test_shared_supabase_session_url_uses_transaction_port(self):
        from unittest.mock import patch

        session_url = "postgresql://postgres.projectref@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres?sslmode=require"
        with patch.dict(
            world_pulse.os.environ,
            {"SUPABASE_POOLER_URL": session_url, "DATABASE_URL": ""},
            clear=False,
        ):
            result = world_pulse._database_url()
        self.assertIn("@aws-0-ap-northeast-1.pooler.supabase.com:6543/", result)
        self.assertIn("postgres.projectref@", result)
        self.assertNotIn(":5432/", result)

    def test_supabase_other_hosts_and_already_transaction_urls_are_unchanged(self):
        from unittest.mock import patch

        direct = "postgresql://postgres@db.projectref.supabase.co:5432/postgres"
        with patch.dict(world_pulse.os.environ, {"SUPABASE_POOLER_URL": direct, "DATABASE_URL": ""}, clear=False):
            self.assertEqual(world_pulse._database_url(), direct)

        transaction = "postgresql://postgres.projectref@aws-0-ap-northeast-1.pooler.supabase.com:6543/postgres"
        with patch.dict(world_pulse.os.environ, {"SUPABASE_POOLER_URL": transaction, "DATABASE_URL": ""}, clear=False):
            self.assertEqual(world_pulse._database_url(), transaction)


    def test_database_url_removes_unsupported_pgbouncer_query_parameter(self):
        from unittest.mock import patch

        dsn = (
            "postgresql://postgres.projectref@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres"
            "?sslmode=require&pgbouncer=true&application_name=world-pulse"
        )
        with patch.dict(
            world_pulse.os.environ,
            {"SUPABASE_POOLER_URL": dsn, "DATABASE_URL": ""},
            clear=False,
        ):
            result = world_pulse._database_url()
        self.assertIn(":6543/postgres", result)
        self.assertIn("sslmode=require", result)
        self.assertIn("application_name=world-pulse", result)
        self.assertNotIn("pgbouncer", result.casefold())

    def test_database_url_removes_pgbouncer_flag_case_insensitively(self):
        from unittest.mock import patch

        dsn = (
            "postgresql://postgres.projectref@aws-0-ap-northeast-1.pooler.supabase.com:6543/postgres"
            "?PgBouncer=true&sslmode=require"
        )
        with patch.dict(
            world_pulse.os.environ,
            {"SUPABASE_POOLER_URL": dsn, "DATABASE_URL": ""},
            clear=False,
        ):
            result = world_pulse._database_url()
        self.assertNotIn("pgbouncer", result.casefold())
        self.assertIn("sslmode=require", result)


    def test_database_url_trims_encoded_whitespace_after_database_name(self):
        from unittest.mock import patch

        dsn = (
            "postgresql://postgres.projectref@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres%20"
            "?sslmode=require&pgbouncer=true"
        )
        with patch.dict(
            world_pulse.os.environ,
            {"SUPABASE_POOLER_URL": dsn, "DATABASE_URL": ""},
            clear=False,
        ):
            result = world_pulse._database_url()
        self.assertIn(":6543/postgres?sslmode=require", result)
        self.assertNotIn("postgres%20", result)
        self.assertNotIn("pgbouncer", result.casefold())

    def test_editorial_fallback_route_returns_topic_specific_svg(self):
        client = world_pulse.app.test_client()
        response = client.get("/media/editorial.svg?title=NASA%20Artemis%20mission&category=science&lang=en")
        self.assertEqual(response.status_code, 200)
        self.assertIn("image/svg+xml", response.content_type)
        self.assertIn(b"<svg", response.data)
        self.assertIn(b"NABD NEWS", response.data)
        self.assertIn(b"Artemis", response.data)

    def test_editorial_fallback_escapes_untrusted_title_markup(self):
        client = world_pulse.app.test_client()
        response = client.get("/media/editorial.svg?title=%3Cscript%3Ealert(1)%3C%2Fscript%3E&category=world")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"<script", response.data.lower())

    def test_cc_by_sa_image_license_has_a_correct_visible_label(self):
        self.assertEqual(
            world_pulse._image_license_label("https://creativecommons.org/licenses/by-sa/4.0/"),
            "CC BY-SA 4.0",
        )
    def test_news_template_parses_after_visual_fallback_changes(self):
        template = world_pulse.app.jinja_env.get_template("index.html")
        self.assertIsNotNone(template)



    def test_nasa_image_search_returns_relevant_preview_and_blocks_explicit_copyright(self):
        import io
        import json
        from unittest.mock import patch

        payload = {
            "collection": {
                "items": [
                    {
                        "data": [{
                            "title": "Artemis lunar rocket launch",
                            "description": "NASA Artemis lunar mission rocket launch photography",
                            "keywords": [{"name": "Artemis"}, {"name": "Moon"}],
                            "nasa_id": "KSC-ARTEMIS-TEST",
                            "center": "KSC",
                            "photographer": "NASA/KSC",
                        }],
                        "links": [{
                            "rel": "preview",
                            "href": "https://images-assets.nasa.gov/image/KSC-ARTEMIS-TEST/KSC-ARTEMIS-TEST~thumb.jpg",
                        }],
                    },
                    {
                        "data": [{
                            "title": "Artemis lunar rocket launch photo",
                            "description": "NASA Artemis lunar mission rocket launch",
                            "nasa_id": "KSC-RESTRICTED-TEST",
                            "copyright": "Third-party copyrighted image; permission required",
                        }],
                        "links": [{
                            "rel": "preview",
                            "href": "https://images-assets.nasa.gov/image/KSC-RESTRICTED-TEST/KSC-RESTRICTED-TEST~thumb.jpg",
                        }],
                    },
                ]
            }
        }
        with patch.object(world_pulse, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode("utf-8"))):
            result = world_pulse._search_nasa_image("NASA Artemis lunar rocket launch", "en", "science")
        self.assertEqual(result["image_source"], "nasa_images")
        self.assertEqual(
            result["image_url"],
            "https://images-assets.nasa.gov/image/KSC-ARTEMIS-TEST/KSC-ARTEMIS-TEST~thumb.jpg",
        )
        self.assertIn("KSC-ARTEMIS-TEST", result["image_provider_url"])
        self.assertIn("nasa.gov", result["image_license_url"])

    def test_nasa_image_search_skips_irrelevant_categories_without_network_access(self):
        from unittest.mock import patch

        with patch.object(world_pulse, "urlopen", side_effect=AssertionError("network must not be called")):
            result = world_pulse._search_nasa_image("Election results", "en", "politics")
        self.assertEqual(result, {})

    def test_commons_cc_by_sa_photo_is_allowed_with_creator_attribution(self):
        import io
        import json
        from unittest.mock import patch

        page = {
            "title": "File:NASA Artemis moon rocket launch.jpg",
            "imageinfo": [{
                "mime": "image/jpeg",
                "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/test.jpg",
                "url": "https://upload.wikimedia.org/wikipedia/commons/test.jpg",
                "extmetadata": {
                    "LicenseShortName": {"value": "CC BY-SA 4.0"},
                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0/"},
                    "Artist": {"value": "Example photographer"},
                    "ImageDescription": {"value": "NASA Artemis lunar rocket launch"},
                },
            }],
        }
        payload = {"query": {"pages": [page]}}
        raw = json.dumps(payload).encode("utf-8")
        with patch.object(world_pulse, "urlopen", return_value=io.BytesIO(raw)) as mock_urlopen:
            result = world_pulse._search_commons_image("NASA Artemis lunar rocket launch", "en", "science")
        self.assertEqual(mock_urlopen.call_count, 1)
        self.assertIn("gsrsearch=NASA", mock_urlopen.call_args.args[0].full_url)
        self.assertEqual(result["image_source"], "wikimedia_relevant")
        self.assertEqual(result["image_credit"], "Example photographer")
        self.assertIn("by-sa/4.0", result["image_license_url"])

    def test_stock_image_apis_are_removed_from_runtime(self):
        self.assertFalse(hasattr(world_pulse, "_search_pexels_image"))
        self.assertFalse(hasattr(world_pulse, "_search_unsplash_image"))
        self.assertFalse(hasattr(world_pulse, "PEXELS_API_KEY"))
        self.assertFalse(hasattr(world_pulse, "UNSPLASH_ACCESS_KEY"))
        self.assertNotIn("pexels_api", world_pulse.TRUSTED_REUSABLE_IMAGE_SOURCES)
        self.assertNotIn("unsplash_api", world_pulse.TRUSTED_REUSABLE_IMAGE_SOURCES)
        source = __import__("inspect").getsource(world_pulse._search_any_reusable_image)
        self.assertNotIn("_search_pexels_image(", source)
        self.assertNotIn("_search_unsplash_image(", source)

    def test_openverse_license_policy_only_accepts_commercially_reusable_cc_licenses(self):
        self.assertTrue(world_pulse._openverse_license_url_ok("cc0", "https://creativecommons.org/publicdomain/zero/1.0/"))
        self.assertTrue(world_pulse._openverse_license_url_ok("pdm", "https://creativecommons.org/publicdomain/mark/1.0/"))
        self.assertTrue(world_pulse._openverse_license_url_ok("by", "https://creativecommons.org/licenses/by/4.0/"))
        self.assertTrue(world_pulse._openverse_license_url_ok("by-sa", "https://creativecommons.org/licenses/by-sa/4.0/"))
        self.assertFalse(world_pulse._openverse_license_url_ok("by-nc", "https://creativecommons.org/licenses/by-nc/4.0/"))
        self.assertFalse(world_pulse._openverse_license_url_ok("by-nd", "https://creativecommons.org/licenses/by-nd/4.0/"))
        self.assertFalse(world_pulse._openverse_license_url_ok("cc0", "http://creativecommons.org/publicdomain/zero/1.0/"))
        self.assertFalse(world_pulse._openverse_license_url_ok("cc0", "https://example.test/publicdomain/zero/1.0/"))

    def test_openverse_search_returns_image_with_creator_source_and_license(self):
        import io
        import json
        from unittest.mock import patch

        payload = {
            "results": [
                {
                    "id": "image-cc-by-sa",
                    "title": "NASA Artemis lunar rocket launch",
                    "url": "https://images.example.test/artemis-rocket.jpg",
                    "foreign_landing_url": "https://commons.example.test/artemis",
                    "creator": "Example photographer",
                    "creator_url": "https://commons.example.test/photographer",
                    "license": "by-sa",
                    "license_version": "4.0",
                    "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                    "width": 1600,
                    "height": 900,
                    "mature": False,
                    "tags": [{"name": "NASA"}, {"name": "Artemis"}, {"name": "lunar"}],
                },
                {
                    "id": "image-nc",
                    "title": "NASA Artemis lunar rocket launch",
                    "url": "https://images.example.test/unapproved.jpg",
                    "foreign_landing_url": "https://commons.example.test/unapproved",
                    "creator": "Example photographer",
                    "license": "by-nc",
                    "license_version": "4.0",
                    "license_url": "https://creativecommons.org/licenses/by-nc/4.0/",
                    "width": 1600,
                    "height": 900,
                    "mature": False,
                    "tags": [{"name": "NASA"}, {"name": "Artemis"}, {"name": "lunar"}],
                },
            ]
        }
        with patch.object(
            world_pulse,
            "urlopen",
            return_value=io.BytesIO(json.dumps(payload).encode("utf-8")),
        ) as mock_open:
            result = world_pulse._search_openverse_image("NASA Artemis lunar rocket launch", "en", "science")
        self.assertEqual(result["image_source"], "openverse_licensed")
        self.assertEqual(result["image_credit"], "Example photographer")
        self.assertEqual(result["image_provider_url"], "https://commons.example.test/artemis")
        self.assertEqual(result["image_license_url"], "https://creativecommons.org/licenses/by-sa/4.0/")
        request = mock_open.call_args.args[0]
        self.assertIn("license=cc0%2Cpdm%2Cby%2Cby-sa", request.full_url)
        self.assertIn("license_type=commercial", request.full_url)
        self.assertIn("/v1/images/image-cc-by-sa/thumb/", result["image_cache_url"])
        self.assertIn("full_size=true&compressed=true", result["image_cache_url"])

    def test_active_image_search_uses_openverse_without_unsplash_or_pexels_keys(self):
        from unittest.mock import patch

        openverse_result = {
            "image_url": "https://images.example.test/licensed.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Creator",
            "image_provider_url": "https://openverse.example.test/item",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
        }
        with patch.object(world_pulse, "_control_enabled", return_value=True):
            with patch.object(world_pulse, "_search_commons_image", return_value={}):
                with patch.object(world_pulse, "_search_openverse_image", return_value=openverse_result) as openverse:
                    with patch.object(world_pulse, "_search_loc_open_access_image", side_effect=AssertionError("Openverse result should win")):
                        with patch.object(world_pulse, "_search_nasa_image", return_value={}):
                            with patch.object(world_pulse, "_search_approved_presskit_image", return_value={}):
                                result = world_pulse._search_any_reusable_image("NASA Artemis lunar rocket launch", "en", "science")
        self.assertEqual(result, openverse_result)
        openverse.assert_called_once()


    def test_unverified_external_image_is_not_shown_without_item_level_licence(self):
        row = {
            "slug": "unverified-image",
            "source_url": "https://example.test/story",
            "category": "world",
            "source_name": "Example",
            "source_domain": "example.test",
            "original_language": "ar",
            "title_ar": "عنوان الخبر",
            "title_en": "",
            "summary_ar": "ملخص الخبر",
            "summary_en": "",
            "content_ar": "",
            "content_en": "",
            "image_url": "https://images.example.test/photo.jpg",
            "image_source": "openverse_licensed",
            "image_credit": "Unknown creator",
            "image_credit_url": "",
            "image_provider_url": "https://example.test/photo",
            "image_license_url": "",
        }
        story = world_pulse._normalise_story(row, "ar")
        self.assertTrue(story["image_url"].startswith("/media/editorial.svg?"))
        self.assertEqual(story["image_source"], "editorial_generated")
        self.assertEqual(story["image_credit"], "")
        self.assertEqual(story["image_license_url"], "")


    def test_cached_catalogued_image_url_passes_only_with_item_license_metadata(self):
        good = {
            "image_url": "/media/catalogued/" + "a" * 40,
            "image_source": "openverse_licensed",
            "image_credit": "Example photographer",
            "image_provider_url": "https://www.flickr.com/photos/example/123456/",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_safety_reviewed": True,
        }
        self.assertTrue(world_pulse._image_license_verified(good))
        self.assertFalse(world_pulse._image_license_verified(dict(good, image_safety_reviewed=False)))
        self.assertFalse(world_pulse._image_license_verified(dict(good, image_source="unknown_provider")))
        self.assertFalse(world_pulse._image_license_verified(dict(good, image_license_url="")))
        self.assertFalse(world_pulse._image_license_verified(dict(good, image_url="/media/catalogued/not-a-hash")))

    def test_backfill_query_includes_legacy_A_E_and_stopped_api_rows(self):
        from unittest.mock import MagicMock, patch

        fake_connection = MagicMock()
        fake_cursor = fake_connection.cursor.return_value.__enter__.return_value
        fake_cursor.fetchall.return_value = []
        with patch.object(world_pulse, "_ensure_schema", return_value=True):
            with patch.object(world_pulse, "_connect_db", return_value=fake_connection):
                with patch.object(world_pulse, "_release_db_connection"):
                    world_pulse._db_fetch_articles_needing_images(24)
        query = fake_cursor.execute.call_args.args[0]
        self.assertIn("fallback_ar", query)
        self.assertIn("fallback_en", query)
        self.assertIn("pexels_api", query)
        self.assertIn("unsplash_api", query)
        self.assertIn("/static/A.jpg", query)
        self.assertIn("/static/E.jpg", query)
        self.assertIn("image_safety_reviewed", query)
        self.assertIn("image_relevance_verified", query)
        self.assertIn("COALESCE(image_url, '') <> ''", query)
        self.assertEqual(
            fake_cursor.execute.call_args.args[1],
            (
                world_pulse.IMAGE_RETRY_AFTER_HOURS,
                world_pulse.IMAGE_RETRY_AFTER_HOURS,
                world_pulse.IMAGE_CACHE_MAX_AGE_SECONDS,
                24,
            ),
        )

    def test_licensed_photo_is_optimized_and_cached_to_supabase(self):
        import io
        from unittest.mock import MagicMock, patch
        from PIL import Image

        image_buffer = io.BytesIO()
        Image.new("RGB", (1800, 1000), "#5d7a9b").save(image_buffer, format="PNG")
        source_bytes = image_buffer.getvalue()

        fake_connection = MagicMock()
        fake_cursor = fake_connection.cursor.return_value.__enter__.return_value
        response_context = MagicMock()
        response_context.__enter__.return_value.read.return_value = source_bytes
        candidate = {
            "image_url": "https://upload.wikimedia.org/wikipedia/commons/test.png",
            "image_source": "wikimedia_relevant",
            "image_credit": "Example photographer",
            "image_credit_url": "https://commons.wikimedia.org/wiki/File:Test.png",
            "image_provider_url": "https://commons.wikimedia.org/wiki/File:Test.png",
            "image_license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        }

        with patch.object(world_pulse, "_image_reuse_rights_verified", return_value=True):
            with patch.object(world_pulse, "_review_news_image_safety", return_value=(True, "approved")):
                with patch.object(world_pulse, "_catalogued_image_exists", return_value=False):
                    with patch.object(world_pulse, "_ensure_schema", return_value=True):
                        with patch.object(world_pulse, "_connect_db", return_value=fake_connection):
                            with patch.object(world_pulse, "_release_db_connection"):
                                with patch.object(world_pulse, "urlopen", return_value=response_context):
                                    cached = world_pulse._cache_reusable_image(dict(candidate), {
                                        "original_title": "Wikimedia example photographer open access story",
                                        "original_summary": "A source context describing the image topic.",
                                        "category": "world",
                                        "original_language": "en",
                                    })

        self.assertTrue(cached["image_url"].startswith("/media/catalogued/"))
        self.assertEqual(cached["image_source"], "wikimedia_relevant")
        self.assertEqual(cached["image_license_url"], candidate["image_license_url"])
        fake_connection.commit.assert_called_once()
        sql, params = fake_cursor.execute.call_args.args
        self.assertIn("INSERT INTO world_pulse_catalogued_images", sql)
        self.assertEqual(params[2], "image/jpeg")
        self.assertLess(len(params[3]), 2 * 1024 * 1024)
        with Image.open(io.BytesIO(params[3])) as stored:
            self.assertEqual(stored.format, "JPEG")
            self.assertLessEqual(stored.width, 1600)
            self.assertLessEqual(stored.height, 1200)

    def test_art_institute_image_is_not_hotlinked_when_catalogue_cache_download_fails(self):
        candidate = {
            "image_url": "https://www.artic.edu/iiif/2/example/full/843,/0/default.jpg",
            "image_source": "artic_open_access",
            "image_credit": "Art Institute of Chicago",
            "image_credit_url": "https://www.artic.edu/artworks/123",
            "image_provider_url": "https://www.artic.edu/artworks/123",
            "image_license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "image_relevance_verified": True,
        }
        with patch.object(world_pulse, "_image_reuse_rights_verified", return_value=True):
            with patch.object(world_pulse, "_catalogued_image_exists", return_value=False):
                with patch.object(world_pulse, "urlopen", side_effect=OSError("remote image unavailable")):
                    result = world_pulse._cache_reusable_image(candidate, {"original_title": "A specific open access artwork", "category": "culture"})

        self.assertEqual(result["image_url"], "")
        self.assertEqual(result["image_source"], "none")
        self.assertFalse(result["image_relevance_verified"])
        self.assertEqual(result["image_license_url"], "")

    def test_uncached_art_institute_image_is_not_reused_from_old_article_row(self):
        from datetime import datetime, timezone

        row = {
            "slug": "old-museum-image",
            "source_url": "https://example.com/culture/story",
            "category": "culture",
            "source_name": "Example Culture",
            "source_domain": "example.com",
            "original_language": "en",
            "title_en": "A public-domain artwork enters a museum collection",
            "summary_en": "A museum has announced a newly catalogued public-domain artwork.",
            "content_en": "The museum has added an artwork to its public-domain collection. The item record identifies the artist and describes the work in the collection.",
            "image_url": "https://www.artic.edu/iiif/2/example/full/843,/0/default.jpg",
            "image_source": "artic_open_access",
            "image_credit": "Art Institute of Chicago",
            "image_credit_url": "https://www.artic.edu/artworks/123",
            "image_provider_url": "https://www.artic.edu/artworks/123",
            "image_license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "image_relevance_verified": True,
            "image_checked_at": datetime.now(timezone.utc),
        }
        with patch.object(world_pulse, "_control_enabled", return_value=True):
            with patch.object(world_pulse, "_search_article_image_with_variants", return_value={}) as search:
                with patch.object(world_pulse, "_generate_gemini_article_image", return_value={}):
                    result = world_pulse._resolve_article_image(row)

        search.assert_called_once()
        self.assertEqual(result["image_url"], "")
        self.assertEqual(result["image_source"], "none")

    def test_normalise_story_uses_local_illustration_for_uncached_artic_hotlink(self):
        row = {
            "slug": "culture-art-story",
            "source_url": "https://example.com/culture/art",
            "category": "culture",
            "source_name": "Example Culture",
            "source_domain": "example.com",
            "original_language": "en",
            "title_en": "A new public art exhibition opens",
            "summary_en": "A cultural institution has opened a new exhibition for visitors.",
            "content_en": "The exhibition brings together a collection of public artworks. Visitors can explore the works and their historical context at the institution.",
            "image_url": "https://www.artic.edu/iiif/2/example/full/843,/0/default.jpg",
            "image_source": "artic_open_access",
            "image_credit": "Art Institute of Chicago",
            "image_credit_url": "https://www.artic.edu/artworks/123",
            "image_provider_url": "https://www.artic.edu/artworks/123",
            "image_license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "image_relevance_verified": True,
        }
        with patch.object(world_pulse, "_publisher_requires_license", return_value=False):
            story = world_pulse._normalise_story(row, "en")

        self.assertTrue(story["image_url"].startswith("/media/editorial.svg?"))
        self.assertIn("lang=en", story["image_url"])
        self.assertIn("category=culture", story["image_url"])
        self.assertEqual(story["image_source"], "editorial_generated")
        self.assertNotIn("artic.edu/iiif", story["image_url"])

    def test_catalogued_image_route_serves_persisted_bytes_and_cache_headers(self):
        from unittest.mock import patch

        client = world_pulse.app.test_client()
        with patch.object(world_pulse, "_read_catalogued_image", return_value=(b"fake-webp-image-bytes", "image/webp")):
            response = client.get("/media/catalogued/" + "a" * 40)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content_type, "image/webp")
        self.assertEqual(response.data, b"fake-webp-image-bytes")
        self.assertIn("immutable", response.headers["Cache-Control"])



class ExpandedSourceAndImageCatalogueTests(unittest.TestCase):
    def test_priority_news_sources_are_configured_and_safely_gated(self):
        expected = {
            ("gaming", "ar", "saudigamer.com"),
            ("world", "ar", "france24.com"),
            ("politics", "ar", "spa.gov.sa"),
            ("world", "en", "cnn.com"),
            ("technology", "en", "theverge.com"),
        }
        for category, lang, domain in expected:
            self.assertIn(domain, world_pulse.CATEGORY_SOURCE_DOMAINS[category][lang])
        for domain in (
            "aljazeera.net", "aljazeera.com", "reuters.com", "apnews.com",
            "techcrunch.com", "espn.com", "sciencedaily.com", "theguardian.com",
            "saudigazette.com.sa",
        ):
            self.assertTrue(world_pulse._is_headline_only_domain(domain), domain)

    def test_base_article_recovers_a_missing_slug_after_publisher_url_resolution(self):
        # Google News URL resolution can replace the original URL and must produce a
        # fresh slug. The base builder also guards persisted queue items created before
        # this repair, which may not have a slug at all.
        raw = {
            "source_url": "https://saudigamer.com/news/example-game-update",
            "category": "gaming",
            "source_name": "Saudi Gamer",
            "source_domain": "saudigamer.com",
            "original_title": "تحديث جديد للعبة",
            "original_summary": "يتضمن الخبر تفاصيل موجزة عن التحديث الجديد للعبة.",
            "original_language": "ar",
        }
        article = world_pulse._base_article(raw)
        self.assertEqual(article["source_url"], raw["source_url"])
        self.assertEqual(article["slug"], world_pulse._slug_for_url(raw["source_url"]))
        self.assertTrue(article["slug"])

    def test_editorial_pipeline_processes_one_story_per_five_minute_tick(self):
        self.assertEqual(world_pulse.NEWS_REFRESH_MINUTES, 5)
        self.assertEqual(world_pulse.NEWS_RETRY_MINUTES, 5)
        self.assertEqual(world_pulse.NEWS_DISCOVERY_REFRESH_MINUTES, 15)
        self.assertEqual(world_pulse.MAX_QUEUE_ADDITIONS_PER_DISCOVERY, 3)
        # One article is processed per tick; the second permitted model call is a
        # fallback attempt for that same story, not a second editorial article.
        self.assertEqual(world_pulse.MAX_ARTICLES_PER_REFRESH, 1)
        self.assertEqual(world_pulse.MAX_GEMINI_API_CALLS_PER_REFRESH, 6)
        self.assertEqual(world_pulse.MAX_IMAGE_LOOKUPS_PER_REFRESH, 2)

    def test_cleveland_museum_adapter_uses_only_cc0_images_and_culture_category(self):
        import json
        from unittest.mock import MagicMock, patch

        payload = {
            "data": [
                {
                    "id": 123,
                    "title": "Historic Moon Painting",
                    "share_license_status": "Copyrighted",
                    "url": "https://www.clevelandart.org/art/123",
                    "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/123/123_web.jpg"}},
                    "creators": [],
                },
                {
                    "id": 456,
                    "title": "Moon over the City",
                    "share_license_status": "CC0",
                    "url": "https://www.clevelandart.org/art/456",
                    "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/456/456_web.jpg"}},
                    "creators": [{"description": "A. Artist"}],
                    "description": "Moonlight landscape",
                },
            ]
        }
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        with patch.object(world_pulse, "_image_search_phrase", return_value="moon city"):
            with patch.object(world_pulse, "_image_match_score", return_value=0.82):
                with patch.object(world_pulse, "urlopen", return_value=response):
                    result = world_pulse._search_cleveland_museum_image("Moon over the City", category="culture")

        self.assertEqual(result["image_source"], "cleveland_museum_open_access")
        self.assertEqual(result["image_url"], "https://openaccess-cdn.clevelandart.org/456/456_web.jpg")
        self.assertEqual(result["image_license_url"], "https://creativecommons.org/publicdomain/zero/1.0/")
        self.assertIn("clevelandart.org/art/456", result["image_provider_url"])

        with patch.object(world_pulse, "urlopen") as network:
            self.assertEqual(world_pulse._search_cleveland_museum_image("Moon over the City", category="world"), {})
            network.assert_not_called()

    def test_wellcome_adapter_requires_an_item_level_allowed_license_and_original_item_page(self):
        import json
        from unittest.mock import MagicMock, patch

        payload = {
            "results": [
                {
                    "thumbnail": {
                        "url": "https://iiif.wellcomecollection.org/image/not-open/full/800,/0/default.jpg",
                        "license": {
                            "id": "copyrighted",
                            "url": "https://example.org/copyright",
                        },
                    },
                    "source": {"id": "bad-id", "title": "Medical history"},
                },
                {
                    "thumbnail": {
                        "url": "https://iiif.wellcomecollection.org/image/open/full/800,/0/default.jpg",
                        "credit": "Example creator",
                        "license": {
                            "id": "cc-by",
                            "url": "https://creativecommons.org/licenses/by/4.0/",
                        },
                    },
                    "source": {
                        "id": "good-id",
                        "title": "Medical history illustration",
                        "subjects": [{"label": "medical history"}],
                    },
                },
            ]
        }
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        with patch.object(world_pulse, "_image_search_phrase", return_value="medical history"):
            with patch.object(world_pulse, "_image_match_score", return_value=0.75):
                with patch.object(world_pulse, "urlopen", return_value=response):
                    result = world_pulse._search_wellcome_open_access_image("medical history", category="science")

        self.assertEqual(result["image_source"], "wellcome_open_access")
        self.assertEqual(result["image_license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(result["image_credit"], "Example creator")
        self.assertEqual(result["image_provider_url"], "https://wellcomecollection.org/works/good-id")

        with patch.object(world_pulse, "urlopen") as network:
            self.assertEqual(world_pulse._search_wellcome_open_access_image("medical history", category="world"), {})
            network.assert_not_called()


class NewImageProviderPersistenceTests(unittest.TestCase):
    def test_cleveland_and_wellcome_images_can_be_cached_only_from_their_official_hosts(self):
        import io
        from unittest.mock import MagicMock, patch
        from PIL import Image

        image_buffer = io.BytesIO()
        Image.new("RGB", (800, 500), "#526b81").save(image_buffer, format="PNG")
        image_bytes = image_buffer.getvalue()

        fixtures = (
            {
                "image_url": "https://openaccess-cdn.clevelandart.org/123/123_web.jpg",
                "image_source": "cleveland_museum_open_access",
                "image_license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            },
            {
                "image_url": "https://iiif.wellcomecollection.org/image/test/full/800,/0/default.jpg",
                "image_source": "wellcome_open_access",
                "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            },
        )
        for candidate in fixtures:
            with self.subTest(provider=candidate["image_source"]):
                fake_connection = MagicMock()
                response = MagicMock()
                response.__enter__.return_value.read.return_value = image_bytes
                result = dict(candidate, image_credit="Creator", image_credit_url="https://example.org/item",
                              image_provider_url="https://example.org/item")

                with patch.object(world_pulse, "_image_reuse_rights_verified", return_value=True):
                    with patch.object(world_pulse, "_review_news_image_safety", return_value=(True, "approved")):
                        with patch.object(world_pulse, "_catalogued_image_exists", return_value=False):
                            with patch.object(world_pulse, "_ensure_schema", return_value=True):
                                with patch.object(world_pulse, "_connect_db", return_value=fake_connection):
                                    with patch.object(world_pulse, "_release_db_connection"):
                                        with patch.object(world_pulse, "urlopen", return_value=response):
                                            cached = world_pulse._cache_reusable_image(result, {
                                                "original_title": "Relevant open access artwork or image",
                                                "category": "culture", "original_language": "en",
                                            })

                self.assertTrue(cached["image_url"].startswith("/media/catalogued/"))
                self.assertEqual(cached["image_source"], candidate["image_source"])
                fake_connection.commit.assert_called_once()
                sql, _params = fake_connection.cursor.return_value.__enter__.return_value.execute.call_args.args
                self.assertIn("INSERT INTO world_pulse_catalogued_images", sql)

    def test_new_image_catalogue_sources_are_in_the_trusted_allowlist(self):
        self.assertIn("cleveland_museum_open_access", world_pulse.TRUSTED_REUSABLE_IMAGE_SOURCES)
        self.assertIn("wellcome_open_access", world_pulse.TRUSTED_REUSABLE_IMAGE_SOURCES)
        self.assertIn("smithsonian_open_access", world_pulse.TRUSTED_REUSABLE_IMAGE_SOURCES)
        self.assertEqual(
            world_pulse._image_provider_label("cleveland_museum_open_access"),
            "Cleveland Museum of Art (CC0 artwork)",
        )
        self.assertEqual(
            world_pulse._image_provider_label("wellcome_open_access"),
            "Wellcome Collection (CC0 / CC BY image)",
        )



    def test_legacy_rows_with_english_text_mislabelled_as_arabic_are_rejected(self):
        mislabeled_title = {
            "category": "world",
            "original_language": "ar",
            "source_domain": "alghad.com",
            "source_name": "Alghad",
            "title_ar": "General news - AP News",
            "summary_ar": "This is an English publisher description.",
            "content_ar": "This report continues in English and was incorrectly marked as Arabic.",
        }
        self.assertFalse(world_pulse._row_allowed_on_language_site(mislabeled_title, "ar"))

        mismatched_summary = dict(
            mislabeled_title,
            title_ar="تطورات جديدة في السياسة المحلية",
            summary_ar="This is still an English summary.",
            content_ar="تفاصيل عربية عن الخبر مع سياق إضافي مستند إلى المقتطف المتاح.",
        )
        self.assertFalse(world_pulse._row_allowed_on_language_site(mismatched_summary, "ar"))

    def test_complete_translation_is_usable_in_combined_feed_but_bad_translation_falls_back(self):
        row = {
            "category": "technology",
            "original_language": "en",
            "source_domain": "theverge.com",
            "source_name": "The Verge",
            "title_en": "New technology policy announced",
            "summary_en": "The company announced a policy update for its technology product.",
            "content_en": "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open.",
            "title_ar": "الإعلان عن سياسة تقنية جديدة",
            "summary_ar": "أعلنت الشركة تحديثاً للسياسة المتعلقة بمنتجها التقني.",
            "content_ar": "توضح المادة المنشورة أن التطور المعلن يرتبط بخطوة محددة يعمل عليها الفريق المعني، وتشرح المعلومات المتاحة الهدف المباشر من هذه الخطوة وما الذي سيجري في المرحلة التالية. ويعرض التقرير الوقائع التي ذكرها الناشر، ويفصل بين ما تم تأكيده وما لا يزال قيد الدراسة، من دون إضافة تواريخ أو أرقام أو تصريحات لم يوردها المصدر. كما يبيّن السياق الذي قدمته الجهة المعنية، والجهات المذكورة في الخبر، وطبيعة الإجراءات التي جرى الإعلان عنها. وتشير المادة إلى أن تفاصيل إضافية قد تصدر بعد استكمال المراجعة المحددة، لكنها لا تقدم موعداً نهائياً أو نتيجة لم تعلن بعد. لذلك يقتصر هذا العرض على المعلومات الواردة في النص الأصلي، ويوضح حدود ما تسمح به البيانات المتاحة للقارئ، ويشرح النقاط المؤكدة بصورة مرتبة ومباشرة دون أن ينسب إلى المصدر معلومات لم يذكرها.",
        }
        self.assertTrue(world_pulse._row_allowed_on_language_site(row, "ar"))
        translated = world_pulse._normalise_story(row, "ar")
        self.assertEqual(translated["display_language"], "ar")
        self.assertFalse(translated["translation_fallback"])

        malformed = dict(row, content_ar=row["content_en"])
        self.assertTrue(world_pulse._row_allowed_on_language_site(malformed, "ar"))
        fallback = world_pulse._normalise_story(malformed, "ar")
        self.assertEqual(fallback["display_language"], "en")
        self.assertTrue(fallback["translation_fallback"])

    def test_category_stock_photo_fallback_is_not_part_of_image_search(self):
        variants = world_pulse._image_search_query_variants(
            "New gaming hardware adds a feature",
            "The publisher describes a new feature for gaming hardware.",
            "gaming",
        )
        self.assertEqual(len(variants), 2)
        self.assertFalse(any("controller gaming setup" in query.casefold() for query in variants))
        self.assertFalse(any("sports stadium" in query.casefold() for query in variants))

if __name__ == "__main__":
    unittest.main()
