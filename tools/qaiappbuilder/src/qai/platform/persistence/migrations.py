# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Schema migrations: sequential ``NNN_description.sql`` files.

We deliberately keep this hand-rolled and tiny (~150 lines) instead of
pulling in alembic for S1, because:
- The plan declares one merged ``qai.db`` with a small number of tables.
- Migrations need to run synchronously at lifespan startup.
- alembic adds a heavy dependency (sqlalchemy core + autogenerate) that
  most callers won't use during S2/S3.

Migration files live in a directory passed at runtime (typically
``src/qai/platform/persistence/migrations/sql/``) and are named
``NNN_short_name.sql`` where NNN is a zero-padded integer (e.g. 001).

Each migration is applied in its own transaction. The applied set is
tracked in a ``_qai_schema_migrations`` table created on first run.

Before an existing database is upgraded it is copied to
``<db dir>/backups/<name>-db<NNN>-app<version>-<YYYYMMDD-HHMMSS>.db``. All of
it describes the state to go back to: the schema version (number of the newest
applied migration), the application version that last started on it
(``unknown`` for versions that did not record it) and the time of the copy. The
version is kept as JSON in the ``kv_user_prefs`` table under
``system.upgrade_state``, so it needs no schema of its own. The
newest ``KEEP_BACKUPS`` are kept. Nothing is copied when there is nothing to
apply, or when the database is new.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qai.platform.errors import PersistenceError
from qai.platform.logging import get_logger

from .database import Database

_log = get_logger(__name__)

# Row of ``kv_user_prefs`` holding ``{"app_version": ..., "unfinished_backup": ...}``.
STATE_KEY = "system.upgrade_state"
_FILENAME_RE = re.compile(r"^(\d{3,})_([a-z][a-z0-9_]*)\.sql$")

KEEP_BACKUPS = 3


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str
    path: Path

    @property
    def id(self) -> str:
        return f"{self.version:03d}_{self.name}"


