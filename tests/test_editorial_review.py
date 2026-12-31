"""Human review must be explicit, version-bound, authenticated and reversible."""
import os
import shutil
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import app as newsroom


BODY = (
    "The research office published a timetable for the next phase of its asteroid observation programme. "
    "Its document separates instrument calibration from scientific observations and explains which measurements "
    "will be collected during each stage. Engineers will first compare temperature readings from the sensors, "
    "then test whether repeated observations produce consistent results. The announced schedule includes a "
    "technical review before any decision about a closer approach. This distinction matters because a planned "
    "measurement is not evidence that the spacecraft has already completed it. The office has not announced "
    "a final mission outcome or a confirmed date for releasing the complete data set. Readers can check later "
    "updates against the original timetable to see which milestones have actually been completed."
)


def raw_article():
    return {
        "slug": "review-fixture", "category": "science", "source_name": "NASA",
        "source_domain": "nasa.gov", "source_url": "https://www.nasa.gov/example/research-timetable",
        "original_language": "en", "title_ar": "", "title_en": "Research office sets out asteroid observation timetable",
        "summary_ar": "", "summary_en": "A published timetable separates sensor tests from later observations and leaves the final mission outcome open.",
        "content_ar": "", "content_en": BODY, "is_demo": False, "is_hidden": False,
        "published_at": datetime(2026, 12, 30, 10, tzinfo=timezone.utc), "read_minutes": 2,
        "image_url": "", "image_source": "none",
    }


def valid_review(story):
    return {
        "article_slug": story["slug"], "language": "en", "status": "approved",
        "content_fingerprint": newsroom._editorial_review_fingerprint(story, "en"),
        "reviewer_name": "Actual editor", "reviewed_at": datetime.now(timezone.utc),
        "value_note": "The article distinguishes scheduled observations from completed measurements.",
        "evidence_urls": [story["source_url"]],
    }


class EditorialReviewTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "ADSENSE_ENABLED": "true", "ADSENSE_CONSENT_READY": "true",
            "ADSENSE_PUBLISHER_ID": "ca-pub-1234567890123456",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.scheduler = patch.object(newsroom, "_ensure_background_scheduler", return_value=False)
        self.scheduler.start()
        self.addCleanup(self.scheduler.stop)
        self.story = newsroom._editorial_review_story(raw_article(), "en")
        self.review = valid_review(self.story)

    def authenticated_client(self):
        client = newsroom.app.test_client()
        with client.session_transaction() as session:
            session["wp_admin_authenticated"] = True
            session["wp_admin_csrf"] = "review-test-token"
        return client

    def form(self):
        return {
            "csrf_token": "review-test-token", "action": "approve_review",
            "slug": self.story["slug"], "review_language": "en",
            "content_fingerprint": newsroom._editorial_review_fingerprint(self.story, "en"),
            "reviewer_name": "Actual editor", "value_note": self.review["value_note"],
            "evidence_urls": self.story["source_url"],
            "human_confirmed": "yes", "facts_confirmed": "yes",
            "rights_confirmed": "yes", "value_confirmed": "yes",
        }

    def test_unreviewed_article_does_not_request_ads(self):
        with patch.object(newsroom, "_db_fetch_editorial_review", return_value=None):
            state = newsroom._article_advertising_state(self.story, "en")
        self.assertFalse(state["enabled"])
        self.assertIsNone(state["review"])

    def test_explicit_review_matches_only_the_exact_article_language_and_version(self):
        self.assertTrue(newsroom._editorial_review_matches(self.story, "en", self.review))
        for field in ("title", "content", "summary", "image_url", "source_url", "source_name", "image_credit"):
            with self.subTest(field=field):
                changed = {**self.story, field: str(self.story.get(field) or "") + " changed"}
                self.assertFalse(newsroom._editorial_review_matches(changed, "en", self.review))
        self.assertFalse(newsroom._editorial_review_matches(self.story, "ar", self.review))
        self.assertFalse(newsroom._editorial_review_matches({**self.story, "slug": "different"}, "en", self.review))
        self.assertFalse(newsroom._editorial_review_matches(self.story, "en", {**self.review, "reviewer_name": ""}))

    def test_revocation_takes_effect_without_a_cached_approval(self):
        with patch.object(newsroom, "_db_fetch_editorial_review", side_effect=[self.review, {**self.review, "status": "revoked"}]):
            self.assertTrue(newsroom._article_advertising_state(self.story, "en")["enabled"])
            self.assertFalse(newsroom._article_advertising_state(self.story, "en")["enabled"])

    def test_approval_matches_public_projection_that_omits_false_flags(self):
        admin_row = raw_article()
        public_row = {key: value for key, value in admin_row.items() if key != "is_hidden"}
        admin_story = newsroom._editorial_review_story(admin_row, "en")
        public_story = newsroom._editorial_review_story(public_row, "en")
        review = valid_review(admin_story)
        self.assertTrue(newsroom._editorial_review_matches(public_story, "en", review))
        self.assertFalse(newsroom._editorial_review_matches({**public_story, "is_hidden": True}, "en", review))
        for flag in ("translation_fallback", "headline_only", "source_only", "details_from_source_excerpt", "ai_enriched", "is_hidden"):
            with self.subTest(flag=flag):
                omitted = {key: value for key, value in public_story.items() if key != flag}
                explicit = {**omitted, flag: False}
                self.assertEqual(newsroom._editorial_review_fingerprint(omitted, "en"), newsroom._editorial_review_fingerprint(explicit, "en"))
                self.assertNotEqual(newsroom._editorial_review_fingerprint(omitted, "en"), newsroom._editorial_review_fingerprint({**omitted, flag: True}, "en"))

    def test_global_disable_does_not_add_review_database_work(self):
        with patch.dict(os.environ, {"ADSENSE_ENABLED": "false"}):
            with patch.object(newsroom, "_db_fetch_editorial_review") as lookup:
                self.assertFalse(newsroom._article_advertising_state(self.story, "en")["enabled"])
        lookup.assert_not_called()

    def test_recorded_content_origin_is_bound_to_review_without_inventing_legacy_origin(self):
        legacy = {key: value for key, value in self.story.items() if key != "content_origin"}
        unknown = {**legacy, "content_origin": "unknown"}
        self.assertEqual(newsroom._editorial_review_fingerprint(legacy, "en"), newsroom._editorial_review_fingerprint(unknown, "en"))
        review = valid_review(unknown)
        for origin in ("ai_assisted", "source_excerpt", "admin_edited"):
            with self.subTest(origin=origin):
                self.assertFalse(newsroom._editorial_review_matches({**unknown, "content_origin": origin}, "en", review))

    def test_unavailable_review_database_is_not_reported_as_a_missing_review(self):
        with patch.object(newsroom, "_ensure_schema", return_value=False):
            state = newsroom._article_advertising_state(self.story, "en")
        self.assertFalse(state["enabled"])
        self.assertEqual(state["reason"], "database_unavailable")

    def test_thin_hidden_source_only_and_wrong_language_articles_cannot_be_monetized(self):
        for change in ({"content": "A short excerpt."}, {"is_hidden": True}, {"headline_only": True}, {"source_only": True}, {"display_language": "ar"}):
            with self.subTest(change=change):
                story = {**self.story, **change}
                with patch.object(newsroom, "_db_fetch_editorial_review", return_value=valid_review(story)) as lookup:
                    self.assertFalse(newsroom._article_advertising_state(story, "en")["enabled"])
                lookup.assert_not_called()

    def test_every_nonarticle_page_keeps_ad_script_off_even_with_enabled_account(self):
        client = newsroom.app.test_client()
        with patch.object(newsroom, "_get_display_stories", return_value=[]):
            for url in ("/?lang=en", "/search?lang=en", "/page/privacy?lang=en", "/page/about?lang=ar", "/contact?lang=en", "/unknown-policy-path"):
                with self.subTest(url=url):
                    html = client.get(url).get_data(as_text=True)
                    self.assertNotIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js", html)
                    self.assertIn("google-adsense-account", html)

    def test_article_route_loads_ads_only_for_matching_explicit_review(self):
        client = newsroom.app.test_client()
        public_row = raw_article()
        public_row.pop("is_hidden")
        public_story = newsroom._editorial_review_story(public_row, "en")
        cached = {"en": (newsroom.time.monotonic(), [public_story])}
        with patch.object(newsroom, "_DISPLAY_STORIES_CACHE", cached):
            with patch.object(newsroom, "_db_fetch_editorial_review", return_value=None):
                first = client.get("/article/review-fixture?lang=en")
            with patch.object(newsroom, "_db_fetch_editorial_review", return_value=self.review):
                second = client.get("/article/review-fixture?lang=en")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertNotIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js", first.get_data(as_text=True))
        self.assertIn("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js", second.get_data(as_text=True))
        self.assertIn("human editorial review is recorded", second.get_data(as_text=True))

    def test_review_requires_authentication_and_configured_admin(self):
        with patch.object(newsroom, "_admin_enabled", return_value=True):
            response = newsroom.app.test_client().get("/admin/editorial-review")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login", response.headers["Location"])
        with patch.object(newsroom, "_admin_enabled", return_value=False):
            self.assertEqual(self.authenticated_client().get("/admin/editorial-review").status_code, 404)

    def test_review_post_checks_csrf_before_any_database_write(self):
        client = self.authenticated_client()
        form = self.form()
        form.pop("csrf_token")
        with patch.object(newsroom, "_admin_enabled", return_value=True):
            with patch.object(newsroom, "_admin_record_editorial_review") as save:
                response = client.post("/admin/editorial-review", data=form)
        self.assertEqual(response.status_code, 400)
        save.assert_not_called()

    def test_missing_confirmations_bad_evidence_and_missing_identity_never_save_approval(self):
        for change in ({"human_confirmed": ""}, {"facts_confirmed": ""}, {"value_confirmed": ""}, {"rights_confirmed": ""}, {"reviewer_name": ""}, {"evidence_urls": "javascript:alert(1)"}, {"value_note": "short"}):
            with self.subTest(change=change):
                client = self.authenticated_client()
                with patch.object(newsroom, "_admin_enabled", return_value=True):
                    with patch.object(newsroom, "_admin_record_editorial_review") as save:
                        client.post("/admin/editorial-review", data={**self.form(), **change})
                save.assert_not_called()

    def test_explicit_submission_records_identity_evidence_and_version(self):
        client = self.authenticated_client()
        with patch.object(newsroom, "_admin_enabled", return_value=True):
            with patch.object(newsroom, "_admin_record_editorial_review", return_value="approved") as save:
                response = client.post("/admin/editorial-review", data=self.form())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(save.call_args.args, (
            self.story["slug"], "en", "approved", self.form()["content_fingerprint"],
            "Actual editor", self.review["value_note"], [self.story["source_url"]],
        ))

    def test_stale_preview_is_rejected_inside_the_locked_transaction(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {**raw_article(), "content_en": BODY + " A subsequent correction changes this version."}
        with patch.object(newsroom, "_ensure_schema", return_value=True), patch.object(newsroom, "_connect_db", return_value=connection), patch.object(newsroom, "_release_db_connection"):
            result = newsroom._admin_record_editorial_review(
                self.story["slug"], "en", "approved", self.form()["content_fingerprint"],
                "Actual editor", self.review["value_note"], [self.story["source_url"]],
            )
        self.assertEqual(result, "stale_preview")
        self.assertIn("FOR UPDATE", cursor.execute.call_args_list[0].args[0])
        self.assertEqual(cursor.execute.call_count, 1)
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()

    def test_approval_appends_history_and_leaves_the_article_untouched(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = raw_article()
        with patch.object(newsroom, "_ensure_schema", return_value=True), patch.object(newsroom, "_connect_db", return_value=connection), patch.object(newsroom, "_release_db_connection"):
            result = newsroom._admin_record_editorial_review(
                self.story["slug"], "en", "approved", self.form()["content_fingerprint"],
                "Actual editor", self.review["value_note"], [self.story["source_url"]],
            )
        self.assertEqual(result, "approved")
        sql = "\n".join(call.args[0] for call in cursor.execute.call_args_list)
        self.assertIn("INSERT INTO world_pulse_editorial_reviews", sql)
        self.assertNotIn("UPDATE world_pulse_articles", sql)
        self.assertNotIn("DELETE", sql)
        connection.commit.assert_called_once()

    def test_opening_review_page_does_not_record_a_review(self):
        client = self.authenticated_client()
        with patch.object(newsroom, "_admin_enabled", return_value=True), patch.object(newsroom, "_admin_fetch_article_by_slug", return_value=raw_article()), patch.object(newsroom, "_db_fetch_editorial_review", return_value=None), patch.object(newsroom, "_admin_record_editorial_review") as save:
            response = client.get("/admin/editorial-review?slug=review-fixture&review_language=en")
        self.assertEqual(response.status_code, 200)
        self.assertIn('name="human_confirmed"', response.get_data(as_text=True))
        save.assert_not_called()


class PrivacyPreferencesTests(unittest.TestCase):
    def test_analytics_is_not_inlined_or_requested_before_a_choice(self):
        with patch.object(newsroom, "_ensure_background_scheduler", return_value=False):
            for lang in ("ar", "en"):
                html = newsroom.app.test_client().get("/page/privacy?lang=" + lang).get_data(as_text=True)
                self.assertNotIn('src="https://www.googletagmanager.com/', html)
                self.assertNotIn("gtag('config'", html)
                self.assertIn('data-analytics-open', html)
                self.assertIn('data-analytics-reject', html)
                self.assertIn('id="analytics-config"', html)

    def test_unconfigured_mail_form_shows_working_contact_address_without_dead_submit(self):
        with patch.object(newsroom, "_ensure_background_scheduler", return_value=False), patch.object(newsroom, "_contact_smtp_configured", return_value=False), patch.object(newsroom, "CONTACT_EMAIL", "news@example.test"):
            html = newsroom.app.test_client().get("/contact?lang=en").get_data(as_text=True)
        self.assertIn("mailto:news@example.test", html)
        self.assertNotIn('id="contact-form"', html)
        self.assertNotIn("SMTP settings", html)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the browser-script behavior checks")
    def test_browser_consent_behavior(self):
        root = Path(newsroom.__file__).parent
        result = subprocess.run(["node", str(root / "tests" / "analytics_consent_behavior.mjs")], cwd=root, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
