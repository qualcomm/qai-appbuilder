# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``subagent.start`` / ``subagent.round`` / ``subagent.end`` from a real sub-agent run.

Drives ``AgentToolHandler.iter_events`` with a scripted model and reads back what reached
the log. Before, a sub-agent's rounds, tools, duration, cost and outcome were not in the log
at all (only one token-bookkeeping line per round).
"""

from __future__ import annotations

import asyncio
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
from qai.platform.logging.subagent_log import SubAgentRunLog

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

USAGE = {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}
_SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"


class _Model:
    """Round n asks for ``plan[n-1]`` tools; then answers. ``fail_at`` ends that round on an
    error frame; ``hang_at`` blocks that round until cancelled."""

    def __init__(
        self,
        plan: list[list[str]],
        *,
        wire: bool = True,
        fail_at: int | None = None,
        hang_at: int | None = None,
        repeat: bool = False,
    ) -> None:
        self.plan, self.wire, self.fail_at, self.hang_at, self.repeat = (
            plan, wire, fail_at, hang_at, repeat,
        )
        self.calls = 0
        self.extras: list[dict[str, Any]] = []
        self.hanging = asyncio.Event()

    def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        extra = dict(request.extra or {})
        self.extras.append(extra)
        box = extra.get("__sent_model_out__")
        if self.wire and isinstance(box, dict):
            box["model"] = f"wire-{self.calls}"
        return self._frames(self.calls)

    async def _frames(self, n: int) -> AsyncIterator[StreamFrame]:
        if n == self.hang_at:
            self.hanging.set()
            await asyncio.Event().wait()
        if n == self.fail_at:
            yield StreamFrame.error(
                frame_id=f"x{n}", sequence=0, code="chat.llm.http_error",
                message=f"upstream 500 api_key={_SECRET}",
            )
            return
        if self.repeat:
            names = self.plan[0]
        elif n <= len(self.plan):
            names = self.plan[n - 1]
        else:
            names = []
        yield StreamFrame.chunk(frame_id=f"c{n}", sequence=0, text="final" if not names else "step")
        for i, name in enumerate(names):
            yield StreamFrame.tool_call(
                frame_id=f"t{n}{i}", sequence=1 + i, tool_name=name, arguments={"path": "same"},
            )
        yield StreamFrame.end(frame_id=f"e{n}", sequence=9, usage=dict(USAGE))


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="ok")

    def schemas(self) -> tuple[dict, ...]:
        return tuple(
            {"type": "function", "function": {"name": n, "parameters": {}}}
            for n in ("read", "grep", "exec")
        )


class _Sessions:
    """Just enough of the session repository for a fresh run to get an id."""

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


def _request(description: str = "look into the build") -> ToolInvocationRequest:
    return ToolInvocationRequest(
        tool_name="agent",
        arguments={"description": description, "subagent_type": "explore"},
        conversation_id=ConversationId("conv-1"),
        tab_id=TabId("tab-1"),
    )


async def _run(model: _Model, *, sessions: _Sessions | None = None, **kw: Any) -> list[dict]:
    handler = AgentToolHandler(
        llm=model, tool_executor=_Tools(), sub_agent_sessions=sessions, **kw,  # type: ignore[arg-type]
    )
    return [ev async for ev in handler.iter_events(_request(), model_hint="claude-sonnet-4")]


def _by(records: list[dict], name: str) -> list[dict]:
    return [r for r in records if r["event"] == name]


async def test_a_run_logs_start_every_round_and_one_end(log) -> None:
    model = _Model([["read", "read", "grep"], ["exec"]])
    await _run(model)
    recs = log()
    assert [r["event"] for r in recs] == [
        "subagent.start", "subagent.round", "subagent.round", "subagent.round", "subagent.end",
    ]
    (start,) = _by(recs, "subagent.start")
    assert start["subagent_type"] == "explore" and start["model"] == "claude-sonnet-4"
    assert start["depth"] == 1 and start["conversation_id"] == "conv-1"

    rounds = _by(recs, "subagent.round")
    assert len(rounds) == model.calls == 3
    assert [r["round"] for r in rounds] == [1, 2, 3]
    assert [r["tools"] for r in rounds] == [["read x2", "grep"], ["exec"], []]
    assert [r["finish"] for r in rounds] == ["tool_calls", "tool_calls", "stop"]
    assert all(r["duration_ms"] is not None for r in rounds)

    (end,) = _by(recs, "subagent.end")
    assert end["outcome"] == "ok" and end["level"] == "INFO"
    assert end["rounds"] == 3 and end["tool_calls"] == 4
    assert end["prompt_tokens"] == 300 and end["total_tokens"] == 315
    assert end["result_chars"] == len("final") and end["duration_ms"] >= 0


async def test_each_round_names_the_model_it_was_sent_to(log) -> None:
    model = _Model([["read"]])
    await _run(model)
    rounds = _by(log(), "subagent.round")
    assert [r["model"] for r in rounds] == ["wire-1", "wire-2"]
    assert {r["selected_model"] for r in rounds} == {"claude-sonnet-4"}
    # the box is a control key: the request carried one per round
    assert all(isinstance(e.get("__sent_model_out__"), dict) for e in model.extras)


async def test_without_a_report_the_round_falls_back_to_the_pick(log) -> None:
    await _run(_Model([["read"]], wire=False))
    for r in _by(log(), "subagent.round"):
        assert r["model"] == "claude-sonnet-4" and "selected_model" not in r


async def test_every_line_of_a_persisted_run_carries_its_id(log) -> None:
    sessions = _Sessions()
    events = await _run(_Model([["read"]]), sessions=sessions)
    (sid,) = sessions.saved
    done = next(e for e in events if e["type"] == "subagent_done")
    assert done.get("subagent_id") == sid
    recs = log()
    assert recs and {r["subagent_id"] for r in recs} == {sid}


async def test_a_round_error_is_one_failed_round_and_a_warning_end(log) -> None:
    await _run(_Model([["read"]], fail_at=2))
    recs = log()
    rounds = _by(recs, "subagent.round")
    assert [r["finish"] for r in rounds] == ["tool_calls", "error"]
    (end,) = _by(recs, "subagent.end")
    assert end["outcome"] == "error" and end["level"] == "WARNING"
    assert "upstream 500" in end["error"]
    assert _SECRET not in log.raw.getvalue()  # type: ignore[attr-defined]


async def test_a_run_cancelled_by_its_parent_still_ends(log) -> None:
    model = _Model([["read"]], hang_at=2)
    handler = AgentToolHandler(llm=model, tool_executor=_Tools())  # type: ignore[arg-type]

    async def consume() -> None:
        async for _ in handler.iter_events(_request(), model_hint="claude-sonnet-4"):
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(model.hanging.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    recs = log()
    (end,) = _by(recs, "subagent.end")
    assert end["outcome"] == "cancelled"
    # the round that was in flight is closed with the run, not lost
    assert [r["finish"] for r in _by(recs, "subagent.round")] == ["tool_calls", "cancelled"]


async def test_a_user_stop_between_rounds_is_interrupted_not_an_error(log) -> None:
    stop = {"set": False}

    class _StopAfterFirstRound(_Model):
        def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
            stop["set"] = self.calls >= 1  # Stop pressed while round 1's tools ran
            return super().stream(request)

    model = _StopAfterFirstRound([["read"], ["read"], ["read"]])
    handler = AgentToolHandler(llm=model, tool_executor=_Tools())  # type: ignore[arg-type]
    _ = [
        e async for e in handler.iter_events(
            _request(), model_hint="claude-sonnet-4", parent_abort_check=lambda: stop["set"],
        )
    ]
    recs = log()
    (end,) = _by(recs, "subagent.end")
    assert end["outcome"] == "interrupted" and end["level"] == "INFO"
    assert end["rounds"] == len(_by(recs, "subagent.round")) >= 1


class _StopsMidStream(_Model):
    """Round ``stop_in`` streams a partial answer, then the user presses Stop while it is
    still streaming (the stream never ends on its own, as with a slow cloud model)."""

    def __init__(self, plan: list[list[str]], stop_in: int, stop: dict) -> None:
        super().__init__(plan)
        self.stop_in, self.stop = stop_in, stop

    async def _frames(self, n: int) -> AsyncIterator[StreamFrame]:
        if n != self.stop_in:
            async for f in super()._frames(n):
                yield f
            return
        yield StreamFrame.chunk(frame_id=f"c{n}", sequence=0, text="partial")
        self.stop["set"] = True
        await asyncio.Event().wait()


@pytest.mark.parametrize("stop_in", [1, 2])
async def test_a_stop_in_the_middle_of_a_stream_is_logged_as_interrupted(log, stop_in: int) -> None:
    # Seen in a real log: the user pressed Stop 2 s into a sub-agent, and subagent.end said
    # outcome=ok, the round finish=ok. The stream guard ends the stream quietly, so the kernel
    # reports a normal finish; only the stop signal and the round that never ended show it.
    stop = {"set": False}
    model = _StopsMidStream([["read"]], stop_in, stop)
    handler = AgentToolHandler(llm=model, tool_executor=_Tools())  # type: ignore[arg-type]
    _ = [
        e async for e in handler.iter_events(
            _request(), model_hint="claude-sonnet-4", parent_abort_check=lambda: stop["set"],
        )
    ]
    recs = log()
    (end,) = _by(recs, "subagent.end")
    assert end["outcome"] == "interrupted" and end["level"] == "INFO"
    rounds = _by(recs, "subagent.round")
    assert len(rounds) == model.calls == stop_in and rounds[-1]["finish"] == "aborted"
    assert "ok" not in {r["finish"] for r in rounds}
    assert end["rounds"] == stop_in


async def test_a_stop_after_the_last_round_ended_does_not_rewrite_the_outcome(
    log, monkeypatch
) -> None:
    # The user presses Stop just as the run completes: every round ended with its END frame,
    # so nothing was cut, and the run is ok. The stop signal alone must not decide.
    stop = {"set": False, "polled_true": False}
    real_round_ended = SubAgentRunLog.round_ended

    def _stop_after_round_two(self: SubAgentRunLog, round_no: int, **kw: Any) -> None:
        real_round_ended(self, round_no, **kw)
        if round_no == 2:  # the last round (one tool round, then the answer) just ended
            stop["set"] = True

    monkeypatch.setattr(SubAgentRunLog, "round_ended", _stop_after_round_two)

    def _abort() -> bool:
        stop["polled_true"] = stop["polled_true"] or stop["set"]
        return stop["set"]

    model = _Model([["read"]])
    handler = AgentToolHandler(llm=model, tool_executor=_Tools())  # type: ignore[arg-type]
    _ = [
        e async for e in handler.iter_events(
            _request(), model_hint="claude-sonnet-4", parent_abort_check=_abort,
        )
    ]
    assert stop["set"], "the test never raised the Stop"
    recs = log()
    (end,) = _by(recs, "subagent.end")
    assert end["outcome"] == "ok"
    rounds = _by(recs, "subagent.round")
    # every round reached its END frame, so each keeps its real finish
    assert [r["finish"] for r in rounds] == ["tool_calls", "stop"]


async def test_hitting_the_round_ceiling_is_incomplete(log) -> None:
    await _run(_Model([["read"]], repeat=True), max_rounds=2)
    (end,) = _by(log(), "subagent.end")
    assert end["outcome"] == "incomplete" and end["reason"] == "max_rounds"
    (start,) = _by(log(), "subagent.start")
    assert start["max_rounds"] == 2


async def test_a_stuck_model_is_stopped_with_the_reason(log) -> None:
    await _run(_Model([["read"]], repeat=True))  # same call every round
    (end,) = _by(log(), "subagent.end")
    assert end["outcome"] == "stopped" and end["reason"] == "no_progress"


async def test_a_missing_task_logs_nothing_from_the_run(log) -> None:
    handler = AgentToolHandler(llm=_Model([]), tool_executor=_Tools())  # type: ignore[arg-type]
    bad = ToolInvocationRequest(
        tool_name="agent", arguments={}, conversation_id=ConversationId("c"), tab_id=TabId("t"),
    )
    _ = [e async for e in handler.iter_events(bad)]
    # refused before a run exists: no start, so no end either (the refusal has its own line)
    assert log() == []


async def test_no_prompt_text_or_tool_arguments_reach_the_lines(log) -> None:
    await _run(_Model([["read"]]))
    text = json.dumps(log())
    assert "look into the build" not in text and '"same"' not in text


async def test_the_usage_bookkeeping_line_is_debug_now(log) -> None:
    await _run(_Model([["read"]]), sessions=_Sessions())
    assert log("chat.diag.subagent_usage") == []
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="DEBUG")
    await _run(_Model([["read"]]), sessions=_Sessions())
    assert '"chat.diag.subagent_usage"' in stream.getvalue()
