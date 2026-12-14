# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
""""Already delivered" must outlive the job manager's dead-letter eviction.

Field bug (found by running the real flow twice, not by the unit tests): the main
agent collected a sub-agent with ``wait`` and, ~40 s later, called ``wait_any``
for the others. ``wait_any`` answered with the FIRST sub-agent again - twice.

The "delivered" flag lived on the sub-agent's job, and the job manager drops a
finished job 30 s after it completes (``ajm.dead_letter_evicted``). With the job
gone, ``wait_any`` could not tell the sub-agent had been delivered and took its
still-``done`` session row for a fresh result. The unit tests that first covered
this called ``wait_any`` immediately, while the job still existed.

The ledger now remembers delivery per run, and it is keyed by run so a resume (a
new run of the same id) is not mistaken for the one already handed over.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters import sub_agent_tool_handler as mod
from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.sub_agent_tool_handler import SubAgentToolHandler
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import ConversationId, MessageId, SubAgentSessionId
from qai.chat.domain.message import Message
from qai.chat.domain.sub_agent_session import SubAgentSessionStatus as S
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

T0 = datetime(2026, 12, 9, tzinfo=UTC)
CONV = "conv-1"


def _session(sid: str, status: S, age: int, text: str) -> Any:
    return SimpleNamespace(
        id=SubAgentSessionId.of(sid), status=status, rounds=3, updated_at=T0 + timedelta(seconds=age),
        messages=[Message(id=MessageId.of(f"{sid}-m"), role=MessageRole.ASSISTANT,
                          content=MessageContent(text=text), created_at=T0)],
    )


class _Repo:
    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}

    async def list_statuses_by_root_conversation(self, root: Any) -> tuple[Any, ...]:
        return tuple(self.rows.values())

    async def find_status(self, sid: Any) -> Any:
        return self.rows.get(sid.value)

    async def find(self, sid: Any) -> Any:
        return self.rows.get(sid.value)


class _Handler:
    def __init__(self) -> None:
        self.gates: dict[str, asyncio.Event] = {}

    async def iter_events(self, request: Any, **kw: Any):
        kw["on_running_persisted"]()
        await self.gates.setdefault(request.arguments["description"], asyncio.Event()).wait()
        yield {"type": "subagent_done", "result": "ok"}


class _World:
    def __init__(self) -> None:
        self.h = _Handler()
        self.ajm = AsyncJobManager(max_running=8, retention_seconds=0.0)
        self.bridge = SubAgentBridge(async_job_manager=self.ajm, agent_tool_handler_factory=lambda: self.h)
        self.repo = _Repo()
        self.tool = SubAgentToolHandler(sub_agent_sessions=self.repo, async_job_manager=self.ajm, bridge=self.bridge)

    async def spawn(self, prompt: str, *, resume: str | None = None):
        extra = {"resume_session_id": SimpleNamespace(value=resume)} if resume else None
        handle = await self.bridge.spawn(
            conv_id=CONV, parent_depth=0, parent_agent_type=None,
            spawn_request=SubAgentSpawnRequest(agent_type="general", prompt=prompt), extra=extra,
        )
        self.repo.rows[handle.subagent_id] = _session(handle.subagent_id, S.RUNNING, 0, "working")
        return handle

    async def finish(self, prompt: str, handle: Any, text: str, age: int) -> None:
        self.h.gates.setdefault(prompt, asyncio.Event()).set()
        await asyncio.sleep(0.05)
        self.repo.rows[handle.subagent_id] = _session(handle.subagent_id, S.DONE, age, text)

    def req(self, **args: Any) -> Any:
        return SimpleNamespace(conversation_id=ConversationId.of(CONV), arguments=args, tab_id=None)

    async def evict(self) -> int:
        """What the manager's 30 s sweep does (retention 0 here: everything finished goes)."""
        await asyncio.sleep(0.01)
        return await self.ajm.evict_dead_letters()


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch) -> None:
    monkeypatch.setattr(mod, "_WAIT_POLL_S", 0.001)


