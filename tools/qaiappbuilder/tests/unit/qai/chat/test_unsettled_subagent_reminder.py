# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""A turn must not close while a sub-agent it started is still running.

Regression for the "main agent finishes first, the sub-agent's findings arrive
in a separate follow-up turn and are never acted on" behaviour: the model marked
"start a sub-agent to test and fix" as done and wrote its summary while the
sub-agent was still working, so the fix step never happened.

Pinned here:

* a round that would close while a sub-agent is queued/running is reopened with
  a reminder naming it, and the model can then wait and use the result;
* the reminder is bounded (``MAX_UNSETTLED_REMINDERS``) so a model that ignores
  it still closes, and the post-turn drain still delivers the result;
* nothing is added when no sub-agent is running, on a user Stop, or when the
  bridge cannot answer;
* the reminder row is a mid-turn ``role:user`` row (compressor keeps it, the
  marker never reaches the provider).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from tests.unit.qai.chat.test_round_open_notice_fold import (
    _Harness,
    _ScriptedLLM,
)

from qai.chat.application.use_cases._single_agent_turn import MID_TURN_USER_META_KEY
from qai.chat.application.use_cases._turn_notices import (
    MAX_UNSETTLED_REMINDERS,
    render_unsettled_reminder,
    unsettled_subagents,
)
from qai.chat.domain.stream_frame import StreamFrame

pytestmark = [pytest.mark.unit]

_SA = "01SUBAGENTRUNNING"


class _Job:
    def __init__(self, terminal: bool = False) -> None:
        self.is_terminal = terminal


class _Bridge:
    """Stands in for ``SubAgentBridge``: ``running`` is mutated by the test."""

    def __init__(self, running: list[str]) -> None:
        self.running = list(running)
        self.lookups = 0

    def unsettled_for(self, conv_id: str) -> list[tuple[str, Any]]:
        self.lookups += 1
        return [(sa, _Job()) for sa in self.running]


class _AnswersAfterToolsLLM(_ScriptedLLM):
    """``tool_rounds`` tool calls (e.g. the one that started the sub-agent),
    then EVERY later request answers with plain text and never calls a tool."""

    async def _iter(self, n: int) -> AsyncIterator[StreamFrame]:
        if self._on_request is not None:
            await self._on_request(n)
        usage = {"prompt_tokens": 100, "completion_tokens": 10}
        if n <= self._tool_rounds:
            yield StreamFrame.chunk(frame_id=f"c-{n}", sequence=0, text=f"step {n}")
            yield StreamFrame.tool_call(
                frame_id=f"tc-{n}",
                sequence=1,
                tool_name="grep",
                arguments={"pattern": f"p{n}", "path": f"f{n}.py"},
            )
            yield StreamFrame.end(frame_id=f"e-{n}", sequence=2, usage=usage)
        else:
            yield StreamFrame.chunk(frame_id=f"c-{n}", sequence=0, text=f"answer {n}")
            yield StreamFrame.end(frame_id=f"e-{n}", sequence=1, usage=usage)


def _reminder_rows(wire: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        m
        for m in wire
        if m.get("role") == "user" and "still running" in str(m.get("content") or "")
    ]


async def _run(h: _Harness, llm: Any, bridge: Any) -> Any:
    uc = h.use_case(llm)
    uc._sub_agent_bridge = bridge
    await h.run(uc)
    return uc


# ── helpers ──


def test_reminder_names_every_running_subagent_and_the_wait_call() -> None:
    one = render_unsettled_reminder(["a1"])
    assert "a1" in one and 'sub_agent(action="wait", id="a1")' in one
    many = render_unsettled_reminder(["a1", "b2"])
    assert "a1" in many and "b2" in many and "wait_any" in many
    assert "Do NOT write the final summary yet" in one


def test_unsettled_subagents_degrades_to_empty() -> None:
    assert unsettled_subagents(None, "c") == []
    assert unsettled_subagents(object(), "c") == []

    class _Broken:
        def unsettled_for(self, conv_id: str) -> Any:
            raise RuntimeError("boom")

    assert unsettled_subagents(_Broken(), "c") == []
    assert unsettled_subagents(_Bridge(["x", "y"]), "c") == ["x", "y"]


# ── the turn ──


