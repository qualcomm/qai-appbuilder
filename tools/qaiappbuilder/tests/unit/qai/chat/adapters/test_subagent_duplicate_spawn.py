# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A sub-agent already running a task is not started a second time.

Field bug: a model that had just started a sub-agent started a second one with a
word-for-word identical task while the first was still running; both ran to
completion and both were paid for (in one stored conversation the twin ran 42
rounds / 1.3M tokens). Now the bridge refuses a spawn whose (agent type, task)
matches an UNSETTLED sub-agent of the same conversation, and tells the model to
wait for the first one instead.

A finished sub-agent is not a duplicate: re-running a test after a fix is a
legitimate thing to do. A resume (a deliberate wake of an existing sub-agent) and
a different task or type are never refused either.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.domain.sub_agent_error import SubAgentError, SubAgentErrorKind
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = pytest.mark.unit

_TASK = "Review C:/WoS_AI/minesweeper/index.html and report bugs"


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


def _bridge() -> tuple[SubAgentBridge, _Handler, AsyncJobManager]:
    handler = _Handler()
    ajm = AsyncJobManager(max_running=8)
    return (
        SubAgentBridge(async_job_manager=ajm, agent_tool_handler_factory=lambda: handler),
        handler,
        ajm,
    )


async def _spawn(
    b: SubAgentBridge,
    prompt: str = _TASK,
    agent_type: str = "explore",
    conv: str = "c-1",
    extra: dict[str, Any] | None = None,
):
    return await b.spawn(
        conv_id=conv,
        parent_depth=0,
        parent_agent_type=None,
        spawn_request=SubAgentSpawnRequest(agent_type=agent_type, prompt=prompt),
        extra=extra,
    )


def test_identical_task_while_the_first_is_running_is_refused() -> None:
    async def run() -> None:
        b, h, ajm = _bridge()
        first = await _spawn(b)
        with pytest.raises(SubAgentError) as ei:
            await _spawn(b)
        err = ei.value
        assert err.kind is SubAgentErrorKind.PREFLIGHT
        assert first.subagent_id in err.message
        # what the model reads: where the result is and what to call instead
        text = err.render_for_llm()
        assert f'sub_agent(action="wait", id="{first.subagent_id}")' in text
        assert "Do not start it again" in text
        # nothing extra was registered or run
        assert len(ajm.list_by_owner("c-1")) == 1
        await asyncio.sleep(0.02)
        assert h.started == 1
        h.release.set()
        await asyncio.sleep(0.05)

    asyncio.run(run())


def test_whitespace_differences_do_not_hide_a_duplicate() -> None:
    async def run() -> None:
        b, h, _ = _bridge()
        await _spawn(b, "Review  the file\n and   report")
        with pytest.raises(SubAgentError):
            await _spawn(b, "  Review the file and report ")
        h.release.set()
        await asyncio.sleep(0.05)

    asyncio.run(run())


def test_a_different_task_or_type_or_conversation_is_allowed() -> None:
    async def run() -> None:
        b, h, ajm = _bridge()
        await _spawn(b)
        await _spawn(b, prompt=_TASK + " (focus on the timer)")  # different task
        await _spawn(b, agent_type="general")  # different type
        await _spawn(b, conv="c-2")  # different conversation
        assert len(ajm.list_by_owner("c-1")) == 3 and len(ajm.list_by_owner("c-2")) == 1
        h.release.set()
        await asyncio.sleep(0.05)

    asyncio.run(run())


def test_a_finished_sub_agent_is_not_a_duplicate() -> None:
    """Re-running the same review after a fix is legitimate."""

    async def run() -> None:
        b, h, ajm = _bridge()
        first = await _spawn(b)
        h.release.set()
        for _ in range(50):  # let it settle
            job = ajm.get(first.job_id)
            if job is not None and job.is_terminal:
                break
            await asyncio.sleep(0.02)
        assert ajm.get(first.job_id).is_terminal  # type: ignore[union-attr]
        again = await _spawn(b)
        assert again.subagent_id != first.subagent_id

    asyncio.run(run())


def test_a_resume_of_a_finished_sub_agent_is_not_a_duplicate() -> None:
    """Resuming a sub-agent that is still running is refused for its own reason
    (see test_subagent_resume_while_running); once it finished, a resume with the
    very same task text is a deliberate wake, not a repeat."""

    async def run() -> None:
        b, h, ajm = _bridge()
        first = await _spawn(b)
        h.release.set()
        for _ in range(50):
            job = ajm.get(first.job_id)
            if job is not None and job.is_terminal:
                break
            await asyncio.sleep(0.01)
        h.release.clear()
        again = await _spawn(b, extra={"resume_session_id": first.subagent_id})
        assert again.subagent_id != first.subagent_id
        h.release.set()
        await asyncio.sleep(0.05)

    asyncio.run(run())


def test_the_slot_is_free_again_once_the_first_settles() -> None:
    async def run() -> None:
        b, h, ajm = _bridge()
        first = await _spawn(b)
        with pytest.raises(SubAgentError):
            await _spawn(b)
        h.release.set()
        for _ in range(50):
            job = ajm.get(first.job_id)
            if job is not None and job.is_terminal:
                break
            await asyncio.sleep(0.02)
        await _spawn(b)  # no longer a duplicate

    asyncio.run(run())


def test_unsettled_for_lists_only_queued_and_running() -> None:
    async def run() -> None:
        b, h, _ = _bridge()
        a = await _spawn(b, "task a")
        c = await _spawn(b, "task b")
        assert {sa for sa, _ in b.unsettled_for("c-1")} == {a.subagent_id, c.subagent_id}
        assert b.unsettled_for("other") == []
        h.release.set()
        for _ in range(50):
            if not b.unsettled_for("c-1"):
                break
            await asyncio.sleep(0.02)
        assert b.unsettled_for("c-1") == []

    asyncio.run(run())
