"""Bounded, consistent application-data exports and empty-database restores.

This format covers public.world_pulse_* tables, including image BYTEA and JSONB.
It is not a replacement for the provider's full PostgreSQL/schema/Storage backup.
No database URL, credentials, or arbitrary executable SQL is written to the file.
Version 2 records column types and raw JSON text. Version 1 is refused because
it cannot distinguish a JSON null document from an SQL NULL value.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, BinaryIO, Iterator
from uuid import UUID

from psycopg2 import extensions, sql
from psycopg2.extras import Json

FORMAT = "nabd-news-application-backup"
VERSION = 2
MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_COMPRESSED_BYTES = MAX_UNCOMPRESSED_BYTES + 4 * 1024 * 1024
MAX_RECORD_BYTES = 48 * 1024 * 1024
JSON_TYPES = {"json", "jsonb"}
TABLE_NAME = re.compile(r"world_pulse_[a-z0-9_]{1,50}\Z")
COLUMN_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z")


class BackupError(ValueError):
    """A safe, non-secret reason why a snapshot cannot be used."""


@dataclass(frozen=True)
class JsonText:
    """PostgreSQL's JSON text, preserving numbers, duplicate keys and JSON null."""

    text: str


def encode_cell(value: Any) -> Any:
    if isinstance(value, JsonText):
        return {"type": "json_text", "value": value.text}
    if value is None or isinstance(value, (str, bool, int, float)):
        return {"type": "scalar", "value": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"type": "bytes", "value": base64.b64encode(value).decode("ascii")}
    if isinstance(value, datetime):
        return {"type": "datetime", "value": value.isoformat()}
    if isinstance(value, date):
        return {"type": "date", "value": value.isoformat()}
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, UUID):
        return {"type": "uuid", "value": str(value)}
    if isinstance(value, (list, dict)):
        return {"type": "json", "value": value}
    raise BackupError("unsupported_column_type")


def decode_cell(cell: Any) -> Any:
    if not isinstance(cell, dict) or set(cell) != {"type", "value"}:
        raise BackupError("invalid_cell")
    kind, value = cell["type"], cell["value"]
    try:
        if kind == "scalar" and (value is None or isinstance(value, (str, bool, int, float))):
            return value
        if kind == "bytes" and isinstance(value, str):
            return base64.b64decode(value, validate=True)
        if kind == "datetime" and isinstance(value, str):
            return datetime.fromisoformat(value)
        if kind == "date" and isinstance(value, str):
            return date.fromisoformat(value)
        if kind == "decimal" and isinstance(value, str):
            return Decimal(value)
        if kind == "uuid" and isinstance(value, str):
            return UUID(value)
        if kind == "json" and isinstance(value, (list, dict)):
            return value
        if kind == "json_text" and isinstance(value, str):
            # Decimal avoids rounding and Python's integer digit limit while validating.
            json.loads(value, parse_float=Decimal, parse_int=Decimal,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid_json_number")))
            return JsonText(value)
    except (ValueError, TypeError, ArithmeticError, RecursionError) as exc:
        raise BackupError("invalid_cell_value") from exc
    raise BackupError("invalid_cell_type")


def _line(record: dict[str, Any]) -> bytes:
    return (json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


@contextmanager
def _temporary_session(connection: Any, **settings: Any) -> Iterator[None]:
    """Return an idle pooled connection with its original session settings intact."""
    if connection.get_transaction_status() != extensions.TRANSACTION_STATUS_IDLE:
        raise BackupError("connection_not_idle")
    previous = {name: getattr(connection, name) for name in
                ("isolation_level", "readonly", "deferrable", "autocommit")}
    # None means the server default on these properties; set_session(None) would
    # instead leave our temporary setting in place.
    previous = {key: "DEFAULT" if value is None else value for key, value in previous.items()}
    try:
        connection.set_session(**settings)
        yield
    finally:
        try:
            connection.rollback()
            connection.set_session(**previous)
        except Exception:
            # Never put a connection with unknown transaction settings back in a pool.
            connection.close()
            raise


def _application_tables(cursor: Any) -> list[str]:
    cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
    tables = [str(row[0]) for row in cursor.fetchall() if str(row[0]).startswith("world_pulse_")]
    if any(not TABLE_NAME.fullmatch(name) for name in tables):
        raise BackupError("unsupported_schema")
    if not tables or "world_pulse_articles" not in tables or len(tables) > 64:
        raise BackupError("application_tables_unavailable")
    return tables


def _table_columns(cursor: Any, table: str) -> tuple[list[str], list[str]]:
    cursor.execute(
        "SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod) "
        "FROM pg_catalog.pg_attribute a WHERE a.attrelid = %s::regclass "
        "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum", (f"public.{table}",),
    )
    rows = cursor.fetchall()
    columns, types = [row[0] for row in rows], [row[1] for row in rows]
    if not columns or len(columns) > 256 or any(not COLUMN_NAME.fullmatch(name) for name in columns):
        raise BackupError("unsupported_schema")
    return columns, types


def _check_row_sizes(cursor: Any, table: str, columns: list[str], types: list[str]) -> None:
    """Reject a huge row on the server before transferring/encoding its image data."""
    sizes = []
    for column, kind in zip(columns, types):
        identifier = sql.Identifier(column)
        if kind == "bytea":
            expression = sql.SQL("((octet_length({})::bigint + 2) / 3) * 4").format(identifier)
        elif kind in JSON_TYPES:
            expression = sql.SQL("octet_length(to_json({}::text)::text)::bigint").format(identifier)
        else:
            expression = sql.SQL("octet_length(to_json({})::text)::bigint").format(identifier)
        sizes.append(sql.SQL("COALESCE({}, 4)").format(expression))
    cursor.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM public.{} WHERE ({}) + %s > %s LIMIT 1)").format(
        sql.Identifier(table), sql.SQL(" + ").join(sizes),
    ), (64 * len(columns) + 128, MAX_RECORD_BYTES))
    if cursor.fetchone()[0]:
        raise BackupError("backup_size_limit")


