"""Bounded, thread-safe observations for publisher discovery.

This module performs no network or database calls. The application loads and saves
one snapshot per discovery cycle, instead of opening a connection from every feed
thread. Timestamps are UTC wall time so backoff survives process restarts.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import threading
import time
from typing import Any


STATE_KEY = "news_source_observations_v1"
RESULT_LABELS_AR = {
    "ok": "أعاد مواد قابلة للفحص",
    "empty": "نجح الطلب دون مواد للمصدر",
    "ineligible": "وصلت مواد دون مقتطف مؤهل",
    "http_error": "رفض خادم المصدر الطلب",
    "timeout": "انتهت مهلة الطلب",
    "network_error": "تعذر الاتصال",
    "parse_error": "استجابة غير صالحة كتغذية أخبار",
    "error": "تعذر إكمال الطلب",
    "cooldown": "انتظار قبل إعادة المحاولة",
    "not_checked": "لم يُفحص بعد",
}
REJECTION_LABELS_AR = {
    "invalid_entry": "عنوان أو رابط غير صالح",
    "publisher_unknown": "ناشر غير موثق في النتيجة",
    "outside_catalogue": "خارج كتالوج القسم واللغة",
    "disabled": "المصدر موقوف",
    "rights": "سياسة الحقوق",
    "language": "لغة مختلفة",
    "section_title": "عنوان قسم بدل خبر",
    "stale": "خبر قديم أو تاريخ غير مناسب",
    "headline_only": "عنوان ورابط فقط",
    "thin_excerpt": "مقتطف لا يكفي للتحرير",
    "duplicate": "مكرر في دورة الاكتشاف",
}


def utc_timestamp(value: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if value is None else value, timezone.utc).isoformat()


def timestamp_epoch(value: Any) -> float:
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0


def source_key(category: str, language: str, domain: str) -> str:
    return f"news:{category}:{language}:{domain}"


class SourceObservations:
    """Keep counters and the latest result for a bounded publisher catalogue."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.records: dict[str, dict[str, Any]] = {}
        self.last_batch: dict[str, Any] = {}
        self.loaded_at = 0.0
        self.persisted_at = ""
        self.generation = 0
        self.saved_generation = 0
        self.network_requests = 0

    def _row(self, category: str, language: str, domain: str) -> dict[str, Any]:
        key = source_key(category, language, domain)
        if key not in self.records:
            # The caller passes only configured domains. Retain an extra hard bound
            # as protection against a malformed restored snapshot or caller.
            if len(self.records) >= 256:
                oldest = min(self.records, key=lambda item: self.records[item].get("last_checked_at", ""))
                self.records.pop(oldest, None)
            self.records[key] = {
                "key": key, "category": category, "lang": language, "domain": domain,
                "transports": {}, "queued_total": 0, "published_total": 0,
                "last_queued_at": "", "last_published_at": "", "last_checked_at": "",
            }
        return self.records[key]

    def needs_load(self, now: float | None = None) -> bool:
        with self.lock:
            return (time.time() if now is None else now) - self.loaded_at >= 120 and self.generation == self.saved_generation

    def restore(self, value: Any, allowed_keys: set[str], *, now: float | None = None) -> None:
        with self.lock:
            self.loaded_at = time.time() if now is None else now
            if self.generation != self.saved_generation or not isinstance(value, dict):
                return
            if value.get("version") != 1:
                return
            records = value.get("sources")
            if not isinstance(records, list):
                return
            self.records = {
                str(row["key"]): deepcopy(row)
                for row in records[:256]
                if isinstance(row, dict) and row.get("key") in allowed_keys
                and isinstance(row.get("transports"), dict)
            }
            self.last_batch = deepcopy(value.get("last_batch")) if isinstance(value.get("last_batch"), dict) else {}
            self.persisted_at = str(value.get("persisted_at") or "")
            self.network_requests = max(0, int(value.get("network_requests_total") or 0))

    def mark_load_attempt(self) -> None:
        with self.lock:
            self.loaded_at = time.time()

    def snapshot(self) -> tuple[int, dict[str, Any]]:
        with self.lock:
            return self.generation, {
                "version": 1,
                "sources": deepcopy(list(self.records.values())),
                "last_batch": deepcopy(self.last_batch),
                "persisted_at": self.persisted_at,
                "network_requests_total": self.network_requests,
            }

    def acknowledge_save(self, generation: int, persisted_at: str) -> None:
        with self.lock:
            self.saved_generation = generation
            self.persisted_at = persisted_at

    def dirty(self) -> bool:
        with self.lock:
            return self.generation != self.saved_generation

    def note_request(self) -> None:
        with self.lock:
            self.network_requests += 1
            self.generation += 1

    def request_count(self) -> int:
        with self.lock:
            return self.network_requests

    def observe(
        self, category: str, language: str, domain: str, transport: str, *,
        outcome: str, received: int = 0, accepted: int = 0, eligible: int = 0,
        rejected: dict[str, int] | None = None, elapsed_ms: int = 0,
        http_status: int = 0, cooldown_seconds: int = 0, now: float | None = None,
    ) -> None:
        current = time.time() if now is None else now
        stamp = utc_timestamp(current)
        with self.lock:
            row = self._row(category, language, domain)
            row["last_checked_at"] = stamp
            state = row["transports"].setdefault(transport, {"requests_total": 0, "failures_total": 0})
            if outcome != "cooldown":
                state["requests_total"] = int(state.get("requests_total", 0)) + 1
                state["last_attempt_at"] = stamp
                state["last_http_status"] = http_status
                state["last_elapsed_ms"] = max(0, elapsed_ms)
                state["last_received"] = max(0, received)
                state["last_accepted"] = max(0, accepted)
                state["last_eligible"] = max(0, eligible)
                state["last_rejected"] = {key: max(0, int(count)) for key, count in (rejected or {}).items() if key in REJECTION_LABELS_AR and count}
                if outcome in {"ok", "empty", "ineligible"}:
                    state["last_success_at"] = stamp
                    state["cooldown_until"] = ""
                else:
                    state["failures_total"] = int(state.get("failures_total", 0)) + 1
                if cooldown_seconds:
                    state["cooldown_until"] = utc_timestamp(current + cooldown_seconds)
            state["last_result"] = outcome if outcome in RESULT_LABELS_AR else "error"
            self.generation += 1

    def cooldown_remaining(self, category: str, language: str, domain: str, transport: str, *, now: float | None = None) -> float:
        current = time.time() if now is None else now
        with self.lock:
            state = self.records.get(source_key(category, language, domain), {}).get("transports", {}).get(transport, {})
            return max(0.0, timestamp_epoch(state.get("cooldown_until")) - current)

    def request_due(self, category: str, language: str, domain: str, transport: str, minimum_seconds: int, *, now: float | None = None) -> bool:
        current = time.time() if now is None else now
        with self.lock:
            state = self.records.get(source_key(category, language, domain), {}).get("transports", {}).get(transport, {})
            return current - timestamp_epoch(state.get("last_attempt_at")) >= minimum_seconds and current >= timestamp_epoch(state.get("cooldown_until"))

    def reserve_attempt(self, category: str, language: str, domain: str, transport: str) -> None:
        with self.lock:
            row = self._row(category, language, domain)
            state = row["transports"].setdefault(transport, {"requests_total": 0, "failures_total": 0})
            state["last_attempt_at"] = utc_timestamp()
            self.generation += 1

    def progress(self, items: list[dict[str, Any]], stage: str, *, now: float | None = None) -> None:
        if stage not in {"queued", "published"}:
            return
        stamp = utc_timestamp(now)
        with self.lock:
            for item in items:
                category = str(item.get("category") or "")
                language = str(item.get("original_language") or "")
                domain = str(item.get("source_domain") or "")
                if not category or language not in {"ar", "en"} or not domain:
                    continue
                row = self._row(category, language, domain)
                row[f"{stage}_total"] = int(row.get(f"{stage}_total", 0)) + 1
                row[f"last_{stage}_at"] = stamp
                self.generation += 1

    def reject_candidate(self, item: dict[str, Any], reason: str) -> None:
        if reason not in REJECTION_LABELS_AR:
            return
        category = str(item.get("category") or "")
        language = str(item.get("original_language") or "")
        domain = str(item.get("source_domain") or "")
        if not category or language not in {"ar", "en"} or not domain:
            return
        with self.lock:
            row = self._row(category, language, domain)
            reasons = row.setdefault("pipeline_rejections", {})
            reasons[reason] = int(reasons.get(reason, 0)) + 1
            self.generation += 1

    def finish_batch(self, **values: Any) -> None:
        with self.lock:
            self.last_batch = {"completed_at": utc_timestamp(), **values}
            self.generation += 1
