"""Public URL and indexing regressions for section and article pages."""
import unittest
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import app as news
from tests.test_site_experience import VALID_EN_BODY


class HeadLinks(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.links = []
        self.meta = []
        self.feed(source)

    def handle_starttag(self, tag, attributes):
        if tag == "link":
            self.links.append(dict(attributes))
        elif tag == "meta":
            self.meta.append(dict(attributes))


class SearchMetadataTests(unittest.TestCase):
    def listing(self, query):
        story = {
            "slug": "metadata-story", "category": "technology",
            "category_label": "Technology", "title": "New instrument research",
            "summary": "A report describing the instrument and planned observations.",
            "content": VALID_EN_BODY, "original_language": "en", "display_language": "en",
            "image_url": "/media/editorial.svg", "image_fallback_url": "/media/editorial.svg",
            "source_name": "NASA", "source_url": "https://www.nasa.gov/example",
            "read_minutes": 1, "published_label": "31 December 2026", "is_demo": False,
        }
        items = [dict(story, slug=f"metadata-story-{index}") for index in range(40)]
        with patch.object(news, "_maybe_start_refresh"), patch.object(news, "_get_display_stories", return_value=items):
            response = news.app.test_client().get("/" + query)
        self.assertEqual(response.status_code, 200)
        return HeadLinks(response.get_data(as_text=True))

    def test_paginated_section_has_its_own_canonical_without_tracking_parameters(self):
        page = self.listing("?lang=en&category=technology&page=2&utm_source=test")
        canonical = next(link["href"] for link in page.links if link.get("rel") == "canonical")
        self.assertEqual(parse_qs(urlsplit(canonical).query), {
            "lang": ["en"], "category": ["technology"], "page": ["2"],
        })
        self.assertFalse(any(link.get("hreflang") for link in page.links))

    def test_section_language_links_preserve_section_and_first_page_is_normalized(self):
        page = self.listing("?lang=en&category=technology&page=1")
        alternates = [link for link in page.links if link.get("hreflang")]
        self.assertEqual({link["hreflang"] for link in alternates}, {"ar", "en"})
        for link in alternates:
            self.assertEqual(parse_qs(urlsplit(link["href"]).query), {
                "lang": [link["hreflang"]], "category": ["technology"],
            })
        home = self.listing("?lang=en&category=all&page=1")
        canonical = next(link["href"] for link in home.links if link.get("rel") == "canonical")
        self.assertEqual(parse_qs(urlsplit(canonical).query), {"lang": ["en"]})

    def test_missing_page_is_not_indexable(self):
        with patch.object(news, "_maybe_start_refresh"):
            response = news.app.test_client().get("/does-not-exist?lang=en")
        self.assertEqual(response.status_code, 404)
        head = HeadLinks(response.get_data(as_text=True))
        robots = next(meta["content"] for meta in head.meta if meta.get("name") == "robots")
        self.assertIn("noindex", robots)
        self.assertFalse(any(link.get("rel") == "canonical" for link in head.links))

    def test_news_sitemap_excludes_future_and_expired_publication_dates(self):
        now = datetime.now(timezone.utc)
        base = {
            "source_url": "https://www.nasa.gov/example", "title": "New mission instrument",
            "summary": "The agency described its research plan and the planned observations.",
            "content": VALID_EN_BODY, "display_language": "en", "original_language": "en",
        }
        rows = [dict(base, slug=slug, published_at=when) for slug, when in (
            ("fresh-story", now - timedelta(hours=1)),
            ("future-story", now + timedelta(days=1)),
            ("old-story", now - timedelta(days=3)),
        )]
        with patch.object(news, "_get_display_stories", side_effect=lambda lang: rows if lang == "en" else []):
            response = news.app.test_client().get("/news-sitemap.xml")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("fresh-story", body)
        self.assertNotIn("future-story", body)
        self.assertNotIn("old-story", body)


if __name__ == "__main__":
    unittest.main()
