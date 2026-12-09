# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""``wait_any`` must not hand back a result the caller already received.

A finished sub-agent whose notice was folded into a request (round-open) used
to stay the "most recent terminal" forever, so ``wait_any`` returned it again
and again while the sub-agents still running were never waited for.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters import sub_agent_tool_handler as mod
from qai.chat.adapters.async_job_manager import AsyncJobKind, AsyncJobManager
from qai.chat.adapters.sub_agent_tool_handler import SubAgentToolHandler
from qai.chat.adapters.subagent_job_ledger import SubAgentJobLedger
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import ConversationId, MessageId, SubAgentSessionId
from qai.chat.domain.message import Message
from qai.chat.domain.sub_agent_session import SubAgentSessionStatus

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

T0 = datetime(2026, 12, 9, tzinfo=UTC)
CONV = "conv-1"
RUNNING = SubAgentSessionStatus.RUNNING
DONE = SubAgentSessionStatus.DONE


def _session(sid: str, status: SubAgentSessionStatus, *, age: int = 0) -> Any:
    return SimpleNamespace(
        id=SubAgentSessionId.of(sid),
        status=status,
        rounds=2,
        updated_at=T0 + timedelta(seconds=age),
        messages=[
            Message(
                id=MessageId.of(f"{sid}-m"),
                role=MessageRole.ASSISTANT,
                content=MessageContent(text=f"result of {sid}"),
                created_at=T0,
            )
        ],
    )


class _Repo:
    def __init__(self, sessions: list[Any]) -> None:
        self.sessions = {s.id.value: s for s in sessions}

    async def list_statuses_by_root_conversation(self, root: Any) -> tuple[Any, ...]:
        return tuple(self.sessions.values())

    async def find(self, sid: SubAgentSessionId) -> Any:
        return self.sessions.get(sid.value)


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch) -> None:
    monkeypatch.setattr(mod, "_WAIT_POLL_S", 0.001)


async def _setup(*, delivered: bool):
    ajm = AsyncJobManager(max_running=5)
    ledger = SubAgentJobLedger(ajm)
    for sid in ("sa-done", "sa-run"):
        await ledger.register(conv_id=CONV, subagent_id=sid)
    await ledger.complete(ledger.job_of("sa-done").id, "result of sa-done")
    if delivered:
        ledger.mark_delivered("sa-done")
    repo = _Repo([
        _session("sa-done", DONE, age=5),
        _session("sa-run", RUNNING),
    ])
    handler = SubAgentToolHandler(sub_agent_sessions=repo, async_job_manager=ajm)
    return handler, ledger


async def _wait_any(handler: SubAgentToolHandler, timeout_s: float = 0.05) -> str:
    return await handler._wait_any_loop(
        repo=handler._sub_agent_sessions,
        conversation_id=ConversationId.of(CONV),
        timeout_s=timeout_s,
        first=None,
    )


async def test_an_undelivered_finished_sub_agent_is_still_returned() -> None:
    handler, _ = await _setup(delivered=False)
    out = await _wait_any(handler)
    assert out.startswith("settled=true | id=sa-done")


async def test_a_delivered_one_is_skipped_and_the_running_one_is_awaited() -> None:
    handler, _ = await _setup(delivered=True)
    out = await _wait_any(handler)
    assert out.startswith("settled=false")
    assert "sa-run" in out
    assert "sa-done" not in out


async def test_when_everything_was_delivered_nothing_is_left_to_wait_for() -> None:
    handler, ledger = await _setup(delivered=True)
    handler._sub_agent_sessions.sessions["sa-run"] = _session("sa-run", DONE, age=9)
    await ledger.complete(ledger.job_of("sa-run").id, "x")
    ledger.mark_delivered("sa-run")
    out = await _wait_any(handler)
    assert out.startswith("settled=false")
    assert "nothing is left to wait for" in out


async def test_the_delivered_one_does_not_starve_a_later_finisher() -> None:
    handler, ledger = await _setup(delivered=True)
    handler._sub_agent_sessions.sessions["sa-run"] = _session("sa-run", DONE, age=1)
    await ledger.complete(ledger.job_of("sa-run").id, "result of sa-run")
    out = await _wait_any(handler)
    # sa-done is newer but already delivered: the undelivered one wins.
    assert out.startswith("settled=true | id=sa-run")


async def test_marking_an_unknown_sub_agent_is_a_noop() -> None:
    ledger = SubAgentJobLedger(AsyncJobManager(max_running=1))
    ledger.mark_delivered("never-registered")
    assert AsyncJobKind.SUBAGENT is not None