class MigrationRunner:
    """Applies pending migrations from a directory."""

    def __init__(
        self, *, db: Database, migrations_dir: Path, app_version: str | None = None
    ) -> None:
        if not isinstance(migrations_dir, Path):
            raise TypeError("migrations_dir must be a pathlib.Path")
        self._db = db
        self._dir = migrations_dir
        self._app_version = app_version

    async def run(self) -> list[str]:
        """Apply all pending migrations. Returns the list of newly applied ids."""
        await self._ensure_schema_table()
        applied = await self._fetch_applied()
        all_migrations = list(_discover(self._dir))
        _validate_no_gaps([m.version for m in all_migrations])

        pending = [m for m in all_migrations if m.id not in applied]
        new_ids: list[str] = []
        backup: Path | None = None
        started = time.monotonic()
        # ``applied`` empty = a new database: nothing worth copying yet.
        if pending and applied:
            current = max(int(i.split("_", 1)[0]) for i in applied)
            state = await self._read_state()
            old_app = state.get("app_version")
            _log.info(
                "persistence.database_upgrade_started",
                from_db=current,
                to_db=pending[-1].version,
                from_app=old_app or "unknown",
                to_app=self._app_version or "unknown",
                pending=[m.id for m in pending],
            )
            backup = await self._backup(current, state)
        for mig in pending:
            try:
                await self._apply_one(mig)
            except PersistenceError as exc:
                _log.error(
                    "persistence.database_upgrade_failed",
                    failed=mig.id,
                    error=str(exc.__cause__ or exc),
                    applied_before_failure=new_ids,
                    backup=str(backup) if backup else None,
                    exc_info=True,
                )
                raise
            new_ids.append(mig.id)
        if new_ids:
            _log.info(
                "persistence.migrations_applied",
                count=len(new_ids),
                ids=new_ids,
                seconds=round(time.monotonic() - started, 2),
            )
        # Only after everything succeeded: until then the database still
        # belongs to the version that wrote it.
        state = await self._read_state()
        done = {k: v for k, v in state.items() if k != "unfinished_backup"}
        if self._app_version:
            done["app_version"] = self._app_version
        if done != state:
            await self._write_state(done)
        return new_ids

    async def _backup(self, current: int, state: dict[str, Any]) -> Path:
        source = self._db.path
        folder = source.parent / "backups"
        old_app = state.get("app_version")
        earlier = state.get("unfinished_backup")
        try:
            copy, made = await asyncio.to_thread(
                _backup_database, source, folder, current, old_app, earlier
            )
        except (OSError, sqlite3.Error) as exc:
            message = (
                f"Could not back up {source} to {folder} before upgrading it: "
                f"{exc}. The database was not changed. Check the free disk space "
                "and the permissions of that folder, then start again."
            )
            _log.error("persistence.database_backup_failed", error=message)
            raise PersistenceError(
                "persistence.backup_failed", message, operation="migrate", cause=exc
            ) from exc
        _log.info(
            "persistence.database_backed_up" if made else "persistence.database_backup_kept",
            path=str(copy),
        )
        await self._write_state({**state, "unfinished_backup": copy.name})
        return copy

    async def _read_state(self) -> dict[str, Any]:
        """The record, or ``{}`` when there is none (or it cannot be read)."""
        try:
            async with self._db.connection() as conn:
                cur = await conn.execute(
                    "SELECT value_json FROM kv_user_prefs WHERE key = ?", (STATE_KEY,)
                )
                row = await cur.fetchone()
                await cur.close()
            value = json.loads(row[0]) if row else {}
        except (sqlite3.Error, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    async def _write_state(self, state: dict[str, Any]) -> None:
        """Store the record. A failure is logged and never stops the start-up."""
        try:
            async with self._db.connection() as conn:
                await conn.execute(
                    "INSERT OR REPLACE INTO kv_user_prefs (key, value_json, updated_at) "
                    "VALUES (?, ?, ?)",
                    (STATE_KEY, json.dumps(state), datetime.now(UTC).isoformat()),
                )
                await conn.commit()
        except sqlite3.Error:
            _log.warning("persistence.upgrade_state_not_written", exc_info=True)

    async def applied_ids(self) -> set[str]:
        await self._ensure_schema_table()
        return await self._fetch_applied()

    async def _ensure_schema_table(self) -> None:
        await self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS _qai_schema_migrations (
                id TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )

    async def _fetch_applied(self) -> set[str]:
        async with self._db.connection() as conn:
            cur = await conn.execute("SELECT id FROM _qai_schema_migrations")
            rows = await cur.fetchall()
            await cur.close()
        return {row[0] for row in rows}

    async def _apply_one(self, mig: Migration) -> None:
        _log.info("persistence.applying_migration", id=mig.id)
        async with self._db.connection() as conn:
            try:
                await conn.execute("BEGIN IMMEDIATE")
                # ``executescript`` runs all statements but commits at end;
                # we want to share a single explicit transaction so that on
                # failure the entire migration rolls back.
                await _execute_script(conn, mig.sql)
                await conn.execute(
                    "INSERT INTO _qai_schema_migrations (id, applied_at) VALUES (?, ?)",
                    (mig.id, datetime.now(UTC).isoformat()),
                )
                await conn.commit()
            except Exception as exc:  # noqa: BLE001
                await conn.rollback()
                raise PersistenceError(
                    "persistence.migration_failed",
                    f"Migration {mig.id} failed: {exc}",
                    operation="migrate",
                    cause=exc,
                ) from exc


async def migrate(
    db: Database, *, migrations_dir: Path, app_version: str | None = None
) -> list[str]:
    """Convenience function used by lifespan code."""
    runner = MigrationRunner(db=db, migrations_dir=migrations_dir, app_version=app_version)
    return await runner.run()


# ----------------------------------------------------------------------
# Internal helpers
# ----------------------------------------------------------------------


def _backups(folder: Path, stem: str) -> list[tuple[str, int, Path]]:
    """``(timestamp, schema version, path)`` of every backup, newest first."""
    name = re.compile(rf"^{re.escape(stem)}-db(\d+)-app.+-(\d{{8}}-\d{{6}})\.db$")
    found = [
        (m.group(2), int(m.group(1)), path)
        for path in folder.glob(f"{stem}-db*.db")
        if (m := name.match(path.name))
    ]
    return sorted(found, reverse=True)


def _backup_database(
    source: Path, folder: Path, current: int, old_app: str | None, earlier: str | None
) -> tuple[Path, bool]:
    """Copy ``source`` into ``folder`` with SQLite's online backup (WAL included).

    ``earlier`` is the copy taken by an upgrade that did not finish. Returns
    ``(backup, made)``; ``made`` is False when that copy is kept because some
    scripts were applied since, so it is the only pre-upgrade state. If none
    were, the new copy replaces it, so that repeated failed starts do not push
    older backups out.
    """
    existing = _backups(folder, source.stem)
    unfinished = next((e for e in existing if e[2].name == earlier), None)
    if unfinished and unfinished[1] < current:
        return unfinished[2], False
    folder.mkdir(parents=True, exist_ok=True)
    app = re.sub(r"[^0-9A-Za-z.+-]", "_", old_app or "unknown")
    stamp = datetime.now(UTC).astimezone().strftime("%Y%m%d-%H%M%S")
    copy = folder / f"{source.stem}-db{current:03d}-app{app}-{stamp}.db"
    partial = copy.with_name(copy.name + ".partial")
    partial.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(partial)) as dst:
            src.backup(dst)
        partial.replace(copy)
    finally:
        partial.unlink(missing_ok=True)
    replaced = [unfinished[2]] if unfinished else []
    others = [e[2] for e in existing if e[2] != copy and e[2] not in replaced]
    for old in replaced + others[KEEP_BACKUPS - 1 :]:
        if old == copy:
            continue
        try:
            old.unlink()
        except OSError:
            _log.warning("persistence.old_backup_not_removed", path=str(old))
    return copy, True


