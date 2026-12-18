# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A Stop in the middle of a sub-agent's stream is settled as INTERRUPTED everywhere the parent looks.

Field bug (SA-08 e2e): the user pressed Stop while the sub-agent was still writing its last reply.
The log said ``subagent.end outcome=interrupted``, but the session was saved as ``done``, the completion
notice said ``status=done``, ``sub_agent status`` said ``done`` with the cut-off text as "Final output",
and the parent told the user the sub-agent "completed normally". A user who stopped it was told it finished.

A Stop between rounds already settled as INTERRUPTED. These tests pin the mid-stream case to the same result.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters import sub_agent_tool_handler as mod
from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.adapters.background_job_dispatcher import _format_subagent_summary
from qai.chat.application.ports import ToolInvocationRequest, ToolInvocationResult
from qai.chat.domain.events import SubAgentSessionTerminated
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.sub_agent_session import SubAgentSessionStatus

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


class _Model:
    """Round 1 asks for a tool; round 2 streams a partial answer and the user presses Stop while it is still
    streaming (``stop_in=2``) or, for the control, finishes normally (``stop_in=None``)."""

    def __init__(self, stop_in: int | None, stop: dict[str, bool]) -> None:
        self.stop_in, self.stop, self.calls = stop_in, stop, 0

    def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        return self._frames(self.calls)

    async def _frames(self, n: int) -> AsyncIterator[StreamFrame]:
        if n == 1:
            yield StreamFrame.chunk(frame_id="c1", sequence=0, text="step")
            yield StreamFrame.tool_call(frame_id="t1", sequence=1, tool_name="read", arguments={"path": "a"})
            yield StreamFrame.end(frame_id="e1", sequence=9, usage=dict(USAGE))
            return
        yield StreamFrame.chunk(frame_id=f"c{n}", sequence=0, text="All 30 files were read, the first line of every file is")
        if self.stop_in == n:
            self.stop["set"] = True
            await asyncio.Event().wait()
        yield StreamFrame.end(frame_id=f"e{n}", sequence=9, usage=dict(USAGE))


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="ok")

    def schemas(self) -> tuple[dict, ...]:
        return tuple({"type": "function", "function": {"name": n, "parameters": {}}} for n in ("read",))


class _Sessions:
    def __init__(self) -> None:
        self.saved: dict[str, Any] = {}

    async def save(self, session: Any, *, conn: Any = None) -> None:
        self.saved[session.id.value] = session

    async def find(self, session_id: Any) -> Any:
        return self.saved.get(session_id.value)


class _Bus:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)


async def _run(stop_in: int | None) -> tuple[list[dict], _Sessions, _Bus]:
    stop = {"set": False}
    sessions, bus = _Sessions(), _Bus()
    handler = AgentToolHandler(
        llm=_Model(stop_in, stop), tool_executor=_Tools(), sub_agent_sessions=sessions, event_bus=bus,  # type: ignore[arg-type]
    )
    req = ToolInvocationRequest(
        tool_name="agent", arguments={"description": "read files", "subagent_type": "explore"},
        conversation_id=ConversationId("conv-1"), tab_id=TabId("tab-1"),
    )
    events = [
        e async for e in handler.iter_events(
            req, model_hint="claude-sonnet-4", parent_abort_check=lambda: stop["set"],
        )
    ]
    return events, sessions, bus


async def test_a_stop_in_the_middle_of_a_stream_settles_the_session_as_interrupted() -> None:
    events, sessions, _ = await _run(stop_in=2)
    (session,) = sessions.saved.values()
    assert session.status is SubAgentSessionStatus.INTERRUPTED
    done = next(e for e in events if e["type"] == "subagent_done")
    assert done["error_kind"] == "interrupted"
    assert done["recovery_hint"]


async def test_the_result_the_parent_reads_says_it_was_stopped_and_may_be_cut_off() -> None:
    events, _, _ = await _run(stop_in=2)
    result = next(e for e in events if e["type"] == "subagent_done")["result"]
    assert result.startswith("[sub-agent INTERRUPTED")
    assert "PARTIAL" in result
    assert result.endswith("the first line of every file is")  # the partial text is kept, not thrown away


async def test_the_completion_notice_carries_status_interrupted() -> None:
    _, _, bus = await _run(stop_in=2)
    (ev,) = [e for e in bus.events if isinstance(e, SubAgentSessionTerminated)]
    assert ev.status == "interrupted"
    assert ev.result_text.startswith("[sub-agent INTERRUPTED")


async def test_a_normal_run_is_still_done_with_no_interrupted_marker() -> None:
    events, sessions, bus = await _run(stop_in=None)
    (session,) = sessions.saved.values()
    assert session.status is SubAgentSessionStatus.DONE
    done = next(e for e in events if e["type"] == "subagent_done")
    assert "error_kind" not in done and "INTERRUPTED" not in done["result"]
    (ev,) = [e for e in bus.events if isinstance(e, SubAgentSessionTerminated)]
    assert ev.status == "done"


# --- what the parent is told ---------------------------------------------------------------------


def _ev(status: str) -> SubAgentSessionTerminated:
    return SubAgentSessionTerminated(
        parent_tab_id=TabId("t"), parent_conversation_id=ConversationId("c"), subagent_id="sa1",
        subagent_name="Read files", status=status, result_text="partial", terminated_at=datetime(2026, 12, 18, tzinfo=UTC),
    )


async def test_the_notice_text_tells_the_parent_to_say_it_was_interrupted() -> None:
    text = _format_subagent_summary(_ev("interrupted"))
    assert "status=interrupted" in text and "stopped this sub-agent" in text and "do not present it as completed" in text


async def test_the_notice_for_a_finished_sub_agent_is_unchanged() -> None:
    text = _format_subagent_summary(_ev("done"))
    assert "status=done" in text and "stopped" not in text


class _Repo:
    def __init__(self, session: Any) -> None:
        self.session = session

    async def find(self, session_id: Any) -> Any:
        return self.session


def _session(status: SubAgentSessionStatus) -> Any:
    msg = SimpleNamespace(role=SimpleNamespace(value="assistant"), content=SimpleNamespace(text="partial text"))
    return SimpleNamespace(status=status, rounds=2, messages=[msg])


def _req(action: str) -> ToolInvocationRequest:
    return ToolInvocationRequest(
        tool_name="sub_agent", arguments={"action": action, "id": "sa1", "timeout_s": 1},
        conversation_id=ConversationId("conv-1"), tab_id=TabId("tab-1"),
    )


@pytest.mark.parametrize("action", ["status", "wait"])
@pytest.mark.parametrize(("status", "expect_note"), [
    (SubAgentSessionStatus.INTERRUPTED, True), (SubAgentSessionStatus.DONE, False), (SubAgentSessionStatus.ERROR, False),
])
async def test_status_and_wait_tell_the_parent_only_when_the_session_was_interrupted(
    action: str, status: SubAgentSessionStatus, expect_note: bool,
) -> None:
    h = mod.SubAgentToolHandler(sub_agent_sessions=_Repo(_session(status)))  # type: ignore[arg-type]
    out = await h.execute(_req(action))
    assert f"status={status.value}" in out
    assert ("STOPPED BY THE USER" in out) is expect_note
    assert "partial text" in out  # the partial result is still handed over, only labelled
