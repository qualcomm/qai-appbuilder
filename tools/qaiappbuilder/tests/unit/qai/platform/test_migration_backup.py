# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The database is copied before an upgrade, and only then."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from qai.platform.errors import PersistenceError
from qai.platform.persistence.database import Database
from qai.platform.persistence.migrations import KEEP_BACKUPS, migrate


def _script(directory: Path, number: int, sql: str) -> None:
    directory.mkdir(exist_ok=True)
    (directory / f"{number:03d}_step.sql").write_text(sql, encoding="utf-8")


async def _upgrade(tmp_path: Path, app: str = "3.2.1") -> list[str]:
    db = Database(path=tmp_path / "qai.db")
    await db.start()
    try:
        return await migrate(db, migrations_dir=tmp_path / "sql", app_version=app)
    finally:
        await db.close()


def _backups(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "backups").glob("*.db"))


def _only(tmp_path: Path, state: str) -> Path:
    """The single backup, whose name is ``qai-<state>-<timestamp>.db``."""
    (name,) = _backups(tmp_path)
    assert re.fullmatch(rf"qai-{re.escape(state)}-\d{{8}}-\d{{6}}\.db", name), name
    return tmp_path / "backups" / name


def _query(path: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(sql).fetchall()
        conn.commit()
    return rows


async def _installed(tmp_path: Path) -> None:
    _script(
        tmp_path / "sql",
        1,
        "CREATE TABLE t (v TEXT);"
        "CREATE TABLE kv_user_prefs (key TEXT PRIMARY KEY, value_json TEXT NOT NULL,"
        " updated_at TEXT NOT NULL);",
    )
    await _upgrade(tmp_path)
    _query(tmp_path / "qai.db", "INSERT INTO t VALUES ('old')")


async def test_new_database_and_plain_restart_make_no_backup(tmp_path: Path) -> None:
    await _installed(tmp_path)
    assert await _upgrade(tmp_path) == []
    assert not (tmp_path / "backups").exists()


async def test_backup_is_named_after_the_state_before_the_upgrade(tmp_path: Path) -> None:
    await _installed(tmp_path)
    _script(tmp_path / "sql", 2, "DELETE FROM t;")
    await _upgrade(tmp_path, app="3.4.0-beta.1")
    copy = _only(tmp_path, "db001-app3.2.1")
    assert _query(copy, "SELECT v FROM t") == [("old",)]
    assert _query(copy, "SELECT id FROM _qai_schema_migrations") == [("001_step",)]


async def test_app_version_follows_starts_without_a_schema_change(tmp_path: Path) -> None:
    await _installed(tmp_path)
    await _upgrade(tmp_path, app="3.3.0")
    _script(tmp_path / "sql", 2, "DELETE FROM t;")
    await _upgrade(tmp_path, app="3.4.0")
    _only(tmp_path, "db001-app3.3.0")


async def test_database_from_before_the_record_is_app_unknown(tmp_path: Path) -> None:
    await _installed(tmp_path)
    _query(tmp_path / "qai.db", "DELETE FROM kv_user_prefs")
    _script(tmp_path / "sql", 2, "DELETE FROM t;")
    await _upgrade(tmp_path)
    _only(tmp_path, "db001-appunknown")


def _state(tmp_path: Path) -> dict:
    ((value,),) = _query(
        tmp_path / "qai.db",
        "SELECT value_json FROM kv_user_prefs WHERE key = 'system.upgrade_state'",
    )
    return json.loads(value)


async def test_record_is_one_json_row_and_no_table_is_added(tmp_path: Path) -> None:
    await _installed(tmp_path)
    _script(tmp_path / "sql", 2, "DELETE FROM t;")
    await _upgrade(tmp_path, app="3.4.0")
    assert _state(tmp_path) == {"app_version": "3.4.0"}
    tables = _query(tmp_path / "qai.db", "SELECT name FROM sqlite_master WHERE type='table'")
    assert sorted(tables) == [("_qai_schema_migrations",), ("kv_user_prefs",), ("t",)]


async def test_unreadable_record_does_not_stop_the_upgrade(tmp_path: Path) -> None:
    await _installed(tmp_path)
    _query(tmp_path / "qai.db", "UPDATE kv_user_prefs SET value_json = 'not json'")
    _script(tmp_path / "sql", 2, "DELETE FROM t;")
    await _upgrade(tmp_path)
    _only(tmp_path, "db001-appunknown")


async def test_retry_after_half_an_upgrade_keeps_the_first_copy(tmp_path: Path) -> None:
    await _installed(tmp_path)
    _script(tmp_path / "sql", 2, "DELETE FROM t;")
    _script(tmp_path / "sql", 3, "THIS IS NOT SQL;")
    for _ in range(3):
        with pytest.raises(PersistenceError):
            await _upgrade(tmp_path, app="3.4.0")
    copy = _only(tmp_path, "db001-app3.2.1")
    assert _query(copy, "SELECT v FROM t") == [("old",)]


async def test_retry_with_nothing_applied_replaces_the_copy(tmp_path: Path) -> None:
    await _installed(tmp_path)
    _script(tmp_path / "sql", 2, "THIS IS NOT SQL;")
    with pytest.raises(PersistenceError):
        await _upgrade(tmp_path, app="3.4.0")
    _query(tmp_path / "qai.db", "INSERT INTO t VALUES ('newer')")
    with pytest.raises(PersistenceError):
        await _upgrade(tmp_path, app="3.4.0")
    copy = _only(tmp_path, "db001-app3.2.1")
    assert _query(copy, "SELECT v FROM t") == [("old",), ("newer",)]


async def test_only_the_newest_backups_are_kept(tmp_path: Path) -> None:
    await _installed(tmp_path)
    for number in range(2, 7):
        _script(tmp_path / "sql", number, "SELECT 1;")
        await _upgrade(tmp_path)
        (made,) = (tmp_path / "backups").glob(f"*-db{number - 1:03d}-*.db")
        stamped = f"qai-db{number - 1:03d}-app3.2.1-202001{number:02d}-000000.db"
        made.rename(made.with_name(stamped))
    kept = [name.split("-")[1] for name in _backups(tmp_path)]
    assert kept == [f"db{n - 1:03d}" for n in range(7 - KEEP_BACKUPS, 7)]


async def test_no_upgrade_when_the_backup_cannot_be_written(tmp_path: Path) -> None:
    await _installed(tmp_path)
    (tmp_path / "backups").write_text("a file where the folder should be", encoding="utf-8")
    _script(tmp_path / "sql", 2, "DELETE FROM t;")
    with pytest.raises(PersistenceError, match="back up"):
        await _upgrade(tmp_path)
    assert _query(tmp_path / "qai.db", "SELECT v FROM t") == [("old",)]
