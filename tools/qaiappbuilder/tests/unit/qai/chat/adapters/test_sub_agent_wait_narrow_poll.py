# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""``wait`` / ``wait_any`` poll sub-agent status without loading transcripts.

The wait loops tick every 0.5 s. They used to load every sub-agent's full
row (transcript + round snapshots, decoded) on each tick just to read its
status. Now a poll reads the small columns only; the transcript is loaded
once, for the sub-agent whose result is delivered.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters import sub_agent_tool_handler as mod
from qai.chat.adapters.sub_agent_session_repository import (
    QueuedSubAgentSessionRepository,
    SqliteSubAgentSessionRepository,
)
from qai.chat.adapters.sub_agent_tool_handler import SubAgentToolHandler
from qai.chat.application.ports import SubAgentStatusRow
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import ConversationId, MessageId, SubAgentSessionId
from qai.chat.domain.message import Message
from qai.chat.domain.sub_agent_session import SubAgentSessionStatus
from qai.platform.persistence import Database, migrate

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

T0 = datetime(2026, 12, 5, tzinfo=UTC)
ROOT = ConversationId.of("conv-1")
RUNNING = SubAgentSessionStatus.RUNNING
DONE = SubAgentSessionStatus.DONE


def _session(sid: str, status: SubAgentSessionStatus, *, final: str, age: int = 0) -> Any:
    return SimpleNamespace(
        id=SubAgentSessionId.of(sid),
        status=status,
        rounds=3,
        updated_at=T0 + timedelta(seconds=age),
        messages=[
            Message(
                id=MessageId.of(f"{sid}-m"),
                role=MessageRole.ASSISTANT,
                content=MessageContent(text=final),
                created_at=T0,
            )
        ],
    )


class _Repo:
    """Records which reads the wait loops make."""

    def __init__(self, timeline: list[dict[str, Any]], *, narrow: bool = True) -> None:
        self._timeline = timeline  # one {sid: session} snapshot per poll
        self._tick = 0
        self.calls: list[str] = []
        if not narrow:
            self.find_status = None  # type: ignore[assignment]
            self.list_statuses_by_root_conversation = None  # type: ignore[assignment]

    def _now(self) -> dict[str, Any]:
        return self._timeline[min(self._tick, len(self._timeline) - 1)]

    def _row(self, s: Any) -> SubAgentStatusRow:
        return SubAgentStatusRow(id=s.id, status=s.status, rounds=s.rounds, updated_at=s.updated_at)

    async def find_status(self, sid: SubAgentSessionId) -> SubAgentStatusRow | None:
        self.calls.append("find_status")
        s = self._now().get(sid.value)
        self._tick += 1
        return None if s is None else self._row(s)

    async def list_statuses_by_root_conversation(self, root: Any) -> tuple[SubAgentStatusRow, ...]:
        self.calls.append("list_statuses")
        rows = tuple(self._row(s) for s in self._now().values())
        self._tick += 1
        return rows

    async def find(self, sid: SubAgentSessionId) -> Any:
        self.calls.append("find")
        s = self._now().get(sid.value)
        if self.find_status is None:
            self._tick += 1
        return s

    async def list_by_root_conversation(self, root: Any) -> tuple[Any, ...]:
        self.calls.append("list")
        rows = tuple(self._now().values())
        self._tick += 1
        return rows


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch) -> None:
    monkeypatch.setattr(mod, "_WAIT_POLL_S", 0.001)


async def _wait(repo: _Repo, sid: str = "sa-1") -> str:
    return await SubAgentToolHandler()._wait_loop(
        repo=repo, sa_id=sid, job_id=None, timeout_s=5.0, settled=None,
    )


async def _wait_any(repo: _Repo, timeout_s: float = 5.0) -> str:
    return await SubAgentToolHandler()._wait_any_loop(
        repo=repo, conversation_id=ROOT, timeout_s=timeout_s, first=None,
    )


