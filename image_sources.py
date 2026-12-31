"""Independent adapters for querying openly licensed image catalogues.

The Openverse adapter receives app-specific helpers as callables so it can be tested
without importing the Flask application or coupling this module to database state.
"""
from __future__ import annotations

import json
import re
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import quote, urlparse


class ImageLookupDiagnostics:
    """Per-search outcomes, separate from the provider's cumulative health counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests = 0
        self.successful_requests = 0
        self.failed_requests = 0
        self.failures: dict[str, set[str]] = {}
        self.deadline_reached = False

    def request(self, provider: str, *, success: bool, reason: str = "") -> None:
        with self._lock:
            self.requests += 1
            if success:
                self.successful_requests += 1
            else:
                self.failed_requests += 1
                self.failures.setdefault(provider, set()).add(reason or "request_failed")

    def unavailable(self, provider: str, reason: str) -> None:
        # A skipped cooled provider is not another HTTP request or another error.
        with self._lock:
            self.failures.setdefault(provider, set()).add(reason or "request_failed")

    def deadline(self) -> None:
        with self._lock:
            self.deadline_reached = True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            reasons = {reason for values in self.failures.values() for reason in values}
            reason = "no_relevant_candidate"
            if self.deadline_reached:
                reason = "search_deadline_reached"
            elif reasons and self.successful_requests:
                reason = "partial_provider_failure"
            elif reasons:
                reason = "rate_limited" if reasons == {"rate_limited"} else "provider_unavailable"
            return {
                "requests": self.requests,
                "successful_requests": self.successful_requests,
                "failed_requests": self.failed_requests,
                "provider_failures": {key: sorted(value) for key, value in sorted(self.failures.items())},
                "failure_reason": reason,
            }


IMAGE_LOOKUP_DIAGNOSTICS: ContextVar[ImageLookupDiagnostics | None] = ContextVar(
    "image_lookup_diagnostics", default=None,
)


class ImageProviderHealth:
    """Bounded diagnostics for catalogue requests; never keep URLs or exception bodies."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, dict[str, Any]] = {}

    def cooling_down(self, provider: str) -> bool:
        return bool(self.cooldown_reason(provider))

    def cooldown_reason(self, provider: str) -> str:
        with self._lock:
            row = self._rows.get(provider, {})
            if float(row.get("retry_at", 0)) > time.monotonic():
                return str(row.get("reason") or "request_failed")
        return ""

    def record(self, provider: str, state: str, *, reason: str = "", elapsed: float = 0,
               cooldown: float = 0, request: bool = False) -> None:
        trace = IMAGE_LOOKUP_DIAGNOSTICS.get()
        if request and trace is not None:
            trace.request(provider, success=state != "error", reason=reason)
        with self._lock:
            row = self._rows.setdefault(provider, {
                "provider": provider, "requests": 0, "matches": 0, "empty": 0, "errors": 0,
            })
            if request:
                row["requests"] += 1
            if state in {"matched", "empty", "error"}:
                row[{"matched": "matches", "empty": "empty", "error": "errors"}[state]] += 1
            row.update({
                "state": state, "reason": reason,
                "last_checked_at": datetime.now(timezone.utc).isoformat(),
                "elapsed_seconds": round(max(0, elapsed), 3),
                "retry_at": time.monotonic() + max(0, cooldown),
            })

    def result(self, provider: str, matched: bool, elapsed: float) -> None:
        with self._lock:
            previous = dict(self._rows.get(provider, {}))
        # An API error is different from an HTTP success with no relevant result.
        if previous.get("state") == "error":
            return
        self.record(provider, "matched" if matched else "empty", elapsed=elapsed)

    def snapshot(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            return [
                {**{k: v for k, v in row.items() if k != "retry_at"},
                 "cooldown_remaining_seconds": max(0, int(row.get("retry_at", 0) - now))}
                for _, row in sorted(self._rows.items())
            ]


def image_topic_flags(text: str) -> set[str]:
    """Route specialist catalogues using subjects, not merely the broad section."""
    text = (text or "").casefold()
    topics = {
        "space": r"\b(?:nasa|space|moon|mars|planet|orbit|rocket|satellite|astronaut|telescope|galaxy|asteroid|comet|artemis|hubble|webb)\b|ناسا|الفضاء|فضائي|المريخ|القمر|تلسكوب|مجرة|كويكب|قمر صناعي",
        "earth": r"\b(?:climate|hurricane|wildfire|flood|flooding|glacier|arctic|antarctic|earthquake)\b|مناخ|إعصار|فيضانات|زلزال|حرائق الغابات",
        "medicine": r"\b(?:medical|medicine|health|anatomy|disease|vaccine|virus|bacteria|surgery|hospital|microscope)\b|طبي|الطب|الصحة|لقاح|فيروس|مستشفى|جراحة|تشريح",
        "heritage": r"\b(?:history|historic|historical|archive|archaeology|heritage|antique|ancient|manuscript|museum|painting|sculpture|artwork)\b|تاريخ|تراث|آثار|مخطوط|متحف|المتاحف|لوحة|لوحات|نحت",
    }
    return {name for name, pattern in topics.items() if re.search(pattern, text)}


def photographic_subject_query(text: str) -> str:
    """Short fallback for an object explicitly named in the source, never a section stock query."""
    text = (text or "").casefold()
    subjects = (
        (r"\boil tankers?\b|ناقلات النفط|ناقلة نفط", "oil tanker"),
        (r"\bcontainer ships?\b|سفن الحاويات|سفينة حاويات", "container ship"),
        (r"\b(?:james )?webb(?: space)? telescope\b|تلسكوب جيمس ويب", "James Webb telescope"),
        (r"\bsolar panels?\b|الألواح الشمسية|ألواح شمسية", "solar panel"),
        (r"\bwind turbines?\b|توربينات الرياح|توربين رياح", "wind turbine"),
        (r"\bsemiconductor chips?\b|رقائق أشباه الموصلات", "semiconductor chip"),
        (r"\btelecommunications? towers?\b|أبراج الاتصالات|برج اتصالات", "telecommunications tower"),
        (r"\belectric vehicles?\b|السيارات الكهربائية|سيارة كهربائية", "electric vehicle"),
    )
    return next((query for pattern, query in subjects if re.search(pattern, text)), "")


def canonical_cc_license(value: str) -> str:
    """Canonicalize a linked CC deed without accepting NC, ND or lookalike hosts."""
    try:
        parsed = urlparse(value or "")
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").casefold() not in {
        "creativecommons.org", "www.creativecommons.org",
    } or parsed.username or parsed.password:
        return ""
    path = re.sub(r"/(?:deed\.[A-Za-z_-]+|legalcode)/?$", "", parsed.path).rstrip("/")
    for code in ("cc0", "pdm", "by", "by-sa"):
        candidate = "https://creativecommons.org" + path + "/"
        if openverse_license_url_ok(code, candidate):
            return candidate
    return ""


