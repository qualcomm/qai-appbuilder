# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A conversation save rewrites only the message rows that changed.

Every turn save hands the repository the whole aggregate. The upsert used
to rewrite every row (and fire the FTS update trigger for each), so a long
agent run rewrote the entire conversation every round. Now an existing row
is only rewritten when one of its columns differs.
"""

from __future__ import annotations

import dataclasses
import io
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from qai.chat.adapters import conversation_repository as mod
from qai.chat.adapters.conversation_repository import SqliteConversationRepository
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.conversation import Conversation
from qai.chat.domain.ids import ConversationId, MessageId
from qai.chat.domain.message import Message
from qai.platform.logging import configure_logging
from qai.platform.persistence import Database, migrate

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

MIGRATIONS = Path(__file__).resolve().parents[5] / "src/qai/platform/persistence/migrations_sql"
T0 = datetime(2026, 12, 5, tzinfo=UTC)
ROWS = 300


def _msg(i: int) -> Message:
    return Message(
        id=MessageId.of(f"m{i:04d}"),
        role=MessageRole.ASSISTANT if i % 2 else MessageRole.USER,
        content=MessageContent(text=f"message {i} about xlna"),
        created_at=T0 + timedelta(seconds=i),
        tool_calls=({"id": f"c{i}", "name": "grep", "args": {"p": i}},) if i % 2 else (),
        meta={"k": i} if i % 3 == 0 else None,
    )


@pytest.fixture
async def repo(tmp_path: Path):
    db = Database(path=tmp_path / "qai.db")
    await db.start()
    await migrate(db, migrations_dir=MIGRATIONS)
    yield SqliteConversationRepository(db=db), tmp_path / "qai.db"
    await db.close()


def _conversation() -> Conversation:
    conv = Conversation.create(conversation_id=ConversationId.of("conv-1"), title="t", now=T0)
    for i in range(ROWS):
        conv.append_message(_msg(i))
    return conv


def _add_write_counter(path: Path) -> None:
    """Count real row rewrites (and FTS re-indexes) with a side trigger."""
    c = sqlite3.connect(path)
    c.executescript(
        "CREATE TABLE _writes(n INTEGER);"
        "INSERT INTO _writes VALUES (0);"
        "CREATE TRIGGER _count_upd AFTER UPDATE ON chat_message "
        "BEGIN UPDATE _writes SET n = n + 1; END;"
    )
    c.commit()
    c.close()


def _writes(path: Path) -> int:
    c = sqlite3.connect(path)
    try:
        return int(c.execute("SELECT n FROM _writes").fetchone()[0])
    finally:
        c.close()


def _rows(path: Path) -> list[tuple]:
    c = sqlite3.connect(path)
    try:
        return c.execute("SELECT * FROM chat_message ORDER BY position").fetchall()
    finally:
        c.close()


@pytest.fixture
def log_stream():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="DEBUG")
    yield stream
    configure_logging(stream=io.StringIO())


def _save_events(stream: io.StringIO) -> list[dict]:
    out = []
    for line in stream.getvalue().splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if str(rec.get("event", "")).startswith("persistence.conversation_save"):
            out.append(rec)
    return out


async def test_resaving_an_unchanged_conversation_writes_no_rows(repo, log_stream) -> None:
    r, path = repo
    conv = _conversation()
    await r.save_messages(conv)
    before = _rows(path)
    _add_write_counter(path)

    reloaded = await r.get(conv.id)
    await r.save_messages(reloaded)

    assert _writes(path) == 0
    assert _rows(path) == before
    last = _save_events(log_stream)[-1]
    assert last["rows_total"] == ROWS and last["rows_written"] == 0 and last["rows_new"] == 0


async def test_only_the_changed_and_new_rows_are_written(repo, log_stream) -> None:
    r, path = repo
    conv = _conversation()
    await r.save_messages(conv)
    _add_write_counter(path)

    conv = await r.get(conv.id)
    edited = dataclasses.replace(
        conv.messages[10], content=MessageContent(text="edited body with zebra")
    )
    conv.messages[10] = edited
    conv.append_message(_msg(ROWS))
    await r.save_messages(conv)

    assert _writes(path) == 1  # only the edited row was rewritten
    last = _save_events(log_stream)[-1]
    assert last["rows_new"] == 1 and last["rows_written"] == 2
    rows = _rows(path)
    assert len(rows) == ROWS + 1
    assert rows[10][4] == "edited body with zebra"
    # The FTS index followed the edit.
    c = sqlite3.connect(path)
    try:
        hits = c.execute(
            "SELECT count(*) FROM chat_message_fts WHERE chat_message_fts MATCH 'zebra'"
        ).fetchone()[0]
    finally:
        c.close()
    assert hits == 1


async def test_a_null_to_value_change_is_written(repo) -> None:
    r, path = repo
    conv = _conversation()
    await r.save_messages(conv)
    _add_write_counter(path)

    conv = await r.get(conv.id)
    assert conv.messages[1].meta is None
    conv.messages[1] = dataclasses.replace(conv.messages[1], meta={"new": True})
    await r.save_messages(conv)

    assert _writes(path) == 1
    assert json.loads(_rows(path)[1][13]) == {"new": True}


async def test_a_slow_save_is_logged_at_info(repo, log_stream, monkeypatch) -> None:
    monkeypatch.setattr(mod, "_SLOW_SAVE_MS", 0.0)
    r, _ = repo
    await r.save_messages(_conversation())
    slow = "persistence.conversation_save_slow"
    (evt,) = [e for e in _save_events(log_stream) if e["event"] == slow]
    assert evt["level"] == "INFO" and evt["rows_written"] == ROWS