def export_snapshot(connection: Any, *, commit: str = "", max_bytes: int = MAX_UNCOMPRESSED_BYTES,
                    timeout_seconds: float = 65) -> tuple[BinaryIO, dict[str, Any]]:
    """Read a single repeatable-read snapshot, spooling to disk instead of RAM.

    Caller supplies an idle connection and must close/release it. Its original
    session settings are restored before return, including for a pooled connection.
    The returned file is positioned at zero and must be closed by its owner.
    row_security=off does not bypass RLS: PostgreSQL refuses the export if RLS
    would filter rows for the supplied role, preventing a silently incomplete copy.
    """
    output = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
    digest = hashlib.sha256()
    size = 0
    started = time.monotonic()
    counts: dict[str, int] = {}

    def write_record(stream: Any, record: dict[str, Any], *, covered: bool = True) -> None:
        nonlocal size
        data = _line(record)
        size += len(data)
        if size > max_bytes or len(data) > MAX_RECORD_BYTES:
            raise BackupError("backup_size_limit")
        if time.monotonic() - started > timeout_seconds:
            raise BackupError("backup_time_limit")
        if covered:
            digest.update(data)
        stream.write(data)

    try:
        with _temporary_session(connection, isolation_level="REPEATABLE READ", readonly=True, autocommit=False):
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '20000ms'")
                cursor.execute("SET LOCAL row_security = off")
                tables = _application_tables(cursor)
            with gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as stream:
                write_record(stream, {
                    "record": "header", "format": FORMAT, "version": VERSION,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "commit": str(commit)[:64], "scope": "public.world_pulse_*",
                })
                for index, table in enumerate(tables):
                    with connection.cursor() as cursor:
                        columns, types = _table_columns(cursor, table)
                        _check_row_sizes(cursor, table, columns, types)
                    write_record(stream, {"record": "table", "name": table, "columns": columns,
                                          "column_types": types})
                    counts[table] = 0
                    # Fetch one bounded row; cast JSON to text before psycopg2 can
                    # collapse JSON null into SQL NULL or round arbitrary numbers.
                    expressions = [sql.SQL("{}::text").format(sql.Identifier(column))
                                   if kind in JSON_TYPES else sql.Identifier(column)
                                   for column, kind in zip(columns, types)]
                    with connection.cursor(name=f"nabd_backup_{index}") as cursor:
                        cursor.itersize = 1
                        cursor.execute(sql.SQL("SELECT {} FROM public.{}").format(
                            sql.SQL(",").join(expressions), sql.Identifier(table),
                        ))
                        while True:
                            rows = cursor.fetchmany(1)
                            if not rows:
                                break
                            for row in rows:
                                cells = [encode_cell(JsonText(value) if kind in JSON_TYPES and value is not None else value)
                                         for value, kind in zip(row, types)]
                                write_record(stream, {"record": "row", "values": cells})
                                counts[table] += 1
                    write_record(stream, {"record": "table_end", "rows": counts[table]})
                checksum = digest.hexdigest()
                write_record(stream, {"record": "end", "tables": counts, "sha256": checksum}, covered=False)
        compressed_bytes = output.tell()
        output.seek(0)
        return output, {"tables": counts, "sha256": checksum, "compressed_bytes": compressed_bytes,
                        "uncompressed_bytes": size, "commit": str(commit)[:64]}
    except Exception:
        output.close()
        raise


