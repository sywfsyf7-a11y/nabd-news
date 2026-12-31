#!/usr/bin/env python3
"""Export/inspect or restore Nabd application tables without exposing a DSN."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import psycopg2
from newsroom_backup import BackupError, export_snapshot, inspect_snapshot, restore_empty_database


def database_url(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise BackupError("missing_database_environment_variable")
    parts = urlsplit(value)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() != "pgbouncer"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    export = sub.add_parser("export", help="Read application tables into a new private gzip file")
    export.add_argument("--output", required=True)
    export.add_argument("--database-env", default="SUPABASE_POOLER_URL")
    inspect = sub.add_parser("inspect", help="Check completeness/checksum without a database")
    inspect.add_argument("file")
    restore = sub.add_parser("restore-empty", help="Restore only into an empty, initialized isolated database")
    restore.add_argument("file")
    restore.add_argument("--database-env", default="NABD_RESTORE_DATABASE_URL")
    restore.add_argument("--confirm-isolated-destination", action="store_true", required=True)
    args = parser.parse_args()
    connection = None
    try:
        if args.action == "inspect":
            with open(args.file, "rb") as source:
                result = inspect_snapshot(source)
        else:
            connection = psycopg2.connect(database_url(args.database_env), connect_timeout=8,
                                          application_name="nabd-backup", sslmode=os.getenv("PGSSLMODE", "require"))
            if args.action == "export":
                target = Path(args.output)
                # O_EXCL prevents silently overwriting an existing recovery point.
                file, result = export_snapshot(connection, commit=os.getenv("RENDER_GIT_COMMIT", ""), timeout_seconds=600)
                try:
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    try:
                        with os.fdopen(fd, "wb") as destination:
                            while chunk := file.read(1024 * 1024):
                                destination.write(chunk)
                            destination.flush()
                            os.fsync(destination.fileno())
                    except Exception:
                        target.unlink(missing_ok=True)
                        raise
                finally:
                    file.close()
            else:
                with open(args.file, "rb") as source:
                    result = restore_empty_database(connection, source)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except BackupError as exc:
        print("Backup operation refused: " + str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        # Exception messages from PostgreSQL may include hosts/usernames/DSNs.
        print("Backup operation failed: " + type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
