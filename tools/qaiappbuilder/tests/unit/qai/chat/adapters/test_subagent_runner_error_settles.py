# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A sub-agent whose round fails settles as ``error`` the moment it fails.

Field bug (v3.2.0 .. 3.2.1): the main agent spawns through SubAgentBridge ->
SubAgentRunner -> AgentToolHandler.iter_events. The runner raised on the FIRST
``subagent_error`` event and stopped reading - but that event is not the last one:
after it the run settles its session, publishes ``SubAgentSessionTerminated``,
writes ``subagent.end`` and yields ``subagent_done``. None of that ran. The
generator stayed suspended until it was garbage-collected (~50 s later, when the
job was dead-letter evicted) and then settled as a CANCEL: session
``interrupted``, notice ``interrupted``, ``subagent.end outcome=cancelled``.
Meanwhile the parent card polled ``running``, the task summary showed the run
as still in flight, and the late ``interrupted`` notice (a different dedup key
than the ``error`` a ``sub_agent wait`` had already consumed) woke the main
agent for an extra turn.

These tests drive the production path and check the state RIGHT AFTER the
failure, so they do not depend on garbage-collection timing.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.adapters.async_job_manager import AsyncJobManager, AsyncJobStatus
from qai.chat.adapters.sub_agent_abort_registry import InMemorySubAgentAbortRegistry
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.adapters.subagent_runner import SubAgentRun, SubAgentRunner
from qai.chat.application.ports import ToolInvocationRequest, ToolInvocationResult
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.sub_agent_error import SubAgentError, SubAgentErrorKind
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest
from qai.platform.logging import configure_logging

pytestmark = pytest.mark.unit

USAGE = {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}
_SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"


class _Model:
    """Round ``n`` asks for one ``read``; round ``fail_at`` ends on an error frame."""

    def __init__(self, *, fail_at: int) -> None:
        self.fail_at = fail_at
        self.calls = 0

    def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        return self._frames(self.calls)

    async def _frames(self, n: int) -> AsyncIterator[StreamFrame]:
        if n == self.fail_at:
            yield StreamFrame.error(
                frame_id=f"x{n}", sequence=0, code="chat.llm.http_error",
                message=f"upstream 500 api_key={_SECRET}",
            )
            return
        yield StreamFrame.chunk(frame_id=f"c{n}", sequence=0, text="step")
        yield StreamFrame.tool_call(
            frame_id=f"t{n}", sequence=1, tool_name="read", arguments={"path": "a"},
        )
        yield StreamFrame.end(frame_id=f"e{n}", sequence=2, usage=dict(USAGE))


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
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
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)


@pytest.fixture
def log():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="INFO")

    def read(prefix: str = "subagent.") -> list[dict]:
        out = []
        for line in stream.getvalue().splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if str(rec.get("event", "")).startswith(prefix):
                out.append(rec)
        return out

    read.raw = stream  # type: ignore[attr-defined]
    yield read
    configure_logging(stream=io.StringIO())


def _wire(fail_at: int):
    sessions, bus, registry = _Sessions(), _Bus(), InMemorySubAgentAbortRegistry()
    handler = AgentToolHandler(
        llm=_Model(fail_at=fail_at), tool_executor=_Tools(),  # type: ignore[arg-type]
        sub_agent_sessions=sessions, abort_registry=registry, event_bus=bus,
    )
    ajm = AsyncJobManager(max_running=4)
    bridge = SubAgentBridge(
        async_job_manager=ajm, agent_tool_handler_factory=lambda: handler,
        subagent_abort_registry=registry,
    )
    return bridge, sessions, bus, registry


async def _spawn_and_settle(bridge: SubAgentBridge) -> str:
    handle = await bridge.spawn(
        conv_id="conv-1", parent_depth=0, parent_agent_type=None, tab_id="tab-1",
        spawn_request=SubAgentSpawnRequest(prompt="look into it", agent_type="explore"),
    )
    for _ in range(200):  # the run is a background task; wait for its job to settle
        job = bridge.status(handle.subagent_id)
        if job is not None and job.is_terminal:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)  # let the run's own settlement finish
    return handle.subagent_id