class _ItemLicenseLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.licenses: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in {"a", "link"} and "license" in (values.get("rel") or "").casefold().split():
            license_url = canonical_cc_license(values.get("href") or "")
            if license_url:
                self.licenses.add(license_url)


def origin_page_confirms_license(page: str, expected_license: str) -> bool:
    """Only explicit rel=license links count; footer text or licence menus do not."""
    expected = canonical_cc_license(expected_license)
    if not expected:
        return False
    parser = _ItemLicenseLinks()
    parser.feed(page)
    return expected in parser.licenses


def openverse_license_url_ok(license_code: str, license_url: str) -> bool:
    """Accept only HTTPS item-level licences that allow commercial reuse."""
    code = (license_code or "").casefold().strip()
    try:
        parsed = urlparse(license_url)
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").casefold()
        not in {"creativecommons.org", "www.creativecommons.org"}
    ):
        return False
    path = parsed.path.casefold().rstrip("/")
    if code == "cc0":
        return path == "/publicdomain/zero/1.0"
    if code == "pdm":
        return path == "/publicdomain/mark/1.0"
    if code == "by":
        return bool(re.fullmatch(r"/licenses/by/(?:2\.0|3\.0|4\.0)", path))
    if code == "by-sa":
        return bool(re.fullmatch(r"/licenses/by-sa/(?:2\.0|3\.0|4\.0)", path))
    return False


