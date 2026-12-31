"""Small, durable operations primitives for the single-writer newsroom.

The lease is a PostgreSQL row, not a session advisory lock: it works with
transaction poolers. A writer must lock/validate that row in the same transaction
as a queue or article write. Expired owners cannot revive their lease.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import json
import logging
import secrets
import threading
import time
from typing import Any, Callable

logger = logging.getLogger("world_pulse.operations")

OPERATIONS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS world_pulse_job_leases (
    job_key TEXT PRIMARY KEY,
    owner_token TEXT NOT NULL,
    job_kind TEXT NOT NULL,
    acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS world_pulse_operation_runs (
    run_id TEXT PRIMARY KEY,
    job_kind TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running',
    stage TEXT NOT NULL DEFAULT 'starting',
    counts JSONB NOT NULL DEFAULT '{}'::jsonb,
    reason TEXT NOT NULL DEFAULT '',
    elapsed_seconds DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS world_pulse_operation_runs_started
    ON world_pulse_operation_runs (started_at DESC);
CREATE TABLE IF NOT EXISTS world_pulse_admin_request_audit (
    id BIGSERIAL PRIMARY KEY,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    endpoint TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    response_status INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS world_pulse_admin_login_limits (
    client_key TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL,
    window_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# These tables are used through Flask's private PostgreSQL connection, never
# through the browser/Data API. Keep this list explicit; unrelated tables and
# default privileges belong to their own applications.
PRIVATE_APP_TABLES = (
    "world_pulse_articles",
    "world_pulse_controls",
    "world_pulse_runtime_state",
    "world_pulse_generated_images",
    "world_pulse_catalogued_images",
    "world_pulse_editorial_reviews",
    "world_pulse_job_leases",
    "world_pulse_operation_runs",
    "world_pulse_admin_request_audit",
    "world_pulse_admin_login_limits",
)

PRIVATE_APP_SCHEMA_SECURITY_SQL = f"""
DO $world_pulse_private_access$
DECLARE
    app_table TEXT;
    table_ref REGCLASS;
    owned_sequence REGCLASS;
    api_role TEXT;
BEGIN
    FOREACH app_table IN ARRAY ARRAY[{', '.join("'" + name + "'" for name in PRIVATE_APP_TABLES)}]
    LOOP
        table_ref := to_regclass(format('%I.%I', current_schema(), app_table));
        IF table_ref IS NULL THEN
            CONTINUE;
        END IF;
        -- Default deny for ordinary roles even if a grant is later reintroduced.
        -- Do not FORCE RLS: the private owner and BYPASSRLS roles retain access.
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', table_ref);
        EXECUTE format('REVOKE ALL PRIVILEGES ON TABLE %s FROM PUBLIC', table_ref);
        FOR api_role IN
            SELECT rolname FROM pg_catalog.pg_roles
            WHERE rolname IN ('anon', 'authenticated')
        LOOP
            EXECUTE format('REVOKE ALL PRIVILEGES ON TABLE %s FROM %I', table_ref, api_role);
        END LOOP;
        -- Serial/identity sequences owned by these tables only. In particular,
        -- do not change sequences belonging to an unrelated application.
        FOR owned_sequence IN
            SELECT dep.objid::regclass
            FROM pg_catalog.pg_depend dep
            JOIN pg_catalog.pg_class sequence_relation ON sequence_relation.oid = dep.objid
            WHERE dep.classid = 'pg_catalog.pg_class'::regclass
              AND dep.refclassid = 'pg_catalog.pg_class'::regclass
              AND dep.refobjid = table_ref
              AND dep.deptype IN ('a', 'i')
              AND sequence_relation.relkind = 'S'
        LOOP
            EXECUTE format('REVOKE ALL PRIVILEGES ON SEQUENCE %s FROM PUBLIC', owned_sequence);
            FOR api_role IN
                SELECT rolname FROM pg_catalog.pg_roles
                WHERE rolname IN ('anon', 'authenticated')
            LOOP
                EXECUTE format('REVOKE ALL PRIVILEGES ON SEQUENCE %s FROM %I', owned_sequence, api_role);
            END LOOP;
        END LOOP;
    END LOOP;