@pytest.mark.parametrize("fail_at", [1, 2])
async def test_a_failed_round_settles_the_run_as_error_at_once(log, fail_at: int) -> None:
    bridge, sessions, bus, registry = _wire(fail_at)
    sid = await _spawn_and_settle(bridge)

    job = bridge.status(sid)
    assert job is not None and job.status is AsyncJobStatus.FAILED
    assert job.error is not None and "upstream 500" in job.error.message

    # session settled as error (was: still ``running``, later ``interrupted``)
    assert sessions.saved[sid].status.value == "error"
    # the main agent's notice says error, under the dedup key ``sub_agent wait`` uses
    assert [e.status for e in bus.events] == ["error"]
    # the stop flag is released (was: held until garbage collection)
    assert not registry.is_running(sid)

    recs = log()
    rounds = [r for r in recs if r["event"] == "subagent.round"]
    assert rounds[-1]["finish"] == "error" and rounds[-1]["round"] == fail_at
    (end,) = [r for r in recs if r["event"] == "subagent.end"]
    assert end["outcome"] == "error" and end["level"] == "WARNING"
    assert "upstream 500" in end["error"]
    assert not any(r.get("outcome") == "cancelled" or r.get("finish") == "cancelled" for r in recs)
    assert _SECRET not in log.raw.getvalue()  # type: ignore[attr-defined]


class _ScriptedHandler:
    """Fake handler: an error event followed by the rest of the run."""

    def __init__(self, events: list[dict]) -> None:
        self.events = events
        self.read_to_end = False
        self.closed = False

    async def iter_events(self, request: Any, **kwargs: Any):  # noqa: ANN201
        try:
            for ev in self.events:
                yield ev
            self.read_to_end = True
        finally:
            self.closed = True


def _run() -> SubAgentRun:
    return SubAgentRun(
        job_id="j", subagent_id="01HZZZZZZZZZZZZZZZZZZZZZZZ", conv_id="c", tab_id="t",
        depth=1, request=SubAgentSpawnRequest(prompt="x", agent_type="explore"), extra={},
    )


async def test_the_runner_reads_past_the_error_and_raises_the_first_one() -> None:
    handler = _ScriptedHandler([
        {"type": "subagent_output", "content": "partial"},
        {"type": "subagent_error", "message": "round 1 failed"},
        {"type": "subagent_error", "message": "a later error"},
        {"type": "subagent_done", "result": "[sub-agent round 1 error: round 1 failed]"},
    ])
    with pytest.raises(SubAgentError) as info:
        await SubAgentRunner(lambda: handler).run(_run())
    assert info.value.kind is SubAgentErrorKind.EXECUTION
    assert info.value.message == "round 1 failed"
    assert handler.read_to_end and handler.closed


async def test_the_runner_closes_the_stream_when_it_is_cancelled() -> None:
    gate = asyncio.Event()

    class _Hanging(_ScriptedHandler):
        async def iter_events(self, request: Any, **kwargs: Any):  # noqa: ANN201
            try:
                yield {"type": "subagent_output", "content": "x"}
                await gate.wait()
                yield {"type": "subagent_done", "result": "never"}
            finally:
                self.closed = True

    handler = _Hanging([])
    task = asyncio.create_task(SubAgentRunner(lambda: handler).run(_run()))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert handler.closed


async def test_a_clean_run_still_returns_its_result() -> None:
    handler = _ScriptedHandler([
        {"type": "subagent_output", "content": "a"},
        {"type": "subagent_done", "result": "final"},
    ])
    assert await SubAgentRunner(lambda: handler).run(_run()) == "final"
    assert handler.closed