@pytest.mark.asyncio
async def test_closing_round_is_reopened_while_a_subagent_runs() -> None:
    h = _Harness()
    await h.setup()
    bridge = _Bridge([_SA])

    async def _during(n: int) -> None:
        # The model "waits": by the time it is asked again the sub-agent is done.
        if n == 3:
            bridge.running.clear()

    llm = _AnswersAfterToolsLLM(tool_rounds=1, on_request=_during)
    await _run(h, llm, bridge)

    # request 1 = the tool call, request 2 would have closed the turn; it was
    # reopened once (request 3) with the reminder
    assert len(llm.sent_wires) == 3
    assert not _reminder_rows(llm.sent_wires[1])
    rows = _reminder_rows(llm.sent_wires[2])
    assert len(rows) == 1 and _SA in str(rows[0]["content"])
    # the round's own text is kept, so the model sees what it had just written
    assert any(
        m.get("role") == "assistant" and "answer 2" in str(m.get("content"))
        for m in llm.sent_wires[2]
    )
    # the internal marker never reaches the payload
    assert all(MID_TURN_USER_META_KEY not in m for w in llm.sent_wires for m in w)


@pytest.mark.asyncio
async def test_reminder_is_bounded_then_the_turn_closes() -> None:
    h = _Harness()
    await h.setup()
    bridge = _Bridge([_SA])  # never settles
    llm = _AnswersAfterToolsLLM(tool_rounds=1)
    await _run(h, llm, bridge)
    # tool call + the closing answer + MAX reminded answers, then it may close
    assert len(llm.sent_wires) == 2 + MAX_UNSETTLED_REMINDERS
    assert len(_reminder_rows(llm.sent_wires[-1])) == MAX_UNSETTLED_REMINDERS


@pytest.mark.asyncio
async def test_no_reminder_without_running_subagents() -> None:
    h = _Harness()
    await h.setup()
    bridge = _Bridge([])
    llm = _AnswersAfterToolsLLM(tool_rounds=1)
    await _run(h, llm, bridge)
    assert len(llm.sent_wires) == 2  # tool call + answer, nothing reopened
    assert bridge.lookups >= 1


@pytest.mark.asyncio
async def test_no_bridge_means_no_reminder() -> None:
    h = _Harness()
    await h.setup()
    llm = _AnswersAfterToolsLLM(tool_rounds=1)
    uc = h.use_case(llm)
    uc._sub_agent_bridge = None
    await h.run(uc)
    assert len(llm.sent_wires) == 2


@pytest.mark.asyncio
async def test_tool_rounds_do_not_trigger_the_reminder() -> None:
    """A round that calls a tool is not closing; only the closing round asks."""
    h = _Harness()
    await h.setup()
    bridge = _Bridge([_SA])

    async def _during(n: int) -> None:
        if n == 4:
            bridge.running.clear()

    llm = _AnswersAfterToolsLLM(tool_rounds=2, on_request=_during)
    await _run(h, llm, bridge)
    # requests 1-2 call tools (never a reminder); request 3 closes -> reminder
    # -> request 4
    assert not any(_reminder_rows(w) for w in llm.sent_wires[:3])
    assert len(_reminder_rows(llm.sent_wires[3])) == 1
    assert len(llm.sent_wires) == 4


@pytest.mark.asyncio
async def test_reminder_does_not_swallow_a_pending_notice() -> None:
    """Reminder first (sub-agent still running), notice fold still works after."""
    h = _Harness()
    await h.setup()
    bridge = _Bridge([_SA])

    async def _during(n: int) -> None:
        if n == 3:  # the sub-agent finishes while the model is answering again
            bridge.running.clear()
            await h.land_notice()

    llm = _AnswersAfterToolsLLM(tool_rounds=1, on_request=_during)
    await _run(h, llm, bridge)

    # request 2 closes -> reminder; request 3 closes -> notice fold; request 4 sees both
    last = llm.sent_wires[-1]
    assert len(_reminder_rows(last)) == 1
    assert any("double-click chord" in str(m.get("content")) for m in last)
    assert h.coord.snapshot(h.tab.id).pending_keys == ()


@pytest.mark.asyncio
async def test_user_stop_is_never_turned_into_a_reminder() -> None:
    """A Stop must end the turn, not be answered with "please wait".

    The kernel checks the abort flag BEFORE it asks ``on_round_end`` whether to
    reopen, so a Stop never even reaches the reminder (the sub-agent lookup is
    not made). The ``handle.is_set()`` guard in ``_on_round_end`` is only a
    second line of defence for a Stop that lands between those two points.
    """
    h = _Harness()
    await h.setup()
    bridge = _Bridge([_SA])  # would remind forever if Stop were ignored
    llm = _AnswersAfterToolsLLM(tool_rounds=1)
    uc = h.use_case(llm)
    uc._sub_agent_bridge = bridge

    async def _stop_while_answering(n: int) -> None:
        if n == 2:
            uc._abort_registry.abort(h.tab.id)

    llm._on_request = _stop_while_answering
    await h.run(uc)
    assert not any(_reminder_rows(w) for w in llm.sent_wires)
    assert len(llm.sent_wires) == 2
    assert bridge.lookups == 0  # the reminder logic was never consulted