def _discover(directory: Path) -> Iterator[Migration]:
    if not directory.is_dir():
        # An empty migrations dir is valid (no schema yet).
        return iter(())
    files = sorted(directory.iterdir(), key=lambda p: p.name)
    return (mig for mig in (_parse(f) for f in files) if mig is not None)


def _parse(path: Path) -> Migration | None:
    if not path.is_file() or path.suffix != ".sql":
        return None
    m = _FILENAME_RE.match(path.name)
    if m is None:
        raise PersistenceError(
            "persistence.bad_migration_filename",
            f"Migration filename must match NNN_name.sql: {path.name!r}",
            operation="discover_migrations",
        )
    version = int(m.group(1))
    name = m.group(2)
    sql = path.read_text(encoding="utf-8")
    return Migration(version=version, name=name, sql=sql, path=path)


def _validate_no_gaps(versions: list[int]) -> None:
    if not versions:
        return
    if len(set(versions)) != len(versions):
        dupes = sorted({v for v in versions if versions.count(v) > 1})
        raise PersistenceError(
            "persistence.duplicate_migration_version",
            f"Duplicate migration versions: {dupes}",
            operation="discover_migrations",
        )
    sorted_versions = sorted(versions)
    if sorted_versions != list(range(sorted_versions[0], sorted_versions[0] + len(sorted_versions))):
        raise PersistenceError(
            "persistence.gapped_migration_versions",
            f"Migration versions must be contiguous; got {sorted_versions}",
            operation="discover_migrations",
        )


async def _execute_script(conn: Any, sql: str) -> None:
    """Execute a multi-statement SQL script through aiosqlite.

    aiosqlite's ``executescript`` issues an implicit COMMIT, which would
    break our explicit transaction; so we split on ``;`` ourselves.
    """
    statements = [s.strip() for s in _split_sql_statements(sql) if s.strip()]
    for stmt in statements:
        await conn.execute(stmt)


def _split_sql_statements(sql: str) -> list[str]:
    """Split a SQL script on top-level ``;`` boundaries.

    Respects single-line ``--`` comments, basic single/double quoted
    strings, multi-line ``/* */`` comments (stripped first), and SQL
    compound statement blocks delimited by ``BEGIN`` / ``END``. The
    BEGIN/END awareness is required for ``CREATE TRIGGER`` definitions
    whose body contains semicolon-terminated statements that must NOT
    be split off into separate top-level statements.
    """
    text = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    out: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    # Depth of nested BEGIN ... END blocks. While > 0 we ignore ``;``
    # for splitting purposes — they belong to the compound block body.
    begin_depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote and (i == 0 or text[i - 1] != "\\"):
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            # skip until newline (do not append the comment to buf)
            while i < n and text[i] != "\n":
                i += 1
            continue
        # Match BEGIN / END as whole words (case-insensitive). They
        # must be flanked by non-word characters or string boundaries
        # so we don't match identifiers like ``MYBEGIN`` or ``DEPENDED``.
        if ch in ("B", "b") and _word_boundary_match(text, i, "BEGIN"):
            begin_depth += 1
            buf.append(text[i:i + 5])
            i += 5
            continue
        if ch in ("E", "e") and _word_boundary_match(text, i, "END"):
            if begin_depth > 0:
                begin_depth -= 1
            buf.append(text[i:i + 3])
            i += 3
            continue
        if ch == ";" and begin_depth == 0:
            out.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        out.append("".join(buf))
    return out


def _word_boundary_match(text: str, pos: int, keyword: str) -> bool:
    """Return True iff ``keyword`` (case-insensitive) starts at ``pos``
    and is flanked by non-word characters (or string boundaries) so
    plain identifiers containing the keyword as a substring don't
    match.
    """
    n = len(text)
    klen = len(keyword)
    if pos + klen > n:
        return False
    if text[pos:pos + klen].upper() != keyword.upper():
        return False
    # Left boundary
    if pos > 0:
        left = text[pos - 1]
        if left.isalnum() or left == "_":
            return False
    # Right boundary
    if pos + klen < n:
        right = text[pos + klen]
        if right.isalnum() or right == "_":
            return False
    return True