END;
$world_pulse_private_access$;
"""

STAGES = {
    "starting": "بدء الدورة",
    "archive": "فحص الأرشيف",
    "queue": "تنظيم الانتظار",
    "discovery": "اكتشاف الأخبار",
    "selection": "اختيار المادة",
    "editorial": "تحرير المادة",
    "saving": "حفظ الخبر",
    "images": "استكمال الصور",
    "complete": "اكتملت الدورة",
    "deferred": "مؤجلة",
    "error": "تحتاج متابعة",
    "interrupted": "انقطع التشغيل",
}

ADMIN_ACTIONS_AR = {
    "login_success": "دخول الإدارة", "admin_logout": "تسجيل الخروج",
    "hide_article": "إخفاء خبر", "unhide_article": "إظهار خبر",
    "save_article": "حفظ تحرير خبر", "create_article": "إضافة خبر",
    "save_article_image": "حفظ صورة خبر", "remove_image": "إزالة صورة",
    "refresh_article_image": "إعادة فحص صورة خبر", "refresh_images": "استكمال الصور",
    "toggle": "تغيير حالة مصدر", "test_image_search": "اختبار بحث الصور",
    "test_image_storage": "اختبار تخزين الصور", "retry_editorial": "إتاحة إعادة التحرير",
    "approve_review": "اعتماد مراجعة", "revoke_review": "سحب اعتماد مراجعة",
    "run_audit": "تدقيق الأرشيف", "download_backup": "تنزيل نسخة احتياطية",
}


class LeaseLost(RuntimeError):
    """The worker no longer owns the database write lease."""


def _iso(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value or "")


def safe_counts(values: dict[str, Any]) -> dict[str, int | float]:
    """Only bounded numeric counters belong in the operational record."""
    allowed = {
        "queue_before", "queue_after", "fetched", "queued", "selected",
        "editorial_retries", "translated", "saved", "images_attempted",
        "images_found", "image_updates", "discovery_due", "rejected",
    }
    result = {}
    for key, value in values.items():
        if key in allowed and isinstance(value, (int, float)):
            result[key] = max(0, min(10_000_000, value))
    return result


class OperationsStore:
    def __init__(self, connect: Callable, release: Callable, ensure: Callable, *,
                 lease_seconds: int = 600, history_limit: int = 120):
        self.connect = connect
        self.release = release
        self.ensure = ensure
        self.lease_seconds = max(120, min(1800, int(lease_seconds)))
        self.history_limit = max(20, min(500, int(history_limit)))

    def _transaction(self, operation: Callable, default: Any = None):
        connection = None
        try:
            if not self.ensure():
                return default
            connection = self.connect()
            if connection is None:
                return default
            with connection.cursor() as cursor:
                result = operation(cursor)
            connection.commit()
            return result
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except Exception:
                    pass
            logger.warning("Operations storage unavailable (reason=%s)", type(exc).__name__)
            return default
        finally:
            if connection is not None:
                try:
                    self.release(connection)
                except Exception as exc:
                    logger.warning("Operations connection cleanup failed (reason=%s)", type(exc).__name__)

    def claim(self, kind: str) -> tuple[str, str]:
        owner = secrets.token_hex(24)

        def acquire(cur):
            cur.execute(
                """INSERT INTO world_pulse_job_leases
                   (job_key, owner_token, job_kind, acquired_at, expires_at)
                   VALUES ('newsroom_writer', %s, %s, NOW(), NOW() + %s * INTERVAL '1 second')
                   ON CONFLICT (job_key) DO UPDATE SET
                     owner_token = EXCLUDED.owner_token, job_kind = EXCLUDED.job_kind,
                     acquired_at = NOW(), expires_at = EXCLUDED.expires_at
                   WHERE world_pulse_job_leases.expires_at <= NOW()
                   RETURNING owner_token""",
                (owner, kind, self.lease_seconds),
            )
            return ("acquired", owner) if cur.fetchone() else ("busy", "")

        return self._transaction(acquire, ("unavailable", ""))

    def renew(self, owner: str) -> bool:
        def renew(cur):
            cur.execute(
                """UPDATE world_pulse_job_leases
                   SET expires_at = NOW() + %s * INTERVAL '1 second'
                   WHERE job_key = 'newsroom_writer' AND owner_token = %s
                     AND expires_at > NOW()""",
                (self.lease_seconds, owner),
            )
            return cur.rowcount == 1
        return bool(self._transaction(renew, False))

    @staticmethod
    def fence(cur, owner: str) -> None:
        cur.execute(
            """SELECT owner_token FROM world_pulse_job_leases
               WHERE job_key = 'newsroom_writer' AND owner_token = %s
                 AND expires_at > NOW() FOR UPDATE""", (owner,),
        )
        if not cur.fetchone():
            raise LeaseLost("newsroom_lease_lost")

    def release_lease(self, owner: str) -> bool:
        def release(cur):
            cur.execute(
                "DELETE FROM world_pulse_job_leases WHERE job_key = 'newsroom_writer' AND owner_token = %s",
                (owner,),
            )
            return cur.rowcount == 1
        return bool(self._transaction(release, False))

    def start_run(self, run_id: str, kind: str) -> bool:
        def start(cur):
            self.fence(cur, run_id)
            cur.execute(
                """UPDATE world_pulse_operation_runs SET status = 'interrupted',
                   stage = 'interrupted', ended_at = NOW(), updated_at = NOW(), reason = 'lease_expired'
                   WHERE status = 'running' AND run_id <> %s""", (run_id,),
            )
            cur.execute(
                "INSERT INTO world_pulse_operation_runs (run_id, job_kind) VALUES (%s, %s)",
                (run_id, kind),
            )
            return True
        return bool(self._transaction(start, False))

    def progress(self, run_id: str, stage: str, counts: dict[str, Any]) -> bool:
        stage = stage if stage in STAGES else "starting"

        def update(cur):
            self.fence(cur, run_id)
            cur.execute(
                """UPDATE world_pulse_operation_runs SET stage = %s,
                   counts = counts || %s::jsonb, updated_at = NOW()
                   WHERE run_id = %s AND status = 'running'""",
                (stage, json.dumps(safe_counts(counts)), run_id),
            )
            return cur.rowcount == 1
        return bool(self._transaction(update, False))

    def finish(self, run_id: str, status: str, reason: str, elapsed: float) -> bool:
        status = status if status in {"success", "error", "deferred"} else "error"
        # Only fixed diagnostic identifiers, never exception text, URLs or credentials.
        reason = reason if reason in {
            "", "no_eligible_story", "database_unavailable", "lease_lost",
            "refresh_failed", "image_repair_finished", "deferred_by_lock",
        } else "refresh_failed"

        def finish(cur):
            cur.execute(
                """UPDATE world_pulse_operation_runs SET status = %s, stage = %s,
                   reason = %s, ended_at = NOW(), updated_at = NOW(), elapsed_seconds = %s
                   WHERE run_id = %s AND status = 'running'""",
                (status, "complete" if status == "success" else status,
                 reason, round(max(0, elapsed), 3), run_id),
            )
            cur.execute(
                """DELETE FROM world_pulse_operation_runs WHERE run_id IN
                   (SELECT run_id FROM world_pulse_operation_runs WHERE status <> 'running'
                    ORDER BY started_at DESC OFFSET %s)""", (self.history_limit,),
            )
            return True
        return bool(self._transaction(finish, False))

    def snapshot(self) -> dict[str, Any]:
        def read(cur):
            cur.execute(
                """SELECT job_kind, started_at, updated_at, ended_at, status, stage,
                          counts, reason, elapsed_seconds
                   FROM world_pulse_operation_runs ORDER BY started_at DESC LIMIT 24"""
            )
            runs = []
            for row in cur.fetchall():
                counts = row[6] if isinstance(row[6], dict) else {}
                runs.append({
                    "kind": row[0], "started_at": _iso(row[1]), "updated_at": _iso(row[2]),
                    "ended_at": _iso(row[3]), "status": row[4], "stage": row[5],
                    "stage_label": STAGES.get(row[5], row[5]), "counts": counts,
                    "reason": row[7], "elapsed_seconds": round(float(row[8] or 0), 1),
                })
            cur.execute(
                """SELECT job_kind, acquired_at, expires_at FROM world_pulse_job_leases
                   WHERE job_key = 'newsroom_writer' AND expires_at > NOW()"""
            )
            lease = cur.fetchone()
            cur.execute(
                """SELECT occurred_at, endpoint, action, target, response_status
                   FROM world_pulse_admin_request_audit ORDER BY id DESC LIMIT 20"""
            )
            audit = [{"at": _iso(row[0]), "endpoint": row[1], "action": row[2],
                      "action_label": ADMIN_ACTIONS_AR.get(row[2], "طلب إدارة"),
                      "target": row[3], "response_status": row[4]} for row in cur.fetchall()]
            return {
                "available": True, "runs": runs, "audit": audit,
                "active": ({"kind": lease[0], "started_at": _iso(lease[1]),
                            "expires_at": _iso(lease[2])} if lease else None),
            }
        return self._transaction(read, {"available": False, "runs": [], "audit": [], "active": None})

    def audit_request(self, endpoint: str, action: str, target: str, status: int) -> bool:
        def write(cur):
            cur.execute(
                """INSERT INTO world_pulse_admin_request_audit
                   (endpoint, action, target, response_status) VALUES (%s, %s, %s, %s)""",
                (endpoint[:80], action[:64], target[:220], int(status)),
            )
            cur.execute(
                """DELETE FROM world_pulse_admin_request_audit WHERE id IN
                   (SELECT id FROM world_pulse_admin_request_audit ORDER BY id DESC OFFSET 200)
                   OR occurred_at < NOW() - INTERVAL '30 days'"""
            )
            return True
        return bool(self._transaction(write, False))

    def login_attempt(self, client_key: str, *, limit: int, window: int) -> tuple[bool, int] | None:
        def reserve(cur):
            cur.execute(
                """INSERT INTO world_pulse_admin_login_limits
                   (client_key, attempts, window_started_at, updated_at) VALUES (%s, 1, NOW(), NOW())
                   ON CONFLICT (client_key) DO UPDATE SET
                     attempts = CASE WHEN world_pulse_admin_login_limits.window_started_at
                       <= NOW() - %s * INTERVAL '1 second' THEN 1
                       ELSE LEAST(world_pulse_admin_login_limits.attempts + 1, 1000000) END,
                     window_started_at = CASE WHEN world_pulse_admin_login_limits.window_started_at
                       <= NOW() - %s * INTERVAL '1 second' THEN NOW()
                       ELSE world_pulse_admin_login_limits.window_started_at END,
                     updated_at = NOW()
                   RETURNING attempts, EXTRACT(EPOCH FROM
                     (window_started_at + %s * INTERVAL '1 second' - NOW()))""",
                (client_key, window, window, window),
            )
            row = cur.fetchone()
            cur.execute(
                """DELETE FROM world_pulse_admin_login_limits WHERE client_key IN
                   (SELECT client_key FROM world_pulse_admin_login_limits
                    ORDER BY updated_at DESC OFFSET 1000)
                   OR updated_at < NOW() - INTERVAL '1 day'"""
            )
            return (int(row[0]) <= limit, max(1, int(float(row[1] or 1))))
        return self._transaction(reserve, None)

    def clear_login_attempts(self, client_key: str) -> None:
        self._transaction(lambda cur: cur.execute(
            "DELETE FROM world_pulse_admin_login_limits WHERE client_key = %s", (client_key,)
        ))


class LocalLoginLimiter:
    """Bounded fallback and fast rejection while persistent storage is unavailable."""
    def __init__(self, *, limit: int = 5, window: int = 900, capacity: int = 1000):
        self.limit, self.window, self.capacity = limit, window, capacity
        self._entries: OrderedDict[str, tuple[int, float]] = OrderedDict()
        self._lock = threading.Lock()

    def attempt(self, key: str, now: float | None = None) -> tuple[bool, int]:
        now = time.monotonic() if now is None else now
        with self._lock:
            count, start = self._entries.pop(key, (0, now))
            if now - start >= self.window:
                count, start = 0, now
            count += 1
            self._entries[key] = (count, start)
            while len(self._entries) > self.capacity:
                self._entries.popitem(last=False)
            return count <= self.limit, max(1, int(self.window - (now - start)))

    def reset(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)
