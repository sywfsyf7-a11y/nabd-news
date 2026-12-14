"""Regression tests for the production reliability fixes in the newsroom pipeline."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import app as world_pulse


VALID_AR_BODY = "توضح المادة المنشورة أن التطور المعلن يرتبط بخطوة محددة يعمل عليها الفريق المعني، وتشرح المعلومات المتاحة الهدف المباشر من هذه الخطوة وما الذي سيجري في المرحلة التالية. ويعرض التقرير الوقائع التي ذكرها الناشر، ويفصل بين ما تم تأكيده وما لا يزال قيد الدراسة، من دون إضافة تواريخ أو أرقام أو تصريحات لم يوردها المصدر. كما يبيّن السياق الذي قدمته الجهة المعنية، والجهات المذكورة في الخبر، وطبيعة الإجراءات التي جرى الإعلان عنها. وتشير المادة إلى أن تفاصيل إضافية قد تصدر بعد استكمال المراجعة المحددة، لكنها لا تقدم موعداً نهائياً أو نتيجة لم تعلن بعد. لذلك يقتصر هذا العرض على المعلومات الواردة في النص الأصلي، ويوضح حدود ما تسمح به البيانات المتاحة للقارئ، ويشرح النقاط المؤكدة بصورة مرتبة ومباشرة دون أن ينسب إلى المصدر معلومات لم يذكرها."
VALID_EN_BODY = "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open."


class StructuredEditorialResponseTests(unittest.TestCase):
    def test_parses_fenced_structured_json(self):
        value = {"stories": [{"index": 0, "title_en": "Headline"}]}
        parsed = world_pulse._parse_editorial_response_text(
            "```json\n" + json.dumps(value) + "\n```"
        )
        self.assertEqual(parsed[0]["title_en"], "Headline")

    def test_recovers_valid_story_json_after_a_short_preamble(self):
        value = {"stories": [{"index": 0, "content_en": "Text with a } brace"}]}
        parsed = world_pulse._parse_editorial_response_text(
            "Here is the result:\n" + json.dumps(value)
        )
        self.assertEqual(parsed[0]["content_en"], "Text with a } brace")

    def test_rejects_empty_or_malformed_model_output(self):
        with self.assertRaises(world_pulse._InvalidEditorialResponse):
            world_pulse._parse_editorial_response_text("")

        with self.assertRaises(world_pulse._InvalidEditorialResponse):
            world_pulse._parse_editorial_response_text("not JSON")

    def test_image_query_uses_english_anchors_for_known_arabic_entities(self):
        query = world_pulse._english_image_anchor_query(
            "روسيا وأوكرانيا تبحثان اتفاقاً جديداً",
            "اجتماع مسؤولين في أوكرانيا",
        )
        self.assertIn("Russia", query)
        self.assertIn("Ukraine", query)

    def test_long_title_can_match_a_distinctive_named_entity(self):
        self.assertGreater(
            world_pulse._image_match_score(
                "Ukraine officials hold talks amid a new regional security proposal",
                "Ukraine officials meet at a regional summit",
            ),
            0,
        )
        self.assertEqual(
            world_pulse._image_match_score("Trump tariff China", "China city skyline"),
            0.0,
        )

    def test_gemini_invalid_json_tries_fallback_model(self):
        story = {
            "index": 0,
            "title_ar": "عنوان عربي واضح",
            "title_en": "A clear English headline",
            "summary_ar": "هذا ملخص عربي مستقل يتضمن تفاصيل تدعمها المادة الأصلية.",
            "summary_en": "This is a distinct English summary grounded in the original source material.",
            "content_ar": VALID_AR_BODY,
            "content_en": VALID_EN_BODY,
        }
        fake_client = MagicMock()
        fake_client.models.generate_content.side_effect = [
            SimpleNamespace(text="not JSON"),
            SimpleNamespace(text=json.dumps({"stories": [story]}, ensure_ascii=False)),
        ]
        article = {
            "source_url": "https://example.test/story",
            "source_name": "Example News",
            "category": "world",
            "original_title": "A verified headline",
            "original_summary": "A concise publisher excerpt with enough context.",
            "original_language": "en",
        }
        with patch.object(world_pulse.genai, "Client", return_value=fake_client):
            with patch.object(world_pulse, "GEMINI_API_KEY", "test-key"):
                with patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")):
                    with patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True):
                        result = world_pulse._translate_batch([article])

        self.assertEqual(result[0]["title_en"], "A clear English headline")
        self.assertEqual(fake_client.models.generate_content.call_count, 2)
        self.assertEqual(
            fake_client.models.generate_content.call_args_list[0].kwargs["model"],
            world_pulse.GEMINI_MODEL,
        )
        self.assertEqual(
            fake_client.models.generate_content.call_args_list[1].kwargs["model"],
            world_pulse.GEMINI_FALLBACK_MODEL_2,
        )



    def test_configured_gemini_keys_include_all_six_numbered_fallbacks(self):
        environment = {
            "GEMINI_API_KEY_1": "key-one",
            "GEMINI_API_KEY_2": "key-two",
            "GEMINI_API_KEY_3": "key-three",
            "GEMINI_API_KEY_4": "key-four",
            "GEMINI_API_KEY_5": "key-five",
            "GEMINI_API_KEY_6": "key-six",
            "GEMINI_API_KEY_BACKUP": "legacy-backup",
        }
        self.assertEqual(
            world_pulse._configured_gemini_api_keys(environment),
            (
                "key-one", "key-two", "key-three", "key-four", "key-five",
                "key-six", "legacy-backup",
            ),
        )

    def test_gemini_editorial_tries_six_configured_keys_until_one_succeeds(self):
        story = {
            "index": 0,
            "title_ar": "عنوان عربي واضح",
            "title_en": "A clear English headline",
            "summary_ar": "هذا ملخص عربي مستقل يتضمن تفاصيل تدعمها المادة الأصلية.",
            "summary_en": "This is a distinct English summary grounded in the original source material.",
            "content_ar": VALID_AR_BODY,
            "content_en": VALID_EN_BODY,
        }

        class AuthenticationError(Exception):
            status_code = 401

        keys = tuple(f"key-{index}" for index in range(1, 7))
        rejected_clients = [MagicMock() for _ in range(5)]
        for client in rejected_clients:
            client.models.generate_content.side_effect = AuthenticationError("invalid API credentials")
        accepted_client = MagicMock()
        accepted_client.models.generate_content.return_value = SimpleNamespace(
            text=json.dumps({"stories": [story]}, ensure_ascii=False)
        )
        clients = [*rejected_clients, accepted_client]
        attempted_keys = []

        def make_client(*, api_key, http_options):
            attempted_keys.append(api_key)
            return clients[len(attempted_keys) - 1]

        article = {
            "source_url": "https://example.test/story",
            "source_name": "Example News",
            "category": "world",
            "original_title": "A verified headline",
            "original_summary": "A concise publisher excerpt with enough context.",
            "original_language": "en",
        }
        with patch.object(world_pulse.genai, "Client", side_effect=make_client):
            with patch.object(world_pulse, "GEMINI_API_KEYS", keys):
                with patch.object(world_pulse, "GEMINI_API_KEY", keys[0]):
                    with patch.object(world_pulse, "MAX_GEMINI_API_CALLS_PER_REFRESH", 6):
                        with patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")):
                            with patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True):
                                result = world_pulse._translate_batch([article])

        self.assertEqual(result[0]["title_en"], "A clear English headline")
        self.assertEqual(tuple(attempted_keys), keys)
        for client in rejected_clients:
            client.models.generate_content.assert_called_once()
        accepted_client.models.generate_content.assert_called_once()

class PersistentArchiveStabilityTests(unittest.TestCase):
    def test_database_outage_uses_last_successful_archive_snapshot(self):
        snapshot = [
            {"slug": "saved-story", "source_url": "https://example.test/saved-story"}
        ]
        with patch.object(world_pulse, "_DB_ARTICLES_CACHE", snapshot):
            with patch.object(world_pulse, "_DB_ARTICLES_CACHE_AT", 0.0):
                # Force the cold-read fallback path; tests must not borrow a shared temp-file cache.
                with patch.object(world_pulse, "_read_shared_archive_cache", return_value=None):
                    with patch.object(world_pulse, "_ensure_schema", return_value=False):
                        result = world_pulse._db_fetch_all()

        self.assertEqual(result, snapshot)
        self.assertIsNot(result, snapshot)

    def test_display_list_uses_shared_database_rows_not_worker_local_memory(self):
        persisted = {
            "slug": "persisted-story",
            "source_url": "https://example.test/persisted",
            "published_at": None,
            "fetched_at": None,
        }
        worker_only = {
            "slug": "worker-only-story",
            "source_url": "https://example.test/worker-only",
            "published_at": None,
            "fetched_at": None,
        }
        with patch.object(world_pulse, "_db_fetch_all", return_value=[persisted]):
            with patch.dict(world_pulse._MEMORY_ARTICLES, {"https://example.test/worker-only": worker_only}, clear=True):
                rows = world_pulse._all_live_articles()

        self.assertEqual([row["slug"] for row in rows], ["persisted-story"])

    def test_archived_story_permalink_falls_back_to_direct_database_lookup(self):
        archived = {
            "slug": "older-saved-story",
            "source_url": "https://example.test/older-saved-story",
            "source_name": "Example News",
            "source_domain": "example.test",
            "category": "world",
            "original_language": "en",
            "title_en": "An archived story",
            "title_ar": "",
            "summary_en": "The saved story summary describes the reported event and its source-supported context.",
            "summary_ar": "",
            "content_en": VALID_EN_BODY,
            "content_ar": "",
        }
        with patch.object(world_pulse, "_ensure_background_scheduler"):
            with patch.object(world_pulse, "current_language", return_value="en"):
                with patch.object(world_pulse, "_get_display_stories", return_value=[]):
                    with patch.object(world_pulse, "_db_fetch_article_by_slug", return_value=archived) as lookup:
                        with patch.object(world_pulse, "_row_allowed_on_language_site", return_value=True):
                            with patch.object(world_pulse, "_display_category", return_value="world"):
                                with patch.object(world_pulse, "_normalise_story", side_effect=lambda row, lang: dict(row)):
                                    with patch.object(world_pulse, "render_template", return_value="article rendered") as render:
                                        response = world_pulse.app.test_client().get("/article/older-saved-story?lang=en")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), "article rendered")
        lookup.assert_called_once_with("older-saved-story")
        self.assertEqual(render.call_args.kwargs["article"]["slug"], "older-saved-story")



class AdSenseVerificationTests(unittest.TestCase):
    def test_publisher_meta_is_available_without_enabling_ad_serving(self):
        with patch.dict("os.environ", {
            "ADSENSE_PUBLISHER_ID": "ca-pub-8286658574742244",
            "ADSENSE_ENABLED": "false",
            "ADSENSE_CONSENT_READY": "false",
        }, clear=False):
            with world_pulse.app.test_request_context("/?lang=ar"):
                values = world_pulse.inject_shared_template_data()

        self.assertEqual(values["adsense_account_id"], "ca-pub-8286658574742244")
        self.assertFalse(values["adsense_enabled"])
        self.assertEqual(values["adsense_publisher_id"], "")

        template_path = world_pulse.app.jinja_env.loader.get_source(
            world_pulse.app.jinja_env, "index.html"
        )[1]
        with open(template_path, encoding="utf-8") as handle:
            template = handle.read()
        self.assertIn('name="google-adsense-account"', template)
        self.assertIn("{% if adsense_account_id %}", template)
        self.assertIn("{% if adsense_enabled %}\n  <script async", template)
        self.assertIn("adsbygoogle.js?client={{ adsense_account_id }}", template)
        self.assertFalse(values["adsense_enabled"])


    def test_ads_txt_returns_the_exact_google_seller_record(self):
        with patch.dict("os.environ", {"ADSENSE_PUBLISHER_ID": "ca-pub-8286658574742244"}, clear=False):
            response = world_pulse.app.test_client().get("/ads.txt")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_data(as_text=True),
            "google.com, pub-8286658574742244, DIRECT, f08c47fec0942fa0\n",
        )
        self.assertTrue(response.mimetype.startswith("text/plain"))


if __name__ == "__main__":
    unittest.main()