async def test_a_waited_sub_agent_is_not_returned_again_after_its_job_is_evicted() -> None:
    """The exact field sequence: wait(impl) ... 40 s ... wait_any for the others."""
    w = _World()
    impl = await w.spawn("impl")
    await w.finish("impl", impl, "IMPL RESULT", 1)
    first = await w.tool._wait(w.req(action="wait", id=impl.subagent_id, timeout_s=2))  # noqa: SLF001
    assert first.startswith("settled=true")

    ta = await w.spawn("A")
    await w.finish("A", ta, "A RESULT", 5)
    assert await w.evict() >= 1, "the impl job must really be gone for this to mean anything"
    assert w.ajm.get(impl.job_id) is None

    out = await w.tool._wait_any(w.req(action="wait_any", timeout_s=1))  # noqa: SLF001
    assert "A RESULT" in out and "IMPL RESULT" not in out


async def test_asking_again_never_returns_the_delivered_one_once_evicted() -> None:
    w = _World()
    impl = await w.spawn("impl")
    await w.finish("impl", impl, "IMPL RESULT", 1)
    await w.tool._wait(w.req(action="wait", id=impl.subagent_id, timeout_s=2))  # noqa: SLF001
    await w.evict()
    for _ in range(3):
        out = await w.tool._wait_any(w.req(action="wait_any", timeout_s=0.05))  # noqa: SLF001
        assert "IMPL RESULT" not in out
        assert out.startswith("settled=false")


async def test_delivered_by_a_folded_notice_survives_eviction_too() -> None:
    """The other way a result is delivered: the notice is folded into a request."""
    w = _World()
    impl = await w.spawn("impl")
    await w.finish("impl", impl, "IMPL RESULT", 1)
    w.bridge.mark_delivered(impl.subagent_id)  # what the round-open fold does after the ack
    await w.evict()
    out = await w.tool._wait_any(w.req(action="wait_any", timeout_s=0.05))  # noqa: SLF001
    assert "IMPL RESULT" not in out


async def test_an_undelivered_finished_sub_agent_is_still_returned_after_eviction() -> None:
    """Eviction alone must not hide a result nobody has seen."""
    w = _World()
    impl = await w.spawn("impl")
    await w.finish("impl", impl, "IMPL RESULT", 1)
    await w.evict()
    out = await w.tool._wait_any(w.req(action="wait_any", timeout_s=1))  # noqa: SLF001
    assert "IMPL RESULT" in out


async def test_a_resumed_run_is_not_taken_for_the_delivered_first_run() -> None:
    w = _World()
    impl = await w.spawn("impl")
    await w.finish("impl", impl, "FIRST RESULT", 1)
    await w.tool._wait(w.req(action="wait", id=impl.subagent_id, timeout_s=2))  # noqa: SLF001
    await w.evict()
    assert w.bridge.is_delivered(impl.subagent_id)

    again = await w.spawn("fix", resume=impl.subagent_id)
    assert again.subagent_id == impl.subagent_id
    assert not w.bridge.is_delivered(impl.subagent_id), "a new run has not been delivered"
    await w.finish("fix", again, "SECOND RESULT", 9)
    out = await w.tool._wait_any(w.req(action="wait_any", timeout_s=1))  # noqa: SLF001
    assert "SECOND RESULT" in out


async def test_delivery_is_per_sub_agent() -> None:
    w = _World()
    a = await w.spawn("A")
    b = await w.spawn("B")
    await w.finish("A", a, "A RESULT", 1)
    await w.finish("B", b, "B RESULT", 2)
    await w.tool._wait(w.req(action="wait", id=a.subagent_id, timeout_s=2))  # noqa: SLF001
    await w.evict()
    assert w.bridge.is_delivered(a.subagent_id) and not w.bridge.is_delivered(b.subagent_id)


async def test_the_ledger_ignores_an_unknown_id() -> None:
    w = _World()
    w.bridge.mark_delivered("never-registered")
    assert not w.bridge.is_delivered("never-registered")
