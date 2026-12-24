# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A background process the USER stopped is recorded but starts no follow-up turn.

Without this, pressing Stop immediately woke the agent to report the very process
the user had just ended - a new model call, possibly restarting the command. The
same must hold after a restart, when pending notices are rebuilt from the database.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from qai.chat.adapters.background_job_dispatcher import BackgroundJobDispatcher
from qai.chat.adapters.pending_state_rebuilder import PendingStateRebuilder
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.background_process.events import BackgroundProcessUpdated
from qai.platform.background_process.ports import Info, Time
from qai.platform.ids import UlidGenerator
from qai.platform.persistence import Database, migrate

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

CONV = "conv-1"
NOW = datetime(2026, 12, 9, tzinfo=UTC).isoformat()
MIGRATIONS = Path(__file__).resolve().parents[5] / "src/qai/platform/persistence/migrations_sql"


def _info(status: str, pid_id: str = "bgp_aaa") -> Info:
    return Info(
        id=pid_id, session_id=CONV, pid=123, command="python -m http.server", cwd="C:/w",
        description="server", ports=(), status=status, lifetime="session", ready=False,
        exit_code=1, signal=None, output="",
        time=Time(started=1, updated=2, ended=3), owner_agent_id="main",
    )


class _Coordinator:
    def __init__(self) -> None:
        self.notified: list[str] = []

    async def notify(
        self, *, tab_id: Any, conversation_id: Any, dedup_key: str, model_hint: Any
    ) -> None:
        self.notified.append(dedup_key)

    def register_pending_future(self, **kw: Any) -> None:
        return None


class _Conversations:
    async def get(self, cid: Any) -> Any:
        return type("C", (), {"messages": ()})()


class _Bus:
    async def publish(self, event: Any) -> None:
        return None


def _make() -> tuple[BackgroundJobDispatcher, _Coordinator, list[Any]]:
    coord = _Coordinator()
    writes: list[Any] = []

    class _D(BackgroundJobDispatcher):  # no __slots__: lets the test stub the two I/O seams
        async def _resolve_bgp_owner(self, session_id: str):  # type: ignore[override]
            return TabId.of("tab-1"), ConversationId(CONV)

        async def _submit_notice_write(self, *, conversation_id: Any, message: Any):  # type: ignore[override]
            writes.append(message)

            async def _ack() -> None:
                return None

            return _ack()

    d = _D(bus=_Bus(), conversations=_Conversations(), coordinator=coord, ids=UlidGenerator())  # type: ignore[arg-type]
    return d, coord, writes


async def _terminal(d: BackgroundJobDispatcher, info: Info) -> None:
    envelope = type("E", (), {"event": BackgroundProcessUpdated(info=info, scope="global")})()
    await d._on_bg_updated(envelope)


async def test_a_user_stop_is_recorded_but_wakes_nobody() -> None:
    d, coord, writes = _make()
    d.mark_user_stopped("bgp_aaa")

    await _terminal(d, _info("stopped"))

    assert coord.notified == []
    assert len(writes) == 1
    assert writes[0].meta["quiet"] is True


async def test_a_process_nobody_stopped_still_wakes_the_agent() -> None:
    d, coord, writes = _make()

    await _terminal(d, _info("stopped"))

    assert coord.notified == ["bgp:bgp_aaa:stopped"]
    assert "quiet" not in writes[0].meta


async def test_a_process_that_had_already_exited_is_still_reported() -> None:
    d, coord, _ = _make()
    d.mark_user_stopped("bgp_aaa")  # Stop pressed just after it ended by itself

    await _terminal(d, _info("exited"))

    assert coord.notified == ["bgp:bgp_aaa:exited"]


async def test_a_restart_does_not_replay_a_quiet_notice(tmp_path: Path) -> None:
    db = Database(path=tmp_path / "qai.db")
    await db.start()
    await migrate(db, migrations_dir=MIGRATIONS)
    rows = [
        ("assistant", None, "m-1"),
        ("system_notice", {"dedup_key": "bgp:quiet:stopped", "quiet": True}, None),
        ("system_notice", {"dedup_key": "bgp:loud:exited"}, None),
    ]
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

    class _Restored(_Coordinator):
        def snapshot(self, tab_id: Any) -> Any:
            return type("S", (), {"pending_keys": frozenset(self.notified)})

    class _Tabs:
        async def list_active(self) -> list[Any]:
            conv_id = ConversationId.of("c1")
            return [type("T", (), {"id": TabId.of("tab-1"), "conversation_id": conv_id})]

    coord = _Restored()
    try:
        rebuilder = PendingStateRebuilder(tab_store=_Tabs(), coordinator=coord, db=db)  # type: ignore[arg-type]
        await rebuilder.rebuild_from_db()
        assert coord.notified == ["bgp:loud:exited"]
    finally:
        await db.close()
