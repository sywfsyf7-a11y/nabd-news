"""Regression tests for admin-selected AI illustration generation and image persistence."""
import io
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

import app as world_pulse


class AdminAiImageTests(unittest.TestCase):
    def test_stored_ai_image_uses_first_party_validation_not_third_party_license(self):
        row = {
            "slug": "ai-illustration-story",
            "source_url": "https://aitnews.com/ai-illustration-story",
            "source_name": "AIT News",
            "source_domain": "aitnews.com",
            "category": "technology",
            "original_language": "en",
            "title_en": "A new technology development announced",
            "title_ar": "إعلان تطور تقني جديد",
            "summary_en": "The company announced a new technical development for customers.",
            "summary_ar": "أعلنت الشركة تطورًا تقنيًا جديدًا للعملاء.",
            "content_en": (
                "The announcement describes a new technical development for customers. "
                "The available report explains its stated purpose and the product area involved "
                "without adding unverified claims or unsupported numbers."
            ),
            "content_ar": (
                "يصف الإعلان تطورًا تقنيًا جديدًا للعملاء. ويوضح التقرير المتاح الغرض المعلن "
                "والمجال الذي يتعلق به المنتج دون إضافة ادعاءات غير متحققة أو أرقام غير مسندة."
            ),
            "image_url": "/media/generated/" + ("a" * 32),
            "image_source": "gemini_generated",
            "image_credit": "AI-generated editorial illustration with Google Gemini",
            "image_credit_url": "",
            "image_provider_url": "https://ai.google.dev/gemini-api/docs/image-generation",
            "image_license_url": "",
            "image_safety_reviewed": True,
            "image_relevance_verified": True,
        }

        self.assertTrue(world_pulse._image_license_verified(row))
        normalised = world_pulse._normalise_story(row, "en")
        self.assertEqual(normalised["image_url"], row["image_url"])
        self.assertEqual(normalised["image_source"], "gemini_generated")

    def test_image_generation_rotates_to_next_account_after_429(self):
        image_buffer = io.BytesIO()
        Image.new("RGB", (640, 360), (40, 80, 120)).save(image_buffer, format="JPEG")
        image_bytes = image_buffer.getvalue()

        first_interactions = SimpleNamespace(
            create=MagicMock(side_effect=RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded"))
        )
        second_interactions = SimpleNamespace(
            create=MagicMock(return_value=SimpleNamespace(
                output_image=SimpleNamespace(data=image_bytes)
            ))
        )
        first_client = SimpleNamespace(interactions=first_interactions)
        second_client = SimpleNamespace(interactions=second_interactions)

        def make_client(*, api_key, http_options):
            return first_client if api_key == "account-one" else second_client

        fake_genai = SimpleNamespace(Client=MagicMock(side_effect=make_client))
        fake_types = SimpleNamespace(
            HttpOptions=lambda **kwargs: SimpleNamespace(**kwargs),
            HttpRetryOptions=lambda **kwargs: SimpleNamespace(**kwargs),
        )

        with (
            patch.object(world_pulse, "GEMINI_IMAGE_GENERATION_ENABLED", True),
            patch.object(world_pulse, "GEMINI_IMAGE_API_KEYS", ("account-one", "account-two")),
            patch.object(world_pulse, "GEMINI_API_KEY", "account-one"),
            patch.object(world_pulse, "GEMINI_IMAGE_MODEL", "gemini-image-test"),
            patch.object(world_pulse, "genai", fake_genai),
            patch.object(world_pulse, "types", fake_types),
            patch.object(world_pulse, "_control_enabled", return_value=True),
            patch.object(world_pulse, "_shared_gemini_cooldown_remaining", return_value=(0, "")),
            patch.object(world_pulse, "_persist_shared_gemini_cooldown", return_value=True) as persist,
            patch.object(world_pulse, "_build_gemini_image_prompt", return_value="Editorial illustration prompt"),
            patch.object(world_pulse, "_review_news_image_safety", return_value=(True, "approved")),
            patch.object(world_pulse, "_store_gemini_generated_image", return_value="a" * 32),
            patch.object(world_pulse, "_GEMINI_TRANSIENT_ERROR_UNTIL", 0),
        ):
            result = world_pulse._generate_gemini_article_image({
                "title_en": "A verified technology announcement",
                "summary_en": "The source describes a technology announcement.",
                "category": "technology",
                "original_language": "en",
            })

        self.assertEqual(result["image_url"], "/media/generated/" + ("a" * 32))
        first_interactions.create.assert_called_once()
        second_interactions.create.assert_called_once()
        persist.assert_called_once_with(
            "rate_limited_429",
            state_key=world_pulse._gemini_key_cooldown_state_key(
                "image:gemini-image-test", "account-one"
            ),
        )

    def test_invalid_generated_image_route_is_rejected(self):
        self.assertFalse(world_pulse._image_license_verified({
            "image_url": "/media/generated/not-a-valid-id",
            "image_source": "gemini_generated",
            "image_license_url": "",
        }))
        self.assertFalse(world_pulse._image_license_verified({
            "image_url": "https://untrusted.example/graphic.jpg",
            "image_source": "gemini_generated",
            "image_license_url": "",
        }))

    def test_admin_generation_is_limited_before_requesting_an_image(self):
        with patch.object(world_pulse, "ADMIN_GEMINI_IMAGE_GENERATION_ENABLED", True):
            with patch.object(world_pulse, "MAX_ADMIN_GEMINI_IMAGES_PER_24H", 2):
                with patch.object(world_pulse, "GEMINI_API_KEY", "configured"):
                    with patch.object(world_pulse, "genai", object()):
                        with patch.object(world_pulse, "types", object()):
                            with patch.object(world_pulse, "_db_count_admin_gemini_images_last_24h", return_value=2):
                                with patch.object(world_pulse, "_generate_gemini_article_image") as generate:
                                    result = world_pulse._admin_generate_and_save_article_image("story-one")

        self.assertEqual(result, "daily_limit")
        generate.assert_not_called()

    def test_admin_image_generation_attaches_the_result_to_the_saved_article(self):
        article = {
            "slug": "story-one",
            "source_url": "https://aitnews.com/story-one",
            "category": "technology",
            "original_language": "en",
            "title_en": "A new technology development announced",
        }
        raw = {
            "slug": "story-one",
            "source_url": "https://aitnews.com/story-one",
            "category": "technology",
            "original_language": "en",
            "original_title": "A new technology development announced",
            "original_summary": "A concise source-supported context.",
        }
        generated = {
            "image_url": "/media/generated/" + ("b" * 32),
            "image_source": "gemini_generated",
            "image_credit": "AI-generated editorial illustration with Google Gemini",
            "image_credit_url": "",
            "image_provider_url": "https://ai.google.dev/gemini-api/docs/image-generation",
            "image_license_url": "",
        }

        with patch.object(world_pulse, "ADMIN_GEMINI_IMAGE_GENERATION_ENABLED", True):
            with patch.object(world_pulse, "MAX_ADMIN_GEMINI_IMAGES_PER_24H", 8):
                with patch.object(world_pulse, "GEMINI_API_KEY", "configured"):
                    with patch.object(world_pulse, "genai", object()):
                        with patch.object(world_pulse, "types", object()):
                            with patch.object(world_pulse, "_db_count_admin_gemini_images_last_24h", return_value=0):
                                with patch.object(world_pulse, "_admin_fetch_article_by_slug", return_value=article):
                                    with patch.object(world_pulse, "_raw_from_stored_article", return_value=raw):
                                        with patch.object(world_pulse, "_generate_gemini_article_image", return_value=generated) as generate:
                                            with patch.object(world_pulse, "_db_update_article_images", return_value=1) as save:
                                                result = world_pulse._admin_generate_and_save_article_image("story-one")

        self.assertEqual(result, "saved")
        generate.assert_called_once_with(raw, manual_admin=True)
        saved_row = save.call_args.args[0][0]
        self.assertEqual(saved_row["source_url"], raw["source_url"])
        self.assertEqual(saved_row["image_url"], generated["image_url"])
        self.assertTrue(saved_row["image_relevance_verified"])

    def test_admin_template_offers_one_click_ai_image_without_prompt_fields(self):
        source, _filename, _uptodate = world_pulse.app.jinja_env.loader.get_source(
            world_pulse.app.jinja_env, "admin_articles.html"
        )
        self.assertIn('name="action" value="retry_article_image"', source)
        self.assertIn("البحث الذكي عن صورة حقيقية مناسبة ومرخّصة", source)
        self.assertIn('name="action" value="generate_ai_article_image"', source)
        self.assertIn("إنشاء صورة تلقائيًا بالذكاء الاصطناعي", source)
        self.assertIn("لن تحتاج إلى كتابة وصف أو تفاصيل للصورة", source)
        self.assertIn('name="create_image_mode"', source)
        self.assertIn('value="auto" selected', source)
        self.assertIn('value="ai"', source)
        self.assertIn('value="none"', source)
        self.assertIn("رفع صورة يدويًا (صورة مرخّصة أو صورة مولّدة بالذكاء الاصطناعي)", source)
        self.assertIn('name="upload_image_mode"', source)
        self.assertIn('value="ai_generated"', source)
        self.assertIn('name="ai_generated_confirmed"', source)
        self.assertIn("أؤكد أن هذه الصورة مولّدة بالذكاء الاصطناعي", source)
        self.assertIn("admin_gemini_image_generation_limit", source)
        self.assertNotIn('name="image_prompt"', source)



    def test_ai_generated_upload_does_not_require_third_party_photo_credit(self):
        import io
        from unittest.mock import MagicMock
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (640, 360), (40, 80, 120)).save(buffer, format="PNG")
        image_bytes = buffer.getvalue()

        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (1,)
        cursor.rowcount = 1

        with patch.object(world_pulse, "_store_gemini_generated_image", return_value="a" * 32) as store:
            with patch.object(world_pulse, "_admin_fetch_article_by_slug", return_value={
                "slug": "story-one",
                "category": "technology",
                "original_language": "en",
                "title_en": "A verified technology story",
                "summary_en": "Source context for this story.",
            }):
                with patch.object(world_pulse, "_review_news_image_safety", return_value=(True, "approved")):
                    with patch.object(world_pulse, "_connect_db", return_value=connection):
                        with patch.object(world_pulse, "_invalidate_db_articles_cache"):
                            result = world_pulse._admin_store_uploaded_image(
                                "story-one",
                                image_bytes,
                                credit="",
                                source_page_url="",
                                license_url="",
                                ai_generated=True,
                            )

        self.assertEqual(result, "saved_ai")
        store.assert_called_once()
        connection.commit.assert_called_once()
        cursor.execute.assert_any_call(
            "SELECT 1 FROM world_pulse_articles WHERE slug = %s AND is_demo = FALSE LIMIT 1",
            ("story-one",),
        )

    def test_uploaded_file_larger_than_limit_has_distinct_error(self):
        with patch.object(world_pulse, "MAX_IMAGE_UPLOAD_BYTES", 32):
            result = world_pulse._admin_store_uploaded_image(
                "story-one",
                b"x" * 33,
                credit="",
                source_page_url="",
                license_url="",
                ai_generated=True,
            )

        self.assertEqual(result, "image_too_large")

if __name__ == "__main__":
    unittest.main()
