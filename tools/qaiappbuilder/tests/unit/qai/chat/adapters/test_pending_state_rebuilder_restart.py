# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Restart recovery must not summarise what the agent already has, nor run blind.

Field bug (every restart after a sub-agent conversation): the rebuilder replayed
EVERY notice above the last ``headless_followup`` message. A conversation whose
sub-agent results were folded in by the live turn (recorded in
``meta.integrated_notice_ids``) or collected with ``wait`` never had such a
message, so all its notices were replayed. The replay also carried no
``model_hint``, so the follow-up could only reach the offline default and wrote
``[no LLM endpoint configured]`` into the conversation.

Runs against a real migrated SQLite database so the SQL predicates are covered.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from qai.chat.adapters.pending_state_rebuilder import PendingStateRebuilder
from qai.platform.persistence import Database, migrate

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

NOW = datetime(2026, 12, 9, tzinfo=UTC).isoformat()
MIGRATIONS = Path(__file__).resolve().parents[5] / "src/qai/platform/persistence/migrations_sql"


class _Coordinator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self._pending: dict[str, set[str]] = {}

    def snapshot(self, tab_id: Any) -> Any:
        keys = self._pending.setdefault(str(tab_id), set())
        return type("S", (), {"pending_keys": frozenset(keys)})

    async def notify(self, *, tab_id: Any, conversation_id: Any, dedup_key: str, model_hint: Any = None) -> None:
        self.calls.append((conversation_id.value, dedup_key, model_hint))
        self._pending.setdefault(str(tab_id), set()).add(dedup_key)


class _Tabs:
    def __init__(self, conv_id: str) -> None:
        from qai.chat.domain.ids import ConversationId, TabId

        self._tab = type("T", (), {"id": TabId.of("tab-1"), "conversation_id": ConversationId.of(conv_id)})

    async def list_active(self) -> list[Any]:
        return [self._tab]


def _notice(key: str) -> str:
    return json.dumps({"dedup_key": key})


async def _build(tmp_path: Path, rows: list[tuple[str, dict[str, Any] | None, str | None]]):
    """``rows`` = (role, meta, model_id) in transcript order, conversation ``c1``."""
    db = Database(path=tmp_path / "qai.db")
    await db.start()
    await migrate(db, migrations_dir=MIGRATIONS)
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO chat_conversation (id, title, status, created_at, updated_at) "
            "VALUES ('c1', 't', 'active', ?, ?)",
            (NOW, NOW),
        )
        for pos, (role, meta, model) in enumerate(rows):
            await conn.execute(
                "INSERT INTO chat_message (id, conversation_id, role, content_text, created_at, "
                "position, model_id, meta_json) VALUES (?, 'c1', ?, 'x', ?, ?, ?, ?)",
                (f"m{pos}", role, NOW, pos, model, None if meta is None else json.dumps(meta)),
            )
        await conn.commit()
    coord = _Coordinator()
    return db, coord, PendingStateRebuilder(tab_store=_Tabs("c1"), coordinator=coord, db=db)  # type: ignore[arg-type]


async def test_a_notice_the_live_turn_already_folded_in_is_not_replayed(tmp_path: Path) -> None:
    db, coord, rb = await _build(tmp_path, [
        ("user", None, None),
        ("system_notice", {"dedup_key": "subagent:A:done"}, None),
        ("assistant", {"integrated_notice_ids": ["subagent:A:done"]}, "m-1"),
    ])
    try:
        assert await rb.rebuild_from_db() == 0
        assert coord.calls == []
    finally:
        await db.close()


async def test_a_notice_nobody_integrated_is_replayed_with_the_conversations_model(tmp_path: Path) -> None:
    db, coord, rb = await _build(tmp_path, [
        ("user", None, None),
        ("assistant", None, "azure::gpt-6-luna"),
        ("system_notice", {"dedup_key": "subagent:B:done"}, None),
    ])
    try:
        assert await rb.rebuild_from_db() == 1
        assert coord.calls == [("c1", "subagent:B:done", "azure::gpt-6-luna")]
    finally:
        await db.close()


async def test_only_the_integrated_ones_are_skipped(tmp_path: Path) -> None:
    db, coord, rb = await _build(tmp_path, [
        ("assistant", None, "m-1"),
        ("system_notice", {"dedup_key": "subagent:A:done"}, None),
        ("system_notice", {"dedup_key": "subagent:B:done"}, None),
        ("assistant", {"integrated_notice_ids": ["subagent:A:done"]}, "m-1"),
    ])
    try:
        await rb.rebuild_from_db()
        assert [c[1] for c in coord.calls] == ["subagent:B:done"]
    finally:
        await db.close()


async def test_with_no_model_to_answer_with_nothing_is_replayed(tmp_path: Path) -> None:
    db, coord, rb = await _build(tmp_path, [
        ("user", None, None),
        ("system_notice", {"dedup_key": "subagent:C:done"}, None),
    ])
    try:
        assert await rb.rebuild_from_db() == 0
        assert coord.calls == []  # would only have produced "[no LLM endpoint configured]"
    finally:
        await db.close()


async def test_the_watermark_rule_still_applies(tmp_path: Path) -> None:
    db, coord, rb = await _build(tmp_path, [
        ("assistant", None, "m-1"),
        ("system_notice", {"dedup_key": "subagent:D:done"}, None),
        ("assistant", {"headless_followup": True}, "m-1"),
    ])
    try:
        assert await rb.rebuild_from_db() == 0
        assert coord.calls == []
    finally:
        await db.close()


async def test_the_most_recent_model_wins(tmp_path: Path) -> None:
    db, coord, rb = await _build(tmp_path, [
        ("assistant", None, "old-model"),
        ("assistant", None, "new-model"),
        ("system_notice", {"dedup_key": "subagent:E:done"}, None),
    ])
    try:
        await rb.rebuild_from_db()
        assert coord.calls[0][2] == "new-model"
    finally:
        await db.close()
