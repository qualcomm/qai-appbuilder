# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""FileGuard ships OFF for new installs, ON-preserved for existing installs.

``pin_legacy_file_guard_defaults`` runs once per data dir, before the persisted
overrides are loaded, so an install that predates the default flip keeps the
effective value (ON) it was running with.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from apps.api._runtime_config_store import (
    FILE_GUARD_DEFAULT_MARKER_KEY,
    RUNTIME_CONFIG_KEY,
    ForgeRuntimeStatePersistence,
    forge_config_path,
    load_runtime_config_overrides,
    pin_legacy_file_guard_defaults,
    write_runtime_config,
)
from qai.platform.config.settings import Settings, load_settings
from qai.security.application.security_runtime_state import SecurityRuntimeStateService


def _doc(root: Path) -> dict:
    return json.loads(forge_config_path(root).read_text(encoding="utf-8"))


def _effective(root: Path) -> tuple[bool, bool]:
    s = load_settings(overrides=load_runtime_config_overrides(root))
    return s.security.file_guard_enabled, s.security.native_file_guard_enabled


def test_settings_default_is_off() -> None:
    s = Settings()
    assert s.security.file_guard_enabled is False
    assert s.security.native_file_guard_enabled is False


def test_fresh_install_gets_marker_but_no_pin(tmp_path: Path) -> None:
    pin_legacy_file_guard_defaults(tmp_path)
    doc = _doc(tmp_path)
    assert doc[FILE_GUARD_DEFAULT_MARKER_KEY]["existing_install"] is False
    assert RUNTIME_CONFIG_KEY not in doc
    assert _effective(tmp_path) == (False, False)


def test_existing_forge_config_without_switches_is_pinned_on(tmp_path: Path) -> None:
    forge_config_path(tmp_path).parent.mkdir(parents=True)
    cfg = forge_config_path(tmp_path)
    cfg.write_text(json.dumps({"proxy": {"x": 1}}), encoding="utf-8")
    pin_legacy_file_guard_defaults(tmp_path)
    doc = _doc(tmp_path)
    assert doc["proxy"] == {"x": 1}  # untouched
    assert doc[RUNTIME_CONFIG_KEY] == {
        "file_guard_enabled": True,
        "native_file_guard_enabled": True,
    }
    assert _effective(tmp_path) == (True, True)


def _make_db(root: Path, *, chats: int = 0, sessions: int = 0) -> None:
    """A database shaped like Setup's output: schema + seeds, optionally some usage."""
    (root / "db").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "db" / "qai.db")
    conn.execute("CREATE TABLE kv_user_prefs (k TEXT, v TEXT)")
    conn.execute("CREATE TABLE chat_conversation (id TEXT)")
    conn.execute("CREATE TABLE ai_coding_session (id TEXT)")
    conn.execute("CREATE TABLE app_builder_run (id TEXT)")
    seeds = [(f"k{i}", "v") for i in range(54)]
    conn.executemany("INSERT INTO kv_user_prefs VALUES (?, ?)", seeds)
    conn.executemany("INSERT INTO chat_conversation VALUES (?)", [(f"c{i}",) for i in range(chats)])
    rows = [(f"s{i}",) for i in range(sessions)]
    conn.executemany("INSERT INTO ai_coding_session VALUES (?)", rows)
    conn.commit()
    conn.close()


def test_setup_seeded_database_is_a_fresh_install_not_an_old_one(tmp_path: Path) -> None:
    """Regression: Setup creates + seeds qai.db BEFORE the first boot, so the mere
    existence of the database must not be taken as 'existing install'."""
    _make_db(tmp_path)
    pin_legacy_file_guard_defaults(tmp_path)
    assert _doc(tmp_path)[FILE_GUARD_DEFAULT_MARKER_KEY]["existing_install"] is False
    assert _effective(tmp_path) == (False, False)


def test_empty_database_file_is_not_usage(tmp_path: Path) -> None:
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "qai.db").write_bytes(b"")
    pin_legacy_file_guard_defaults(tmp_path)
    assert _effective(tmp_path) == (False, False)


def test_database_with_conversations_is_pinned_on(tmp_path: Path) -> None:
    _make_db(tmp_path, chats=1)
    pin_legacy_file_guard_defaults(tmp_path)
    assert _effective(tmp_path) == (True, True)


def test_database_with_ai_coding_sessions_is_pinned_on(tmp_path: Path) -> None:
    _make_db(tmp_path, sessions=1)
    pin_legacy_file_guard_defaults(tmp_path)
    assert _effective(tmp_path) == (True, True)


def test_unreadable_database_keeps_protection(tmp_path: Path) -> None:
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "qai.db").write_bytes(b"this is not a sqlite database" * 100)
    pin_legacy_file_guard_defaults(tmp_path)
    assert _effective(tmp_path) == (True, True)


def test_empty_forge_config_is_not_evidence(tmp_path: Path) -> None:
    cfg = forge_config_path(tmp_path)
    cfg.parent.mkdir(parents=True)
    cfg.write_text("{}", encoding="utf-8")
    pin_legacy_file_guard_defaults(tmp_path)
    assert _effective(tmp_path) == (False, False)


def test_explicit_operator_choice_is_never_overwritten(tmp_path: Path) -> None:
    write_runtime_config(tmp_path, {"file_guard_enabled": False})
    pin_legacy_file_guard_defaults(tmp_path)
    region = _doc(tmp_path)[RUNTIME_CONFIG_KEY]
    assert region["file_guard_enabled"] is False  # kept
    assert region["native_file_guard_enabled"] is True  # only the unsaved one is pinned


def test_decision_is_made_only_once(tmp_path: Path) -> None:
    pin_legacy_file_guard_defaults(tmp_path)  # fresh install, first boot
    (tmp_path / "db").mkdir()
    (tmp_path / "db" / "qai.db").write_bytes(b"")  # database now exists
    pin_legacy_file_guard_defaults(tmp_path)  # second boot
    assert _effective(tmp_path) == (False, False)
    assert RUNTIME_CONFIG_KEY not in _doc(tmp_path)


def test_unparseable_forge_config_is_left_alone(tmp_path: Path) -> None:
    path = forge_config_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    pin_legacy_file_guard_defaults(tmp_path)  # must not raise
    assert path.read_text(encoding="utf-8") == "{not json"


def test_write_failure_does_not_raise(tmp_path: Path) -> None:
    blocker = tmp_path / "config"
    blocker.write_text("i am a file, not a directory", encoding="utf-8")
    pin_legacy_file_guard_defaults(tmp_path)  # must not raise


def test_security_page_mode_follows_the_fileguard_default(tmp_path: Path) -> None:
    """The Security page reads its mode from the runtime-state service; seeded
    from FileGuard-OFF it must say 'disabled', never 'enforcing'."""
    persistence = ForgeRuntimeStatePersistence(data_root=tmp_path)
    off = SecurityRuntimeStateService(enabled=False, persistence=persistence)
    assert off.snapshot().mode == "disabled"
    assert off.snapshot().enabled is False

    on = SecurityRuntimeStateService(enabled=True, persistence=persistence)
    assert on.snapshot().mode == "enforcing"

    # an operator's persisted choice still wins over the seed
    on.set_mode("permissive")
    again = SecurityRuntimeStateService(enabled=False, persistence=persistence)
    assert again.snapshot().mode == "permissive"
