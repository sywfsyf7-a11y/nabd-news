"""Regression coverage for the read-only, archive-wide content and image audit."""
import unittest
from datetime import datetime, timedelta, timezone

from app import _content_quality_audit_issues


VALID_AR_BODY = "توضح المادة المنشورة أن التطور المعلن يرتبط بخطوة محددة يعمل عليها الفريق المعني، وتشرح المعلومات المتاحة الهدف المباشر من هذه الخطوة وما الذي سيجري في المرحلة التالية. ويعرض التقرير الوقائع التي ذكرها الناشر، ويفصل بين ما تم تأكيده وما لا يزال قيد الدراسة، من دون إضافة تواريخ أو أرقام أو تصريحات لم يوردها المصدر. كما يبيّن السياق الذي قدمته الجهة المعنية، والجهات المذكورة في الخبر، وطبيعة الإجراءات التي جرى الإعلان عنها. وتشير المادة إلى أن تفاصيل إضافية قد تصدر بعد استكمال المراجعة المحددة، لكنها لا تقدم موعداً نهائياً أو نتيجة لم تعلن بعد. لذلك يقتصر هذا العرض على المعلومات الواردة في النص الأصلي، ويوضح حدود ما تسمح به البيانات المتاحة للقارئ، ويشرح النقاط المؤكدة بصورة مرتبة ومباشرة دون أن ينسب إلى المصدر معلومات لم يذكرها."
VALID_EN_BODY = "According to the source, the agency described the new mission and the work planned for its next phase. The report says the spacecraft will map the asteroid's surface and measure its composition before the team selects a sequence of closer observations. Engineers are preparing the instruments, while the mission team expects to publish additional milestones after the next review. The source distinguishes the confirmed plan from steps that remain under study, and it does not provide a launch date or a final operating schedule. The announcement also identifies the scientific questions the mission is intended to address and explains which measurements will be gathered during the planned observations. Officials say the project will proceed through its stated review process, with further details to be released when the agency confirms them. The report provides no additional numerical estimate or final outcome, so those details remain open."


class ContentQualityAuditTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 17, 10, 0, tzinfo=timezone.utc)
        self.cached_id = "a" * 40
        self.good_row = {
            "slug": "nasa-asteroid-mission",
            "source_url": "https://www.nasa.gov/news-release/asteroid-mission",
            "category": "science",
            "source_name": "NASA",
            "source_domain": "nasa.gov",
            "image_url": f"/media/catalogued/{self.cached_id}",
            "image_source": "wikimedia_relevant",
            "image_credit": "Wikimedia Commons contributor",
            "image_credit_url": "https://commons.wikimedia.org/wiki/File:Example.jpg",
            "image_provider_url": "https://commons.wikimedia.org/wiki/File:Example.jpg",
            "image_license_url": "https://creativecommons.org/licenses/by/4.0/",
            "image_checked_at": self.now - timedelta(minutes=30),
            "image_safety_reviewed": True,
            "title_en": "NASA announces a new spacecraft mission to study a distant asteroid",
            "summary_en": "The agency outlined the mission schedule and the instruments that will study the asteroid.",
            "content_en": VALID_EN_BODY,
            "title_ar": "ناسا تعلن مهمة فضائية جديدة لدراسة كويكب بعيد",
            "summary_ar": "أعلنت الوكالة جدول المهمة والأدوات التي ستساعد على دراسة الكويكب.",
            "content_ar": VALID_AR_BODY,
            "published_at": self.now - timedelta(hours=1),
            "fetched_at": self.now - timedelta(hours=1),
            "original_language": "en",
            "is_demo": False,
        }

    def test_complete_allowlisted_article_and_cached_licensed_image_pass(self):
        self.assertEqual(
            _content_quality_audit_issues(self.good_row, {self.cached_id}, now=self.now),
            [],
        )

    def test_legacy_feed_label_and_A_E_image_are_flagged(self):
        row = {
            "slug": "legacy-section-label",
            "source_url": "https://www.nasa.gov/news",
            "category": "science",
            "source_name": "NASA",
            "source_domain": "nasa.gov",
            "image_url": "/static/E.jpg",
            "image_source": "fallback_en",
            "title_en": "Latest NASA News",
            "summary_en": "",
            "content_en": "",
            "original_language": "en",
            "is_demo": False,
            "published_at": self.now - timedelta(days=2),
            "fetched_at": self.now - timedelta(days=2),
        }
        issues = set(_content_quality_audit_issues(row, set(), now=self.now))
        self.assertIn("publisher_section_title", issues)
        self.assertIn("legacy_A_E_fallback_image", issues)
        self.assertIn("missing_native_summary", issues)
        self.assertIn("native_body_under_180_characters", issues)

    def test_missing_cached_image_blob_and_untrusted_remote_image_are_flagged(self):
        row = dict(self.good_row)
        row["image_url"] = f"/media/catalogued/{'b' * 40}"
        self.assertIn(
            "catalogued_image_bytes_missing",
            _content_quality_audit_issues(row, {self.cached_id}, now=self.now),
        )
        row["image_url"] = "https://images.example.invalid/photo.jpg"
        row["image_source"] = "unknown_provider"
        self.assertIn(
            "image_url_without_trusted_provider",
            _content_quality_audit_issues(row, {self.cached_id}, now=self.now),
        )

    def test_demo_rows_are_counted_but_not_treated_as_live_content_issues(self):
        row = dict(self.good_row)
        row["is_demo"] = True
        self.assertEqual(_content_quality_audit_issues(row, {self.cached_id}, now=self.now), ["demo_record"])


if __name__ == "__main__":
    unittest.main()
