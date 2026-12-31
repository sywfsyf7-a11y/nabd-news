"""Behavioral regressions for discovery fairness and source-grounded AI recovery."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import app as news
import public_api_v1


EXCERPT = (
    "The agency said its research team will map the asteroid's surface and measure its composition "
    "before choosing a sequence of closer observations. Engineers are preparing the instruments "
    "and reviewing the submitted data. The mission team will release further milestones after "
    "the scheduled assessment. The source describes the announced tasks, distinguishes the "
    "confirmed plan from steps still under study, and does not provide a launch date, final "
    "operating schedule or numerical estimate for the project."
)
AR_EXCERPT = (
    "أعلنت الجهة المسؤولة أن الفريق سيبدأ المرحلة التالية من المشروع بعد مراجعة البيانات "
    "والنتائج المنشورة، وأوضحت أن العمل يشمل دراسة التفاصيل الفنية وإعداد الأدوات المطلوبة "
    "ومتابعة الإجراءات المتفق عليها. وسيُنشر تحديث جديد بعد انتهاء التقييم المحدد، بينما لم "
    "يتضمن البيان موعداً نهائياً لإكمال المشروع أو تقديراً لنتائجه، واقتصرت المعلومات على "
    "الخطوات التي جرى الإعلان عنها رسمياً."
)


def candidate(name: str, language: str = "en", category: str = "world", age_minutes: int = 0):
    domain = "aawsat.com" if language == "ar" else "euronews.com"
    return {
        "slug": name, "source_url": f"https://{domain}/{name}", "source_domain": domain,
        "source_name": "Asharq Al-Awsat" if language == "ar" else "Euronews",
        "category": category, "original_language": language,
        "original_title": "الفريق يعلن خطوات المشروع الجديدة" if language == "ar" else "Agency outlines the next mission phase",
        "original_summary": AR_EXCERPT if language == "ar" else EXCERPT,
        "published_at": datetime.now(timezone.utc) - timedelta(minutes=age_minutes),
    }


class DiscoveryFairnessTests(unittest.TestCase):
    def test_real_excerpt_wins_over_newer_google_headline_before_lane_cap(self):
        rich = candidate("publisher-report", age_minutes=12)
        wrapper = dict(rich, source_url="https://news.google.com/rss/articles/wrapper", original_summary=rich["original_title"], published_at=datetime.now(timezone.utc))
        other_thin = dict(wrapper, source_url="https://news.google.com/rss/articles/other", original_title="Officials release a separate brief update")
        with (
            patch.object(news, "CATEGORY_NAMES", {"world": {"ar": "العالم", "en": "World"}}),
            patch.object(news, "CATEGORY_SOURCE_DOMAINS", {"world": {"ar": [], "en": ["euronews.com"]}}),
            patch.object(news, "PRIORITY_SOURCE_DOMAINS", {}),
            patch.object(news, "DIRECT_RSS_FEEDS", ()),
            patch.object(news, "RSS_CANDIDATES_PER_CATEGORY", 1),
            patch.object(news, "_prime_source_control_cache"),
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_classify_story", side_effect=lambda title, excerpt, fallback, domain: fallback),
            patch.object(news, "_parse_feed_task", return_value=("world", "en", [wrapper, other_thin, rich])),
        ):
            collected = news._collect_rss_articles()
        self.assertEqual([row["source_url"] for row in collected], [rich["source_url"]])

    def test_newest_english_stories_cannot_exclude_available_arabic_from_three_slots(self):
        incoming = [candidate(f"en-{i}", age_minutes=i) for i in range(8)]
        incoming += [candidate("ar-first", "ar", age_minutes=70), candidate("ar-next", "ar", age_minutes=80)]
        ranked = news._rank_news_queue_candidates(incoming, [], last_admitted_language="en")
        self.assertEqual([row["original_language"] for row in ranked[:3]], ["ar", "en", "ar"])
        self.assertEqual(ranked[0]["slug"], "ar-first")
        self.assertEqual(ranked[1]["slug"], "en-0")

    def test_category_lanes_balance_within_language_without_discarding_candidates(self):
        incoming = [candidate("science-1", category="science"), candidate("science-2", category="science", age_minutes=1), candidate("sport", category="sports", age_minutes=4)]
        ranked = news._rank_news_queue_candidates(incoming, [])
        self.assertEqual([row["slug"] for row in ranked], ["science-1", "sport", "science-2"])
        self.assertEqual(len(ranked), len(incoming))

    def test_pending_language_backlog_gets_no_extra_priority(self):
        incoming = [candidate("ar", "ar"), candidate("en-1"), candidate("en-2")]
        pending = [candidate(f"queued-ar-{i}", "ar") for i in range(3)]
        ranked = news._rank_news_queue_candidates(incoming, pending)
        self.assertEqual([row["original_language"] for row in ranked[:2]], ["en", "en"])

    def test_pending_queue_rechecks_age_source_switch_and_host(self):
        fresh = candidate("fresh")
        old = candidate("old", age_minutes=(news.RSS_MAX_AGE_HOURS + 1) * 60)
        disabled = candidate("disabled", "ar")
        mismatched = dict(fresh, source_url="https://untrusted.invalid/story")
        with patch.object(news, "_control_enabled", side_effect=lambda key, default: "aawsat.com" not in key):
            kept = news._clean_pending_news_queue([old, disabled, mismatched, fresh], set())
        self.assertEqual([row["slug"] for row in kept], ["fresh"])

    def test_language_cursors_survive_queue_storage_roundtrip(self):
        state = {"items": [candidate("queued")], "discovered_at": datetime.now(timezone.utc).isoformat(), "last_admitted_language": "en", "last_published_language": "ar"}
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        with patch.object(news, "_ensure_schema", return_value=True), patch.object(news, "_connect_db", return_value=connection), patch.object(news, "_release_db_connection"):
            self.assertTrue(news._save_persisted_news_queue(state))
            saved_json = cursor.execute.call_args.args[1][1]
            cursor.fetchone.return_value = (saved_json,)
            loaded = news._load_persisted_news_queue()
        self.assertEqual(loaded["last_published_language"], "ar")
        self.assertEqual(loaded["last_admitted_language"], "en")
        self.assertEqual(loaded["items"][0]["source_url"], state["items"][0]["source_url"])


class EditorialEvidenceTests(unittest.TestCase):
    def test_saved_source_evidence_stays_distinct_from_rewritten_copy(self):
        raw = candidate("fresh")
        article = news._base_article(raw)
        article.update(title_en="Edited headline", summary_en="An editor's shorter summary", content_en="Edited report")
        restored = news._raw_from_stored_article(article)
        self.assertEqual(restored["original_title"], raw["original_title"])
        self.assertEqual(restored["original_summary"], EXCERPT)
        self.assertTrue(restored["_source_evidence_available"])

    def test_archive_summary_is_never_used_as_unverified_source_evidence(self):
        legacy = news._base_article(candidate("old"))
        legacy.pop("source_excerpt")
        legacy.pop("source_excerpt_captured_at")
        legacy["summary_en"] = EXCERPT
        legacy["content_en"] = "Short draft"
        with patch.object(news, "_db_fetch_articles_needing_editorial", return_value=[legacy]):
            batch, keys = news._select_news_publication_batch([])
        self.assertEqual(batch, [])
        self.assertEqual(keys, set())

    def test_complete_native_report_does_not_retry_for_missing_optional_translation(self):
        complete = news._base_article(candidate("complete"))
        complete["summary_en"] = "Engineers are preparing the instruments while the mission team completes its next assessment."
        complete["content_en"] = EXCERPT
        self.assertTrue(news._has_useful_article_details(complete))
        self.assertEqual(complete["content_ar"], "")
        with patch.object(news, "_db_fetch_articles_needing_editorial", return_value=[complete]):
            batch, _keys = news._select_news_publication_batch([])
        self.assertEqual(batch, [])

    def test_partial_gemini_batch_keeps_valid_fresh_story_and_closes_client(self):
        valid = {
            "index": 0, "title_en": "Mission team details the next scientific phase",
            "summary_en": "Engineers are preparing instruments while researchers arrange the next sequence of observations.",
            "content_en": EXCERPT, "title_ar": "", "summary_ar": "", "content_ar": "",
        }
        incomplete = dict(valid, index=1, content_en="The source gives no further detail.")
        response = SimpleNamespace(parsed={"stories": [valid, incomplete]}, text="", candidates=[])
        client = MagicMock()
        client.models.generate_content.return_value = response
        with (
            patch.object(news, "GEMINI_API_KEYS", ("test-key",)),
            patch.object(news, "GEMINI_API_KEY", "test-key"),
            patch.object(news, "_shared_gemini_cooldown_remaining", return_value=(0, "")),
            patch.object(news, "_persist_shared_gemini_cooldown") as cooldown,
            patch.object(news.genai, "Client", return_value=client),
        ):
            result = news._translate_batch([candidate("fresh"), candidate("old")])
        self.assertEqual(set(result), {0})
        self.assertEqual(result[0]["content_en"], EXCERPT)
        self.assertEqual(result[0]["content_origin_en"], "ai_assisted")
        self.assertEqual(result[0]["content_origin_ar"], "unknown")
        client.models.generate_content.assert_called_once()
        client.close.assert_called_once()
        cooldown.assert_not_called()


class RefreshIntegrationTests(unittest.TestCase):
    def _patch_refresh(self, stack: ExitStack, queue_state, incoming):
        patches = {
            "_ensure_schema": True, "_run_content_quality_audit_once": None,
            "_repair_legacy_source_links": 0, "_load_persisted_news_queue": queue_state,
            "_db_existing_source_keys": set(), "_collect_rss_articles": incoming,
            "_capture_rss_source_evidence": 0, "_repair_existing_articles_from_rss": 0,
            "_db_fetch_articles_needing_editorial": [], "_db_fetch_all": [],
            "_backfill_missing_article_images": 0, "_control_enabled": True,
            "_defer_editorial_retries": None, "_remember_articles": None,
            "_enrich_article_images": None, "_avoid_repeated_news_photos": None,
            "_db_update_article_images": 0,
        }
        for name, value in patches.items():
            stack.enter_context(patch.object(news, name, return_value=value))
        stack.enter_context(patch.object(news, "_MEMORY_ARTICLES", {}))
        stack.enter_context(patch.object(news, "_LAST_REFRESH_STATE", "idle"))

    def test_thin_google_metadata_is_filtered_before_network_redirect_lookups(self):
        thin = [dict(candidate(f"thin-{i}"), source_url=f"https://news.google.com/rss/articles/{i}", original_summary="A short teaser") for i in range(30)]
        state = {"items": [], "discovered_at": ""}
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"REFRESH_LOCK_FILE": os.path.join(folder, "refresh.lock")}))
            self._patch_refresh(stack, state, thin)
            stack.enter_context(patch.object(news, "_save_persisted_news_queue", return_value=True))
            resolver = stack.enter_context(patch.object(news, "_resolve_google_news_article_url"))
            translate = stack.enter_context(patch.object(news, "_translate_batch"))
            news._refresh_news_job()
        resolver.assert_not_called()
        translate.assert_not_called()
        self.assertEqual(state["items"], [])

    def test_last_publication_cursor_overrides_publisher_timestamp_order(self):
        state = {"items": [candidate("ar-pending", "ar"), candidate("en-pending")], "discovered_at": datetime.now(timezone.utc).isoformat(), "last_published_language": "ar"}
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"REFRESH_LOCK_FILE": os.path.join(folder, "refresh.lock")}))
            self._patch_refresh(stack, state, [])
            stack.enter_context(patch.object(news, "_db_fetch_all", return_value=[dict(candidate("latest-source-en"), original_language="en", fetched_at=datetime.now(timezone.utc))]))
            stack.enter_context(patch.object(news, "_save_persisted_news_queue", return_value=True))
            stack.enter_context(patch.object(news, "_translate_batch", return_value={}))
            save = stack.enter_context(patch.object(news, "_db_upsert_many", return_value=True))
            news._refresh_news_job()
        self.assertEqual(save.call_args.args[0][0]["original_language"], "en")
        self.assertEqual(state["last_published_language"], "en")
        self.assertEqual([row["original_language"] for row in state["items"]], ["ar"])


class SourceClassificationTests(unittest.TestCase):
    def setUp(self):
        public_api_v1.invalidate_public_api_cache()

    def sky_sports_item(self):
        return {
            **candidate("story-7236bbb2746dd71e6a", "ar", "politics"),
            "source_domain": "skynewsarabia.com", "source_name": "Sky News Arabia",
            "source_url": "https://www.skynewsarabia.com/sport/1914929-الأهلي-المصري-يتعاقد-محمد-عبد-الناصر-لخمسة-مواسم",
            "original_title": "الأهلي المصري يتعاقد مع محمد عبد الناصر لخمسة مواسم",
        }

    def test_sky_news_sports_path_corrects_weak_title_and_conflicting_excerpt(self):
        row = news._base_article(self.sky_sports_item())
        for host in ("skynewsarabia.com", "www.skynewsarabia.com"):
            for path in ("sport", "sports"):
                for recorded_domain in ("skynewsarabia.com", ""):
                    with self.subTest(host=host, path=path, recorded_domain=recorded_domain):
                        changed = {**row, "source_url": f"https://{host}/{path}/1914929-story",
                                   "source_domain": recorded_domain, "source_name": "",
                                   "summary_ar": "الحكومة والبرلمان والانتخابات والسياسة الدولية"}
                        self.assertEqual(news._display_category(changed, "ar"), "sports")
        self.assertEqual(news._display_category({**row, "source_url": "", "title_ar": "رياضة كرة القدم ومباريات الدوري"}, "ar"), "sports")

    def test_sky_news_path_signal_rejects_lookalikes_wrong_hosts_and_language(self):
        row = news._base_article(self.sky_sports_item())
        urls = (
            "https://www.skynewsarabia.com.evil.test/sport/1914929-story",
            "https://notskynewsarabia.com/sports/1914929-story",
            "https://skynewsarabia.com@evil.test/sport/1914929-story",
            "https://other.example/sport/1914929-story",
            "https://www.skynewsarabia.com/politics/story?next=/sport/1914929",
            "https://www.skynewsarabia.com/sporting/story",
            "ftp://www.skynewsarabia.com/sport/1914929-story",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(news._publisher_section_category(url, "skynewsarabia.com", "ar"), "")
                self.assertEqual(news._display_category({**row, "source_url": url}, "ar"), "politics")
        self.assertEqual(news._publisher_section_category(row["source_url"], "aawsat.com", "ar"), "")
        self.assertEqual(news._publisher_section_category(row["source_url"], "skynewsarabia.com", "en"), "")
        self.assertFalse(news._source_domain_for_category("sports", "en", "skynewsarabia.com"))

    def test_sky_news_politics_path_keeps_political_report_in_politics(self):
        row = news._base_article(self.sky_sports_item())
        row.update(source_url="https://www.skynewsarabia.com/politics/1914930-report",
                   title_ar="الحكومة تعلن إجراءات جديدة للانتخابات البرلمانية", summary_ar="")
        self.assertEqual(news._display_category(row, "ar"), "politics")

    def test_sky_news_mixed_rss_places_sport_path_in_sports_during_ingestion(self):
        item = self.sky_sports_item()

        def parse_feed(category, lang, group):
            is_sky_feed = category == "politics" and lang == "ar" and group[:2] == (news.DIRECT_RSS_SENTINEL, "skynewsarabia.com")
            return category, lang, [dict(item)] if is_sky_feed else []

        with (
            patch.object(news, "_prime_source_control_cache"),
            patch.object(news, "_load_source_operations"),
            patch.object(news, "_persist_source_operations"),
            patch.object(news, "_control_enabled", return_value=True),
            patch.object(news, "_parse_feed_task", side_effect=parse_feed),
        ):
            rows = news._collect_rss_articles()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["category"], "sports")
        self.assertEqual(rows[0]["original_language"], "ar")
        self.assertEqual(rows[0]["source_url"], item["source_url"])

    def test_sky_news_sports_article_has_matching_html_and_api_category(self):
        row = news._base_article(self.sky_sports_item())
        row["summary_ar"] = "يستعرض هذا التقرير التجريبي تفاصيل الإعلان الوارد من المصدر والخطوات المرتبطة به ضمن الفترة المحددة."
        row["content_ar"] = AR_EXCERPT
        client = news.app.test_client()
        with (
            patch.dict(news._DISPLAY_STORIES_CACHE, {}, clear=True),
            patch.object(news, "_read_shared_display_cache", return_value=None),
            patch.object(news, "_db_fetch_article_by_slug", return_value=row),
            patch.object(news, "_db_fetch_related_articles", return_value=[]),
            patch.object(news, "_db_fetch_all", return_value=[row]),
        ):
            html_response = client.get(f"/article/{row['slug']}?lang=ar")
            api_response = client.get(f"/api/v1/articles/{row['slug']}?lang=ar")
            sports_response = client.get("/api/v1/articles?lang=ar&category=sports")
            english_response = client.get(f"/api/v1/articles/{row['slug']}?lang=en")
        self.assertEqual(html_response.status_code, 200)
        self.assertRegex(
            html_response.get_data(as_text=True),
            r'<a href="[^"]*category=sports[^"]*" class="inline-flex rounded-full bg-white[^"]*">'
            + news.CATEGORY_NAMES["sports"]["ar"] + r"</a>",
        )
        self.assertEqual(api_response.status_code, 200)
        self.assertEqual(api_response.get_json()["category_slug"], "sports")
        self.assertEqual(api_response.get_json()["category_label"], news.CATEGORY_NAMES["sports"]["ar"])
        self.assertEqual([entry["slug"] for entry in sports_response.get_json()["items"]], [row["slug"]])
        self.assertEqual(english_response.status_code, 404)
        self.assertEqual(row["category"], "politics", "Display correction must not overwrite the archived row")

    def test_sky_news_avalanche_report_uses_world_category(self):
        # Exact title observed on the deployed story, originally filed as politics.
        title = "انهيار جليدي يدفن قرية في كشمير ويخلف عشرات الضحايا"
        self.assertEqual(news._classify_story(title, "", "politics", "skynewsarabia.com"), "world")
        article = {
            "slug": "story-7b7605acf84846558b", "title_ar": title, "summary_ar": "",
            "original_language": "ar", "source_name": "Sky News Arabia",
        }
        for stored_category in ("politics", "world"):
            for domain in ("skynewsarabia.com", ""):
                with self.subTest(stored_category=stored_category, domain=domain):
                    row = {**article, "category": stored_category, "source_domain": domain}
                    self.assertEqual(news._display_category(row, "ar"), "world")

    def test_market_declines_do_not_match_natural_disaster_phrases(self):
        for title in (
            "انهيار السوق مع تراجع الأسهم وخسائر المستثمرين",
            "تراجع الأسهم بعد إعلان نتائج الشركات",
            "انهيار سعر السهم بعد إعلان خسائر الشركة",
        ):
            with self.subTest(title=title):
                row = {
                    "title_ar": title, "summary_ar": "", "original_language": "ar",
                    "source_domain": "skynewsarabia.com", "category": "economy",
                }
                self.assertEqual(news._display_category(row, "ar"), "economy")
        for title in ("Stock market collapse follows declining shares", "Shares fall as companies report earnings"):
            with self.subTest(title=title):
                self.assertEqual(news._classify_story(title, "", "economy"), "economy")
        for title in ("كارثة طبيعية تتسبب في إخلاء قرية", "Snow avalanche buries a mountain village", "Natural disaster forces village evacuations"):
            with self.subTest(title=title):
                self.assertEqual(news._classify_story(title, "", "politics"), "world")

    def test_sky_news_business_report_keeps_economy_category_despite_president_subject(self):
        # Exact headline and summary observed in the deployed related-story list.
        # Classification already recognized the topic; the politics-only source
        # allowlist used to override it when building the public presentation.
        article = {
            "slug": "story-e92e57ecb1394e201b",
            "title_ar": "الرئيس الصيني يتوقع نمو اقتصاد بلاده 4.6 بالمئة في 2026",
            "summary_ar": "أعلن الرئيس شي جين بينغ عن تحقيق أهداف التنمية الاقتصادية لعام 2026، متوقعاً نمواً بنسبة 4.6 بالمئة بفضل قطاعي التكنولوجيا والصادرات.",
            "original_language": "ar", "source_name": "Sky News Arabia",
            "source_url": "https://www.skynewsarabia.com/business/1914902-الرئيس-الصيني-يتوقع-نمو-اقتصاد-بلاده-4-6-بالمئة-2026",
        }
        for stored_category in ("economy", "politics"):
            for domain in ("skynewsarabia.com", ""):
                with self.subTest(stored_category=stored_category, domain=domain):
                    row = {**article, "category": stored_category, "source_domain": domain}
                    self.assertEqual(news._display_category(row, "ar"), "economy")

    def test_diplomacy_and_football_do_not_remain_in_wrong_culture_feed(self):
        self.assertEqual(news._classify_story("السفير الأميركي يرحب بتخلي تركيا عن منظومة «إس-400»", "", "culture", "aawsat.com"), "politics")
        self.assertEqual(news._classify_story("قلق في ريال مدريد بشأن إصابة كورتوا", "", "culture", "aawsat.com"), "sports")

    def test_specific_club_and_human_rights_topics_correct_legacy_culture_rows(self):
        examples = (
            ("تعيين بوبوفيتش مدرباً لنادي أولسان الكوري", "sports"),
            ("لابورتا يتطلع لتتويج برشلونة أوروبياً في 2027", "sports"),
            ("تصعيد الانتهاكات في الضفة الغربية حسب أرقام بتسيلم", "politics"),
        )
        for title, expected in examples:
            with self.subTest(title=title):
                row = {
                    "category": "culture", "source_domain": "aawsat.com",
                    "source_name": "Asharq Al-Awsat", "original_language": "ar",
                    "title_ar": title, "summary_ar": "",
                }
                self.assertEqual(news._display_category(row, "ar"), expected)
        # A geographic location without that rights context does not override art.
        self.assertEqual(news._classify_story("معرض فني جديد في الضفة الغربية", "", "culture", "aawsat.com"), "culture")

    def test_arabic_ship_word_does_not_count_as_art_keyword(self):
        self.assertEqual(news._classify_story("تراجع حركة السفن التجارية", "السفن توقفت بعد إعلان الإجراءات الجديدة.", "world", "aawsat.com"), "world")

    def test_mobile_category_filter_uses_same_correction_as_website(self):
        row = news._base_article(candidate("diplomacy", "ar", "culture"))
        row["title_ar"] = "السفير الأميركي يرحب بتخلي تركيا عن منظومة «إس-400»"
        with news.app.test_request_context("/api/v1/articles?lang=ar"), patch.object(news, "_db_fetch_all", return_value=[row]):
            politics = public_api_v1._list_api_articles("ar", category="politics")
            culture = public_api_v1._list_api_articles("ar", category="culture")
        self.assertEqual(len(politics), 1)
        self.assertEqual(politics[0]["category_slug"], "politics")
        self.assertEqual(culture, [])
        self.assertEqual(row["category"], "culture", "normalization must not mutate another request's cached row")


if __name__ == "__main__":
    unittest.main()