def read_records(source: BinaryIO, *, max_bytes: int = MAX_UNCOMPRESSED_BYTES) -> Iterator[dict[str, Any]]:
    """Validate a complete bounded gzip/NDJSON stream, including its final digest."""
    source.seek(0)
    digest = hashlib.sha256()
    total = 0
    tables: dict[str, int] = {}
    current: str | None = None
    width = 0
    column_types: list[str] = []
    header_seen = False
    finished = False
    try:
        with gzip.GzipFile(fileobj=source, mode="rb") as stream:
            while True:
                line = stream.readline(MAX_RECORD_BYTES + 1)
                if not line:
                    break
                total += len(line)
                if total > max_bytes or len(line) > MAX_RECORD_BYTES:
                    raise BackupError("backup_size_limit")
                if finished or not line.endswith(b"\n"):
                    raise BackupError("trailing_or_incomplete_data")
                record = json.loads(line, parse_constant=lambda _: (_ for _ in ()).throw(BackupError("invalid_number")))
                if not isinstance(record, dict):
                    raise BackupError("invalid_record")
                kind = record.get("record")
                if not header_seen:
                    if kind != "header" or record.get("format") != FORMAT or record.get("version") != VERSION:
                        raise BackupError("unsupported_backup_format")
                    header_seen = True
                elif kind == "table":
                    name, columns = record.get("name"), record.get("columns")
                    column_types = record.get("column_types")
                    if current or not isinstance(name, str) or not TABLE_NAME.fullmatch(name) or name in tables or len(tables) >= 64:
                        raise BackupError("invalid_table")
                    if not isinstance(columns, list) or not columns or len(columns) > 256 or any(
                        not isinstance(c, str) or not COLUMN_NAME.fullmatch(c) for c in columns
                    ) or len(columns) != len(set(columns)):
                        raise BackupError("invalid_columns")
                    if not isinstance(column_types, list) or len(column_types) != len(columns) or any(
                        not isinstance(value, str) or not value or len(value) > 256 or "\x00" in value
                        for value in column_types
                    ):
                        raise BackupError("invalid_column_types")
                    current, width = name, len(columns)
                    tables[name] = 0
                elif kind == "row":
                    values = record.get("values")
                    if not current or not isinstance(values, list) or len(values) != width:
                        raise BackupError("invalid_row")
                    for value, column_type in zip(values, column_types):
                        decoded = decode_cell(value)
                        if column_type in JSON_TYPES:
                            if decoded is not None and not isinstance(decoded, JsonText):
                                raise BackupError("invalid_json_cell")
                        elif isinstance(decoded, JsonText):
                            raise BackupError("invalid_json_column_type")
                    tables[current] += 1
                elif kind == "table_end":
                    if not current or type(record.get("rows")) is not int or record.get("rows") != tables[current]:
                        raise BackupError("invalid_row_count")
                    current = None
                elif kind == "end":
                    if current or "world_pulse_articles" not in tables or record.get("tables") != tables:
                        raise BackupError("incomplete_backup")
                    if record.get("sha256") != digest.hexdigest():
                        raise BackupError("backup_checksum_mismatch")
                    finished = True
                else:
                    raise BackupError("invalid_record_order")
                if kind != "end":
                    digest.update(line)
                yield record
        if not finished:
            raise BackupError("incomplete_backup")
    except (OSError, EOFError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise BackupError("unreadable_backup") from exc


def inspect_snapshot(source: BinaryIO) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for record in read_records(source):
        if record["record"] == "header":
            result.update(record)
        elif record["record"] == "end":
            result.update({key: record[key] for key in ("tables", "sha256")})
    return result


def _freeze_snapshot(source: BinaryIO) -> BinaryIO:
    """Copy once to a private bounded file so validation and restore see identical bytes."""
    frozen = tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
    try:
        source.seek(0)
        size = 0
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_COMPRESSED_BYTES:
                raise BackupError("backup_size_limit")
            frozen.write(chunk)
        frozen.seek(0)
        return frozen
    except Exception:
        frozen.close()
        raise


def _restart_table_sequences(cursor: Any, table: str) -> None:
    """ALTER ... RESTART is transactional; setval would survive a later rollback."""
    cursor.execute(
        "SELECT a.attname, n.nspname, c.relname, s.seqstart, s.seqincrement, s.seqmin, s.seqmax "
        "FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = pg_get_serial_sequence(%s, a.attname)::regclass "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_sequence s ON s.seqrelid = c.oid "
        "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum",
        (f"public.{table}", f"public.{table}"),
    )
    for column, schema, sequence, start, increment, minimum, maximum in cursor.fetchall():
        cursor.execute(sql.SQL("SELECT MIN({}), MAX({}) FROM public.{}").format(
            sql.Identifier(column), sql.Identifier(column), sql.Identifier(table),
        ))
        low, high = cursor.fetchone()
        if high is None:
            next_value = start
        elif increment > 0:
            next_value = max(start, high + increment)
        else:
            next_value = min(start, low + increment)
        if not minimum <= next_value <= maximum:
            raise BackupError("destination_sequence_exhausted")
        cursor.execute(sql.SQL("ALTER SEQUENCE {}.{} RESTART WITH {}").format(
            sql.Identifier(schema), sql.Identifier(sequence), sql.Literal(next_value),
        ))


def _clear_transient_state(cursor: Any, tables: set[str]) -> dict[str, int]:
    cleared: dict[str, int] = {}
    for table in ("world_pulse_job_leases", "world_pulse_admin_login_limits"):
        if table in tables:
            cursor.execute(sql.SQL("DELETE FROM public.{}").format(sql.Identifier(table)))
            cleared[table] = cursor.rowcount
    if "world_pulse_operation_runs" in tables:
        cursor.execute(
            "UPDATE public.world_pulse_operation_runs SET status = 'interrupted', stage = 'interrupted', "
            "ended_at = COALESCE(ended_at, NOW()), updated_at = NOW(), "
            "reason = CASE WHEN COALESCE(reason, '') = '' THEN 'backup_restored' "
            "ELSE reason || '; backup_restored' END WHERE status = 'running'"
        )
        cleared["interrupted_runs"] = cursor.rowcount
    return cleared


def restore_empty_database(connection: Any, source: BinaryIO) -> dict[str, Any]:
    """Restore into an initialized, isolated, empty application database in one transaction.

    All public.world_pulse_* tables are locked and checked, including tables not
    present in the backup. Archive and audit rows survive; restored leases/login
    throttles are cleared and running jobs become interrupted. No SQL from a
    backup is executed, and caller-owned input is read once into a private copy.
    """
    with _freeze_snapshot(source) as frozen:
        manifest = inspect_snapshot(frozen)
        # READ COMMITTED sees commits made before each lock was acquired. A
        # repeatable snapshot created during enumeration could miss those rows.
        with _temporary_session(connection, isolation_level="READ COMMITTED", readonly=False, autocommit=False):
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '30000ms'")
                cursor.execute("SET LOCAL lock_timeout = '5000ms'")
                tables = _application_tables(cursor)
                if not set(manifest["tables"]).issubset(tables):
                    raise BackupError("destination_schema_mismatch")
                for table in tables:
                    cursor.execute(sql.SQL("LOCK TABLE public.{} IN ACCESS EXCLUSIVE MODE NOWAIT").format(sql.Identifier(table)))
                if _application_tables(cursor) != tables:
                    raise BackupError("destination_schema_changed")
                for table in tables:
                    cursor.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM public.{} LIMIT 1)").format(sql.Identifier(table)))
                    if cursor.fetchone()[0]:
                        raise BackupError("destination_not_empty")
                table = ""
                columns: list[str] = []
                replayed: dict[str, Any] = {}
                for record in read_records(frozen):
                    kind = record["record"]
                    if kind == "table":
                        table, columns = record["name"], record["columns"]
                        actual_columns, actual_types = _table_columns(cursor, table)
                        if actual_columns != columns or actual_types != record["column_types"]:
                            raise BackupError("destination_schema_mismatch")
                    elif kind == "row":
                        values = [decode_cell(cell) for cell in record["values"]]
                        values = [Json(v.text, dumps=lambda text: text) if isinstance(v, JsonText)
                                  else Json(v) if isinstance(v, (dict, list)) else str(v) if isinstance(v, UUID) else v
                                  for v in values]
                        cursor.execute(sql.SQL("INSERT INTO public.{} ({}) VALUES ({})").format(
                            sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, columns)),
                            sql.SQL(",").join(sql.Placeholder() for _ in columns),
                        ), values)
                    elif kind == "end":
                        replayed = record
                if any(replayed.get(key) != manifest[key] for key in ("tables", "sha256")):
                    raise BackupError("backup_changed_during_restore")
                cleanup = _clear_transient_state(cursor, set(manifest["tables"]))
                for table in manifest["tables"]:
                    _restart_table_sequences(cursor, table)
                restored_counts = dict(manifest["tables"])
                for table in ("world_pulse_job_leases", "world_pulse_admin_login_limits"):
                    if table in restored_counts:
                        restored_counts[table] -= cleanup.get(table, 0)
            connection.commit()
        return {**manifest, "restored_tables": restored_counts, "transient_cleanup": cleanup}


