# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""What a sub-agent started in the background must not outlive the sub-agent.

The main agent and its sub-agents share one conversation id, so the process manager cannot tell
who started a process by ``session_id`` alone. Each tool call now carries ``agent_id`` (``"main"``
or the sub-agent id), and when a sub-agent's loop ends - however it ends - the handler stops the
processes that agent owns.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.sub_agent_abort_registry import InMemorySubAgentAbortRegistry
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.application.ports import ToolInvocationRequest, ToolInvocationResult
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = pytest.mark.unit

USAGE = {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}


class _Model:
    """Round 1 asks for one ``read``; round 2 either answers or fails."""

    def __init__(self, *, fail_at: int | None = None) -> None:
        self.fail_at = fail_at
        self.calls = 0

    def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        return self._frames(self.calls)

    async def _frames(self, n: int) -> AsyncIterator[StreamFrame]:
        if n == self.fail_at:
            yield StreamFrame.error(
                frame_id=f"x{n}", sequence=0, code="chat.llm.http_error", message="upstream 500"
            )
            return
        if n == 1:
            yield StreamFrame.tool_call(
                frame_id="t1", sequence=0, tool_name="read", arguments={"path": "a"}
            )
        else:
            yield StreamFrame.chunk(frame_id=f"c{n}", sequence=0, text="all done")
        yield StreamFrame.end(frame_id=f"e{n}", sequence=1, usage=dict(USAGE))


class _Tools:
    def __init__(self) -> None:
        self.requests: list[ToolInvocationRequest] = []

    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        self.requests.append(request)
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="ok")

    def schemas(self) -> tuple[dict, ...]:
        return ({"type": "function", "function": {"name": "read", "parameters": {}}},)


class _Sessions:
    def __init__(self) -> None:
        self.saved: dict[str, Any] = {}

    async def save(self, session: Any, *, conn: Any = None) -> None:
        self.saved[session.id.value] = session

    async def find(self, session_id: Any) -> Any:
        return self.saved.get(session_id.value)


class _Bus:
    async def publish(self, event: Any) -> None:
        return None


def _wire(model: _Model, stop_calls: list[tuple[str, str]], *, boom: bool = False):
    registry = InMemorySubAgentAbortRegistry()
    tools = _Tools()
    handler = AgentToolHandler(
        llm=model,  # type: ignore[arg-type]
        tool_executor=tools,
        sub_agent_sessions=_Sessions(),
        abort_registry=registry,
        event_bus=_Bus(),
    )

    async def _stop(conversation_id: str, subagent_id: str) -> list[str]:
        stop_calls.append((conversation_id, subagent_id))
        if boom:
            raise RuntimeError("manager exploded")
        return ["bgp_X (http.server)"]

    handler._stop_owned_processes = _stop  # noqa: SLF001
    bridge = SubAgentBridge(
        async_job_manager=AsyncJobManager(max_running=4),
        agent_tool_handler_factory=lambda: handler,
        subagent_abort_registry=registry,
    )
    return bridge, tools


async def _run_to_end(bridge: SubAgentBridge) -> str:
    handle = await bridge.spawn(
        conv_id="conv-1", parent_depth=0, parent_agent_type=None, tab_id="tab-1",
        spawn_request=SubAgentSpawnRequest(prompt="look into it", agent_type="explore"),
    )
    for _ in range(300):
        job = bridge.status(handle.subagent_id)
        if job is not None and job.is_terminal:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    return handle.subagent_id


async def test_a_normal_finish_stops_what_the_subagent_started() -> None:
    calls: list[tuple[str, str]] = []
    bridge, _ = _wire(_Model(), calls)
    sid = await _run_to_end(bridge)
    assert calls == [("conv-1", sid)]


async def test_an_errored_run_stops_what_the_subagent_started_too() -> None:
    calls: list[tuple[str, str]] = []
    bridge, _ = _wire(_Model(fail_at=2), calls)
    sid = await _run_to_end(bridge)
    assert calls == [("conv-1", sid)]


async def test_a_cleanup_failure_never_breaks_the_run() -> None:
    calls: list[tuple[str, str]] = []
    bridge, _ = _wire(_Model(), calls, boom=True)
    sid = await _run_to_end(bridge)
    assert calls == [("conv-1", sid)]  # it was attempted ...
    job = bridge.status(sid)
    assert job is not None and job.is_terminal  # ... and the run still settled normally


async def test_without_a_cleanup_hook_nothing_changes() -> None:
    """Legacy / unit-stub wiring: no manager bound, so no cleanup and no error."""
    registry = InMemorySubAgentAbortRegistry()
    handler = AgentToolHandler(
        llm=_Model(),  # type: ignore[arg-type]
        tool_executor=_Tools(),
        sub_agent_sessions=_Sessions(),
        abort_registry=registry,
        event_bus=_Bus(),
    )
    assert handler._stop_owned_processes is None  # noqa: SLF001
    bridge = SubAgentBridge(
        async_job_manager=AsyncJobManager(max_running=4),
        agent_tool_handler_factory=lambda: handler,
        subagent_abort_registry=registry,
    )
    sid = await _run_to_end(bridge)
    job = bridge.status(sid)
    assert job is not None and job.is_terminal


async def test_a_subagents_tool_calls_name_the_subagent_as_their_agent() -> None:
    calls: list[tuple[str, str]] = []
    bridge, tools = _wire(_Model(), calls)
    sid = await _run_to_end(bridge)
    reads = [r for r in tools.requests if r.tool_name == "read"]
    assert reads and all(r.agent_id == sid for r in reads)


def test_a_request_with_no_agent_id_is_the_main_agent() -> None:
    from qai.chat.domain.ids import ConversationId, TabId

    req = ToolInvocationRequest(
        tab_id=TabId.of("tab-1"), conversation_id=ConversationId("c"), tool_name="exec", arguments={}
    )
    assert req.agent_id == "main"
