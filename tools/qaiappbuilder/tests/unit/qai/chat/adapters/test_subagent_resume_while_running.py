# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A sub-agent that is still running is not resumed.

Field bug: the main agent woke a sub-agent (``resume_subagent_id``) while its
first run was still going. Two runs then wrote the same session: dozens of
``SubAgentSessionConflictError``, and the resumed run's card (a new handle id
with no row of its own) polled a 404 for its whole life.

The bridge now refuses to resume a session that has an unsettled run - its own
or an earlier resume of it - and says what to do instead. Once the run has
finished, resuming works as before. Resuming one session never blocks another.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.domain.sub_agent_error import SubAgentError, SubAgentErrorKind
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = pytest.mark.unit


class _Handler:
    """Fake AgentToolHandler: every run stays RUNNING until ``release`` is set."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.started = 0

    async def iter_events(self, request: Any, **kwargs: Any):
        self.started += 1
        kwargs["on_running_persisted"]()
        await self.release.wait()
        yield {"type": "subagent_done", "result": "ok"}


def _bridge() -> tuple[SubAgentBridge, _Handler]:
    handler = _Handler()
    return (
        SubAgentBridge(
            async_job_manager=AsyncJobManager(max_running=8),
            agent_tool_handler_factory=lambda: handler,
        ),
        handler,
    )


async def _spawn(b: SubAgentBridge, prompt: str, *, resume: str | None = None, conv: str = "c-1"):
    # the real caller passes a SubAgentSessionId; only ``.value`` is read
    extra = {"resume_session_id": SimpleNamespace(value=resume)} if resume else None
    return await b.spawn(
        conv_id=conv,
        parent_depth=0,
        parent_agent_type=None,
        spawn_request=SubAgentSpawnRequest(agent_type="general", prompt=prompt),
        extra=extra,
    )


async def _settle(b: SubAgentBridge, h: _Handler) -> None:
    h.release.set()
    await asyncio.gather(*list(b._tasks))  # noqa: SLF001


def test_resuming_a_running_sub_agent_is_refused() -> None:
    async def run() -> None:
        b, h = _bridge()
        first = await _spawn(b, "implement the game")
        with pytest.raises(SubAgentError) as ei:
            await _spawn(b, "fix the timer", resume=first.subagent_id)
        err = ei.value
        assert err.kind is SubAgentErrorKind.PREFLIGHT
        assert first.subagent_id in err.message
        text = err.render_for_llm()
        assert f'sub_agent(action="wait", id="{first.subagent_id}")' in text
        assert "without resume_subagent_id" in text
        assert h.started == 1  # the refused resume never ran
        await _settle(b, h)

    asyncio.run(run())


def test_resuming_after_it_finished_works() -> None:
    async def run() -> None:
        b, h = _bridge()
        first = await _spawn(b, "implement the game")
        await _settle(b, h)
        again = await _spawn(b, "fix the timer", resume=first.subagent_id)
        # same sub-agent: the handle IS the session id; only the run (job) is new
        assert again.subagent_id == first.subagent_id
        assert again.job_id != first.job_id
        await _settle(b, h)

    asyncio.run(run())


def test_a_second_resume_while_the_first_resume_runs_is_refused() -> None:
    async def run() -> None:
        b, h = _bridge()
        first = await _spawn(b, "implement the game")
        await _settle(b, h)
        h.release.clear()
        await _spawn(b, "fix the timer", resume=first.subagent_id)  # still running
        with pytest.raises(SubAgentError):
            await _spawn(b, "fix the flags", resume=first.subagent_id)
        await _settle(b, h)

    asyncio.run(run())


def test_resuming_one_session_is_not_blocked_by_another_running() -> None:
    async def run() -> None:
        b, h = _bridge()
        busy = await _spawn(b, "review the code")
        done = await _spawn(b, "implement the game")
        # let ``done`` finish while ``busy`` keeps running: a fresh handler gate
        h.release.set()
        await asyncio.gather(*list(b._tasks))  # noqa: SLF001
        h.release.clear()
        again = await _spawn(b, "second look", resume=done.subagent_id)
        assert again.subagent_id == done.subagent_id != busy.subagent_id
        await _settle(b, h)

    asyncio.run(run())


def test_a_fresh_spawn_without_resume_is_unaffected() -> None:
    async def run() -> None:
        b, h = _bridge()
        await _spawn(b, "task one")
        await _spawn(b, "task two")  # different task, no resume: fine
        assert h.started == 2
        await _settle(b, h)

    asyncio.run(run())


def test_resume_in_another_conversation_is_not_blocked() -> None:
    async def run() -> None:
        b, h = _bridge()
        first = await _spawn(b, "implement the game", conv="c-1")
        # same session id named from a different conversation: not its run
        await _spawn(b, "fix", resume=first.subagent_id, conv="c-2")
        await _settle(b, h)

    asyncio.run(run())