async def test_wait_polls_status_and_loads_the_transcript_once() -> None:
    running = {"sa-1": _session("sa-1", RUNNING, final="working")}
    done = {"sa-1": _session("sa-1", DONE, final="the answer")}
    repo = _Repo([running, running, running, done])
    out = await _wait(repo)
    assert out.startswith("settled=true | status=done | rounds=3")
    assert "the answer" in out
    assert repo.calls == ["find_status"] * 4 + ["find"]


async def test_wait_any_polls_statuses_and_loads_only_the_pick() -> None:
    first = {
        "sa-1": _session("sa-1", RUNNING, final="working"),
        "sa-2": _session("sa-2", RUNNING, final="working"),
    }
    later = {
        "sa-1": _session("sa-1", DONE, final="older", age=1),
        "sa-2": _session("sa-2", DONE, final="newest", age=2),
    }
    repo = _Repo([first, first, later])
    out = await _wait_any(repo)
    assert out.startswith("settled=true | id=sa-2 | status=done")
    assert "newest" in out
    assert repo.calls == ["list_statuses"] * 3 + ["find"]


async def test_wait_any_timeout_summary_uses_the_narrow_rows() -> None:
    running = {"sa-1": _session("sa-1", RUNNING, final="working")}
    repo = _Repo([running])
    out = await _wait_any(repo, timeout_s=0.01)
    assert out.startswith("settled=false")
    assert "sa-1: status=running rounds=3" in out
    assert "find" not in repo.calls and "list" not in repo.calls


async def test_a_repository_without_narrow_reads_still_works() -> None:
    running = {"sa-1": _session("sa-1", RUNNING, final="working")}
    done = {"sa-1": _session("sa-1", DONE, final="the answer")}
    repo = _Repo([running, done], narrow=False)
    out = await _wait(repo)
    assert "the answer" in out
    assert "find_status" not in repo.calls


async def test_sqlite_status_reads_skip_the_transcript(tmp_path: Path) -> None:
    migrations = Path(__file__).resolve().parents[5] / "src/qai/platform/persistence/migrations_sql"
    db = Database(path=tmp_path / "qai.db")
    await db.start()
    await migrate(db, migrations_dir=migrations)
    try:
        async with db.connection() as conn:
            await conn.execute(
                "INSERT INTO chat_conversation (id, title, status, created_at, updated_at) "
                "VALUES ('conv-1', 't', 'active', ?, ?)",
                (T0.isoformat(), T0.isoformat()),
            )
            for i, status in enumerate(("running", "done")):
                await conn.execute(
                    "INSERT INTO chat_subagent_session (id, root_conversation_id, subagent_type, "
                    "status, owner, rounds, created_at, updated_at, messages_json) "
                    "VALUES (?, 'conv-1', 'general', ?, 'main_agent', ?, ?, ?, 'not json at all')",
                    (f"sa-{i}", status, i + 1, (T0 + timedelta(seconds=i)).isoformat(),
                     (T0 + timedelta(seconds=10 + i)).isoformat()),
                )
            await conn.commit()
        repo = SqliteSubAgentSessionRepository(db=db)
        # A transcript the full read could not even decode is never touched.
        rows = await repo.list_statuses_by_root_conversation(ROOT)
        assert [(r.id.value, r.status, r.rounds) for r in rows] == [
            ("sa-0", RUNNING, 1), ("sa-1", DONE, 2),
        ]
        one = await repo.find_status(SubAgentSessionId.of("sa-1"))
        assert one is not None and one.updated_at == T0 + timedelta(seconds=11)
        assert await repo.find_status(SubAgentSessionId.of("missing")) is None
        queued = QueuedSubAgentSessionRepository(inner=repo, queue=None)  # type: ignore[arg-type]
        assert (await queued.find_status(SubAgentSessionId.of("sa-0"))).status is RUNNING  # type: ignore[union-attr]
    finally:
        await db.close()
