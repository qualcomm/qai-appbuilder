# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""The two in-handler consumers of ``iter_events`` settle a failed run at once.

Same bug as ``test_subagent_runner_error_settles`` (the runner), in the two places
that turn a sub-agent's event stream into a string inside ``AgentToolHandler``:

* ``_reduce_spawn_events_to_string`` - a sub-agent that spawns its own sub-agent;
* ``execute`` without a bridge - the inline (legacy) ``agent`` tool path.

Both returned on the first ``subagent_error`` and left the nested run's generator
suspended, so its session stayed ``running`` and its ``subagent.end`` was written
(as ``cancelled``) only when the generator was garbage-collected. The string
handed back to the caller is unchanged: ``[sub-agent error: <first message>]``.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.application.ports import ToolInvocationRequest, ToolInvocationResult
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.domain.stream_frame import StreamFrame
from qai.platform.logging import configure_logging

pytestmark = pytest.mark.unit

USAGE = {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}


class _Model:
    """Serves the calls in order: ``script[i]`` is what call ``i+1`` returns.

    ``"spawn"`` asks for one ``agent`` call, ``"fail"`` ends on an error frame,
    ``"stop"`` answers with text.
    """

    def __init__(self, script: list[str]) -> None:
        self.script = script
        self.calls = 0
        self.requests: list[Any] = []

    def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        self.requests.append(request)
        return self._frames(self.script[self.calls - 1])

    async def _frames(self, step: str) -> AsyncIterator[StreamFrame]:
        if step == "fail":
            yield StreamFrame.error(
                frame_id="x", sequence=0, code="chat.llm.http_error",
                message="child upstream 500",
            )
            return
        if step == "spawn":
            yield StreamFrame.tool_call(
                frame_id="t", sequence=0, tool_name="agent",
                arguments={"description": "child task", "subagent_type": "general"},
            )
        else:
            yield StreamFrame.chunk(frame_id="c", sequence=0, text="parent done")
        yield StreamFrame.end(frame_id="e", sequence=9, usage=dict(USAGE))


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


@pytest.fixture
def log():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="INFO")

    def read() -> list[dict]:
        out = []
        for line in stream.getvalue().splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if str(rec.get("event", "")).startswith("subagent."):
                out.append(rec)
        return out

    yield read
    configure_logging(stream=io.StringIO())


def _request(description: str = "parent task") -> ToolInvocationRequest:
    return ToolInvocationRequest(
        tool_name="agent",
        arguments={"description": description, "subagent_type": "general"},
        conversation_id=ConversationId("conv-1"),
        tab_id=TabId("tab-1"),
    )


def _status_by_depth(sessions: _Sessions) -> dict[int, str]:
    return {s.depth: s.status.value for s in sessions.saved.values()}


async def test_a_nested_sub_agent_that_fails_settles_before_its_parent_goes_on(log) -> None:
    model = _Model(["spawn", "fail", "stop"])  # parent round 1, child round 1, parent round 2
    sessions = _Sessions()
    handler = AgentToolHandler(
        llm=model, tool_executor=_Tools(), sub_agent_sessions=sessions,  # type: ignore[arg-type]
    )
    events = [
        ev async for ev in handler.iter_events(
            _request(), model_hint="m", subagent_type="general", allow_spawn=True,
        )
    ]
    assert events[-1]["type"] == "subagent_done"

    # the child settled as error, the parent finished normally
    assert len(sessions.saved) == 2
    assert _status_by_depth(sessions) == {1: "done", 2: "error"}

    # the parent's model got the labelled error string as the tool result
    parent_round2_wire = json.dumps(model.requests[2].extra.get("messages"), default=str)
    assert "[sub-agent error: child upstream 500]" in parent_round2_wire

    ends = [r for r in log() if r["event"] == "subagent.end"]
    by_depth = {
        next(s.depth for s in sessions.saved.values() if s.id.value == r["subagent_id"]):
        (r["outcome"], r["level"])
        for r in ends
    }
    assert by_depth == {2: ("error", "WARNING"), 1: ("ok", "INFO")}
    # the child's end is written BEFORE the parent goes on (not at garbage collection)
    assert [r["outcome"] for r in ends] == ["error", "ok"]
    assert not any(r.get("outcome") == "cancelled" for r in log())


async def test_execute_without_a_bridge_settles_a_failed_run(log) -> None:
    sessions = _Sessions()
    handler = AgentToolHandler(
        llm=_Model(["fail"]), tool_executor=_Tools(), sub_agent_sessions=sessions,  # type: ignore[arg-type]
    )
    text = await handler.execute(_request())
    assert text == "[sub-agent error: child upstream 500]"
    (session,) = sessions.saved.values()
    assert session.status.value == "error"
    (end,) = [r for r in log() if r["event"] == "subagent.end"]
    assert end["outcome"] == "error"


async def test_the_reducer_returns_the_first_error_and_reads_to_the_end() -> None:
    state = {"read_to_end": False, "closed": False}

    async def stream():  # noqa: ANN202
        try:
            yield {"type": "subagent_output", "content": "partial"}
            yield {"type": "subagent_error", "message": "first"}
            yield {"type": "subagent_error", "message": "second"}
            yield {"type": "subagent_done", "result": "x", "subagent_id": "sid"}
            state["read_to_end"] = True
        finally:
            state["closed"] = True

    handler = AgentToolHandler(llm=_Model([]), tool_executor=_Tools())  # type: ignore[arg-type]
    assert await handler._reduce_spawn_events_to_string(stream()) == "[sub-agent error: first]"
    assert state == {"read_to_end": True, "closed": True}


async def test_the_reducer_success_path_is_unchanged() -> None:
    async def stream():  # noqa: ANN202
        yield {"type": "subagent_output", "content": "partial"}
        yield {"type": "subagent_done", "result": "final", "subagent_id": "sid-1"}

    handler = AgentToolHandler(llm=_Model([]), tool_executor=_Tools())  # type: ignore[arg-type]
    assert await handler._reduce_spawn_events_to_string(stream()) == "subagent_id: sid-1\nfinal"
