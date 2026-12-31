"""Explicit human review records for monetization, separate from automated publishing.

These checks are the site's safeguards, not a certification of Google eligibility.
Nothing in this module treats generated text, a successful translation or an edit
as evidence that a person reviewed an article.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit, urlunsplit


REVIEW_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS world_pulse_editorial_reviews (
    id BIGSERIAL PRIMARY KEY,
    article_slug TEXT NOT NULL REFERENCES world_pulse_articles(slug) ON DELETE CASCADE,
    language TEXT NOT NULL CHECK (language IN ('ar', 'en')),
    status TEXT NOT NULL CHECK (status IN ('approved', 'revoked')),
    content_fingerprint TEXT NOT NULL,
    reviewer_name TEXT NOT NULL,
    value_note TEXT NOT NULL DEFAULT '',
    evidence_urls JSONB NOT NULL DEFAULT '[]'::jsonb,
    reviewed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_world_pulse_editorial_review_latest
    ON world_pulse_editorial_reviews (article_slug, language, reviewed_at DESC, id DESC);
"""


def content_fingerprint(story: dict[str, Any], language: str) -> str:
    """Bind an approval to the exact public-language version and its image/source.

    A later title/body/image/source change invalidates approval without requiring
    ingestion workers to mutate or delete the historical review record.
    """
    fields = (
        "slug", "title", "summary", "content", "category", "source_name",
        "source_domain", "source_url", "image_url", "image_source", "image_credit",
        "image_credit_url", "image_provider_url", "image_license_url", "published_at",
        "display_language", "translation_fallback", "headline_only", "source_only",
        "details_from_source_excerpt", "ai_enriched", "is_hidden", "content_origin",
    )
    boolean_fields = {
        "translation_fallback", "headline_only", "source_only",
        "details_from_source_excerpt", "ai_enriched", "is_hidden",
    }
    payload: dict[str, Any] = {"review_format": 1, "language": language}
    for key in fields:
        value = story.get(key, "")
        # Public archive projections can omit flags constrained false by their
        # query. That omission must match the explicit False from admin SELECT *.
        if key in boolean_fields:
            value = bool(value)
        elif key == "content_origin":
            value = str(value or "unknown")
        if key == "published_at" and value:
            try:
                when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                value = when.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError):
                value = str(value)
        payload[key] = value if isinstance(value, (str, bool, int, float)) else ""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def review_matches(story: dict[str, Any], language: str, review: dict[str, Any] | None) -> bool:
    """A human approval is valid only for this article, language and current version."""
    return bool(
        review
        and language in {"ar", "en"}
        and review.get("article_slug") == story.get("slug")
        and review.get("language") == language
        and review.get("status") == "approved"
        and str(review.get("reviewer_name") or "").strip()
        and review.get("reviewed_at")
        and review.get("content_fingerprint") == content_fingerprint(story, language)
    )


def evidence_links(value: str) -> list[str]:
    """Accept a short set of HTTPS evidence links; never fetch them on submission."""
    links: list[str] = []
    for line in str(value or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = urlsplit(line)
            if (len(line) > 1000 or parsed.scheme != "https" or not parsed.hostname
                    or parsed.username or parsed.password or any(ch.isspace() for ch in line)):
                raise ValueError("invalid_evidence_url")
            normalized = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
        except ValueError as exc:
            raise ValueError("invalid_evidence_url") from exc
        if normalized not in links:
            links.append(normalized)
        if len(links) > 5:
            raise ValueError("too_many_evidence_urls")
    if not links:
        raise ValueError("missing_evidence_url")
    return links


REVIEW_MESSAGES_AR = {
    "approved": "هذه النسخة تحمل مراجعة بشرية مسجلة. يبقى تفعيل الإعلانات مرتبطًا بإعداد الحساب والموافقة ومراجعة Google.",
    "unreviewed": "لم تُسجل مراجعة بشرية لهذه النسخة؛ يبقى الخبر متاحًا وتبقى الإعلانات معطلة عليه.",
    "changed": "تغير النص أو المصدر أو الصورة منذ المراجعة؛ تحتاج النسخة الحالية إلى مراجعة جديدة قبل عرض الإعلانات.",
    "revoked": "سُحب اعتماد الإعلانات لهذه المادة. الخبر لم يُحذف من الأرشيف.",
    "not_substantive": "المادة لا تجتاز معيار التفاصيل التحريرية الداخلي. حسّن النص قبل طلب الاعتماد؛ طول النص وحده لا يثبت القيمة.",
    "not_public": "المادة مخفية أو تجريبية أو عنوان ورابط فقط؛ لا يمكن اعتمادها للإعلانات.",
    "wrong_language": "هذه اللغة لا تحتوي على نسخة مكتملة مطابقة؛ راجع اللغة المعروضة فعلًا.",
    "source_missing": "يلزم مصدر HTTPS واضح للمادة قبل اعتمادها.",
    "account_setup": "الإعلانات غير مفعلة في إعدادات الحساب أو لم يُؤكد إعداد منصة الموافقة بعد.",
    "database_unavailable": "تعذر الوصول إلى سجل المراجعة؛ لم تُفعّل الإعلانات ولم تُسجل موافقة.",
    "stale_preview": "تغير الخبر بعد فتح صفحة المراجعة. أعد تحميل الصفحة واقرأ النسخة الحالية قبل اعتمادها.",
    "missing_confirmations": "أكمل التأكيدات الأربعة بعد مراجعة النص والمصادر والحقوق والقيمة المضافة بنفسك.",
    "reviewer_required": "أدخل اسم المراجع الفعلي؛ يُحفظ داخل سجل الإدارة.",
    "value_note_required": "اشرح القيمة التحريرية الموجودة فعلًا في نص المقال؛ الترجمة أو تغيير الكلمات وحدهما غير كافيين.",
    "invalid_evidence_url": "استخدم روابط HTTPS صحيحة للمصادر التي راجعتها، كل رابط في سطر.",
    "missing_evidence_url": "أضف رابطًا واحدًا على الأقل للمصدر الذي تحققت منه.",
    "too_many_evidence_urls": "استخدم خمسة روابط للمصادر كحد أقصى في هذه المراجعة.",
}