def register_admin_backup(app: Any, dependencies: dict[str, Any]) -> None:
    """Register a session/CSRF-protected download; never expose a public export."""
    import threading
    from flask import abort, render_template, request, send_file, session

    export_lock = threading.Lock()

    @app.route("/admin/backup", methods=["GET", "POST"])
    def admin_backup():
        guard = dependencies["_require_admin"]()
        if guard is not None:
            return guard
        error = ""
        status = 200
        if request.method == "POST":
            if not dependencies["_admin_csrf_valid"]():
                abort(400)
            if request.form.get("action") != "download_backup":
                abort(400)
            if not export_lock.acquire(blocking=False):
                error, status = "تجري عملية تصدير الآن. انتظر اكتمالها قبل إعادة المحاولة.", 409
            else:
                connection = None
                snapshot = None
                try:
                    if not dependencies["_ensure_schema"]():
                        raise BackupError("database_unavailable")
                    connection = dependencies["_connect_db"]()
                    if connection is None:
                        raise BackupError("database_unavailable")
                    commit = dependencies["os"].environ.get("RENDER_GIT_COMMIT", "")
                    snapshot, manifest = export_snapshot(connection, commit=commit)
                    dependencies["logger"].info(
                        "Admin application backup completed: tables=%s rows=%s bytes=%s",
                        len(manifest["tables"]), sum(manifest["tables"].values()), manifest["compressed_bytes"],
                    )
                    name = "nabd-news-backup-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + ".ndjson.gz"
                    response = send_file(snapshot, mimetype="application/gzip", as_attachment=True,
                                         download_name=name, max_age=0, conditional=False)
                    response.headers["Cache-Control"] = "private, no-store, max-age=0"
                    response.headers["X-Content-Type-Options"] = "nosniff"
                    response.call_on_close(snapshot.close)
                    snapshot = None  # response owns the open file now
                    return response
                except Exception as exc:
                    code = str(exc) if isinstance(exc, BackupError) else type(exc).__name__
                    dependencies["logger"].warning("Admin application backup failed: %s", code)
                    if code == "backup_size_limit":
                        error = "تجاوز الأرشيف حد حجم نسخة التطبيق. أنشئ نسخة PostgreSQL كاملة عبر مزود قاعدة البيانات أو من بيئة موثوقة."
                    elif code == "backup_time_limit":
                        error = "تجاوز تجهيز النسخة مهلة المتصفح. استخدم أداة النسخ الاحتياطي الموثقة على جهاز موثوق بمهلة أطول."
                    else:
                        error = "تعذر تجهيز نسخة كاملة. لم تُحذف الأخبار أو الصور. تحقق من اتصال قاعدة البيانات ثم أعد المحاولة."
                    status = 503
                finally:
                    if snapshot is not None:
                        snapshot.close()
                    if connection is not None:
                        dependencies["_release_db_connection"](connection)
                    export_lock.release()
        response = app.make_response((render_template("admin_backup.html", error=error,
            csrf_token=session.get("wp_admin_csrf", "")), status))
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        return response