def search_openverse_image(
    title: str,
    *,
    timeout_seconds: int,
    clean_text_fn: Callable[[Any, int], str],
    query_fn: Callable[[str, int], str],
    match_score_fn: Callable[[str, str], float],
    https_url_fn: Callable[[Any, set[str] | None], str],
    request_factory: Callable[..., Any],
    urlopen_func: Callable[..., Any],
    now_fn: Callable[[], Any],
    logger: Any,
    fetch_json_fn: Callable[[Any, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Find a relevant CC0/PDM/CC BY/CC BY-SA image and retain provenance."""
    title = clean_text_fn(title, 200)
    if not title:
        return {}
    query = query_fn(title, 6) or title[:180]
    from urllib.parse import urlencode

    params = urlencode({
        "q": query,
        "license": "cc0,pdm,by,by-sa",
        "license_type": "commercial",
        "extension": "jpg,jpeg,png,webp",
        "page_size": 20,
        "page": 1,
        "mature": "false",
        "filter_dead": "true",
    })
    request_obj = request_factory(
        "https://api.openverse.org/v1/images/?" + params,
        headers={
            "Accept": "application/json",
            "User-Agent": "WorldPulseNews/2.0 (+licensed news image discovery)",
        },
    )
    try:
        if fetch_json_fn is not None:
            data = fetch_json_fn(request_obj, 2_000_000)
        else:
            with urlopen_func(request_obj, timeout=timeout_seconds) as response:
                data = json.loads(response.read(2_000_000).decode("utf-8", errors="replace"))
        ranked: list[tuple[float, dict[str, Any]]] = []
        for item in (data.get("results") or [])[:20]:
            if not isinstance(item, dict) or item.get("mature") is True:
                continue
            license_code = str(item.get("license") or "").casefold().strip()
            license_url = https_url_fn(item.get("license_url"), {"creativecommons.org"})
            if not openverse_license_url_ok(license_code, license_url):
                continue
            image_url = https_url_fn(item.get("url"), None)
            item_page = https_url_fn(item.get("foreign_landing_url"), None)
            if not image_url or not item_page:
                continue
            try:
                width = int(item.get("width") or 0)
                height = int(item.get("height") or 0)
            except (ValueError, TypeError):
                width, height = 0, 0
            if width and width < 500:
                continue
            if width and height and (height <= 0 or width / height < 0.8):
                continue
            creator = clean_text_fn(item.get("creator") or "", 180)
            creator_url = https_url_fn(item.get("creator_url"), None)
            if license_code in {"by", "by-sa"} and not creator:
                continue
            item_title = clean_text_fn(item.get("title") or "", 240)
            tags = item.get("tags") or []
            if isinstance(tags, list):
                tag_text = " ".join(
                    clean_text_fn(tag.get("name") if isinstance(tag, dict) else tag, 80)
                    for tag in tags[:20]
                )
            else:
                tag_text = clean_text_fn(tags, 500)
            evidence = " ".join((item_title, tag_text, creator))
            score = max(
                match_score_fn(query, evidence),
                match_score_fn(title, evidence),
            )
            if score <= 0:
                continue
            version = str(item.get("license_version") or "")
            if license_code == "cc0":
                license_label = "CC0 1.0"
            elif license_code == "pdm":
                license_label = "Public Domain Mark 1.0"
            elif license_code == "by-sa":
                license_label = "CC BY-SA " + version if version else "CC BY-SA"
            else:
                license_label = "CC BY " + version if version else "CC BY"
            identifier = str(item.get("id") or "").strip()
            # Fetch from Openverse's own thumbnail endpoint for safe, durable server-side caching.
            # The original item URL remains the attribution destination.
            thumbnail_url = (
                "https://api.openverse.org/v1/images/" + quote(identifier, safe="") + "/thumb/?full_size=true&compressed=true"
                if identifier and re.fullmatch(r"[A-Za-z0-9_-]{8,100}", identifier)
                else ""
            )
            result = {
                "image_url": image_url,
                "image_cache_url": thumbnail_url,
                "image_source": "openverse_licensed",
                "image_credit": creator or "Creator not listed · see original item",
                "image_credit_url": creator_url or item_page,
                "image_provider_url": item_page,
                "image_license_url": license_url,
                "image_checked_at": now_fn(),
                "image_title": item_title,
                "_image_rights_evidence": {
                    "catalogue": "Openverse", "catalogue_id": identifier,
                    "catalogue_source": str(item.get("source") or "")[:80],
                    "license_code": license_code, "license_version": version,
                    "original_item_url": item_page,
                    "original_verification": "pending",
                },
                "_image_relevance_evidence": evidence,
                "image_license_label": license_label,
                "_image_relevance_score": score,
            }
            ranked.append((score, result))
        if not ranked:
            return {}
        ranked.sort(key=lambda entry: entry[0], reverse=True)
        result = dict(ranked[0][1])
        if len(ranked) > 1:
            # Keep a small alternative set: the best metadata match can still be
            # off-topic or unsuitable when its actual pixels are reviewed.
            result["_image_candidates"] = [dict(item) for _score, item in ranked[1:3]]
        return result
    except Exception as exc:
        # Avoid leaking upstream response bodies, credentials or full request URLs to logs.
        logger.debug("Openverse image lookup failed (%s)", type(exc).__name__)
        return {}
