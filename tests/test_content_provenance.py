"""Persisted origins must survive reads and never imply a human approval."""
from contextlib import ExitStack
import json
import re
import unittest
from unittest.mock import MagicMock, patch

import app as news
import public_api_v1

from test_pipeline_resilience import candidate, EXCERPT


def article(origin="unknown"):
    row = news._base_article(candidate("origin-report"))
    row.update(
        title_en="Mission team explains the next phase of observations",
        summary_en="Engineers are preparing instruments while researchers arrange the next sequence of observations.",
        content_en=EXCERPT,
        content_origin_en=origin,
    )
    return row


class ContentProvenanceTests(unittest.TestCase):
    def database(self, stack, connection):
        stack.enter_context(patch.object(news, "_ensure_schema", return_value=True))
        stack.enter_context(patch.object(news, "_connect_db", return_value=connection))
        stack.enter_context(patch.object(news, "_release_db_connection"))

    def test_native_only_ai_origin_survives_save_and_cold_archive_projection(self):
        row = article("ai_assisted")
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        with ExitStack() as stack:
            self.database(stack, connection)
            stack.enter_context(patch.object(news, "_merge_article_rows_into_archive_cache", return_value=True))
            self.assertTrue(news._db_upsert_many([row]))
            saved = cursor.execute.call_args.args[1]
            self.assertEqual(saved["content_origin_en"], "ai_assisted")
            self.assertEqual(saved["content_origin_ar"], "unknown")
            self.assertEqual(saved["content_ar"], "")

            # Simulate a cold SELECT and JSON cache round-trip. Return only fields
            # requested by the real first archive SELECT, so omitted provenance
            # cannot be concealed by a fixture that always supplies every field.
            def projected_rows():
                sql = cursor.execute.call_args.args[0]
                projection = re.search(r"SELECT\s+(.*?)\s+FROM\s+world_pulse_articles", sql, re.S).group(1)
                projected = {key: value for key, value in saved.items() if re.search(r"\b" + re.escape(key) + r"\b", projection)}
                return [json.loads(json.dumps(projected, default=str))]

            cursor.fetchall.side_effect = projected_rows
            loaded = news._query_persistent_archive_rows()[0]

        story = news._normalise_story(loaded, "en")
        self.assertEqual(story["content_origin"], "ai_assisted")
        self.assertTrue(story["ai_enriched"])
        self.assertFalse(story["details_from_source_excerpt"])
        with news.app.test_request_context("/api/v1/articles?lang=en"):
            response = public_api_v1._article_object(loaded, "en")
        self.assertTrue(response["ai_generated"])
        self.assertEqual(response["content_origin"], "ai_assisted")

    def test_legacy_and_admin_text_do_not_acquire_false_ai_or_excerpt_labels(self):
        for origin in (None, "unknown", "admin_edited", "unrecognized"):
            with self.subTest(origin=origin):
                row = article(origin)
                if origin is None:
                    row.pop("content_origin_en")
                story = news._normalise_story(row, "en")
                self.assertFalse(story["ai_enriched"])
                self.assertFalse(story["details_from_source_excerpt"])
                self.assertNotIn("human_reviewed", story)
                with news.app.test_request_context("/api/v1/articles?lang=en"):
                    response = public_api_v1._article_object(row, "en")
                self.assertFalse(response["ai_generated"])
                self.assertEqual(response["content_origin"], "admin_edited" if origin == "admin_edited" else "unknown")

    def test_origin_follows_displayed_language_not_the_other_translation(self):
        row = article("admin_edited")
        row["content_origin_ar"] = "ai_assisted"
        story = news._normalise_story(row, "en")
        self.assertEqual(story["content_origin"], "admin_edited")
        self.assertFalse(story["ai_enriched"])

    def test_rendered_article_footnote_claims_rss_origin_only_when_recorded(self):
        client = news.app.test_client()
        summaries = {
            "ar": "حدد الفريق خطوات العمل ومراحل المراجعة قبل إعلان النتائج النهائية للمشروع.",
            "en": "Engineers are preparing instruments while researchers arrange the next sequence of observations.",
        }
        for lang in ("ar", "en"):
            for origin in ("unknown", "admin_edited", "ai_assisted", "source_excerpt"):
                with self.subTest(language=lang, origin=origin):
                    row = news._base_article(candidate("rendered-origin", lang))
                    row[f"summary_{lang}"] = summaries[lang]
                    row[f"content_origin_{lang}"] = origin
                    story = news._normalise_story(row, lang)
                    self.assertFalse(story["source_only"])
                    with (
                        patch.object(news, "_ensure_background_scheduler", return_value=False),
                        patch.object(news, "_db_fetch_editorial_review", return_value=None),
                        patch.object(news, "_DISPLAY_STORIES_CACHE", {lang: (news.time.monotonic(), [story])}),
                    ):
                        response = client.get(f"/article/rendered-origin?lang={lang}")
                    self.assertEqual(response.status_code, 200)
                    html = response.get_data(as_text=True)
                    if origin == "source_excerpt":
                        self.assertIn(news.UI_TEXT[lang]["brief_note"], html)
                    else:
                        self.assertNotIn(news.UI_TEXT[lang]["brief_note"], html)
                    if origin in {"unknown", "admin_edited"}:
                        self.assertIn(news.UI_TEXT[lang]["source_note"], html)
                        self.assertNotIn(news.UI_TEXT[lang]["ai_note"], html)

    def test_rss_copy_records_excerpt_origin_and_ignores_claims_in_feed_metadata(self):
        raw = {**candidate("rss-origin"), "content_origin_en": "ai_assisted"}
        row = news._base_article(raw)
        self.assertEqual(row["content_origin_en"], "source_excerpt")
        self.assertEqual(row["content_origin_ar"], "unknown")
        self.assertTrue(news._normalise_story(row, "en")["details_from_source_excerpt"])

    def test_existing_excerpt_repair_marks_only_the_body_that_was_updated(self):
        raw = candidate("repair-origin")
        stored = {**news._base_article(raw), "summary_en": "", "content_en": "", "content_origin_en": "unknown"}
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.rowcount = 1
        with ExitStack() as stack:
            self.database(stack, connection)
            stack.enter_context(patch.object(news, "_MEMORY_ARTICLES", {}))
            merge = stack.enter_context(patch.object(news, "_merge_article_rows_into_archive_cache", return_value=True))
            self.assertEqual(news._repair_existing_articles_from_rss([raw], [stored]), 1)
        sql, values = cursor.execute.call_args.args
        self.assertIn("content_origin_en = CASE", sql)
        self.assertIn("THEN 'source_excerpt'", sql)
        self.assertTrue(values[4])
        self.assertEqual(merge.call_args.args[0][0]["content_origin_en"], "source_excerpt")

    def test_admin_create_and_save_record_edit_origin_without_recording_approval(self):
        row = article("ai_assisted")
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        cursor.rowcount = 1
        with ExitStack() as stack:
            self.database(stack, connection)
            stack.enter_context(patch.object(news, "_invalidate_db_articles_cache"))
            self.assertEqual(news._admin_create_article(row), "created")
            create_sql = cursor.execute.call_args.args[0]
            self.assertIn("content_origin_ar, content_origin_en", create_sql)
            self.assertIn("'admin_edited', 'admin_edited'", create_sql)
            manual_values = {key: value for key, value in row.items() if not key.startswith("content_origin_")}
            self.assertTrue(news._admin_save_article(row["slug"], manual_values))
            save_sql = cursor.execute.call_args.args[0]
            self.assertIn("content_origin_en = %s", save_sql)
            self.assertEqual(cursor.execute.call_args.args[1][7:9], ("admin_edited", "admin_edited"))
            self.assertTrue(news._admin_save_article(row["slug"], row))
            self.assertEqual(cursor.execute.call_args.args[1][7:9], ("unknown", "ai_assisted"))
            all_sql = "\n".join(call.args[0] for call in cursor.execute.call_args_list)
        self.assertNotIn("world_pulse_editorial_reviews", all_sql)

    def test_optional_empty_translation_keeps_its_text_and_origin_in_warm_cache(self):
        old = article("ai_assisted")
        old.update(content_ar="Previously saved Arabic translation", content_origin_ar="ai_assisted")
        incoming = article("ai_assisted")
        with (
            patch.object(news, "_read_shared_archive_cache", return_value=([old], 0.0)),
            patch.object(news, "_cached_db_article_snapshot", return_value=[old]),
            patch.object(news, "_archive_file_lock", return_value=MagicMock()),
            patch.object(news, "_archive_unlock"),
            patch.object(news, "_write_shared_archive_cache") as save,
            patch.object(news, "_install_archive_snapshot"),
            patch.object(news, "_row_allowed_on_language_site", return_value=True),
        ):
            self.assertTrue(news._merge_article_rows_into_archive_cache([incoming]))
        persisted = save.call_args.args[0][0]
        self.assertEqual(persisted["content_ar"], old["content_ar"])
        self.assertEqual(persisted["content_origin_ar"], "ai_assisted")


if __name__ == "__main__":
    unittest.main()
