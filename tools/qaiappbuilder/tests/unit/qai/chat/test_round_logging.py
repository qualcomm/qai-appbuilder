# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``chat.round`` / ``chat.turn.end`` in a real multi-round turn.

Drives ``StreamChatUseCase`` through a scripted model that calls tools for N rounds and then
answers, and reads back what reached the log. The wiring matters more than the formatter: a
round the log skips is exactly the gap that made an 85-minute turn impossible to explain.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator

import pytest
from tests.unit.qai.chat.fakes import (
    FakeClock,
    FakeConversationRepository,
    FakeIdGenerator,
    FakeStreamAbortRegistry,
    FakeTabSessionStore,
)

from qai.chat.adapters.guardrail import InMemoryGuardrailController
from qai.chat.adapters.tool_result_truncator import AdaptiveToolResultTruncator
from qai.chat.application.ports import (
    LLMStreamRequest,
    ToolInvocationRequest,
    ToolInvocationResult,
)
from qai.chat.application.use_cases import (
    CreateConversationInput,
    CreateConversationUseCase,
    StreamChatInput,
    StreamChatUseCase,
)
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import TabId
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.tab import ConversationTab
from qai.platform.logging import configure_logging

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

USAGE = {"prompt_tokens": 1000, "completion_tokens": 10, "total_tokens": 1010}


class _Script:
    """Round n (1-based) asks for ``plan[n-1]`` tools, then a final answer."""

    def __init__(self, plan: list[list[str]], wire_model=None) -> None:
        self._plan = plan
        self.calls = 0
        self.wire_model = wire_model

    def stream(self, request: LLMStreamRequest) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        # what the real transports do: report the model that went out on the wire
        box = (request.extra or {}).get("__sent_model_out__")
        if isinstance(box, dict) and self.wire_model is not None:
            box["model"] = self.wire_model(self.calls)
        return self._iter(self.calls)

    async def _iter(self, n: int) -> AsyncIterator[StreamFrame]:
        if n <= len(self._plan):
            yield StreamFrame.chunk(frame_id=f"c-{n}", sequence=0, text=f"step {n}")
            for i, name in enumerate(self._plan[n - 1]):
                yield StreamFrame.tool_call(
                    frame_id=f"tc-{n}-{i}",
                    sequence=1 + i,
                    tool_name=name,
                    arguments={"path": f"f{n}{i}.txt"},
                )
            yield StreamFrame.end(
                frame_id=f"e-{n}", sequence=9, usage=dict(USAGE),
            )
        else:
            yield StreamFrame.chunk(frame_id=f"c-{n}", sequence=0, text="done")
            yield StreamFrame.end(frame_id=f"e-{n}", sequence=1, usage=dict(USAGE))


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="ok")

    def schemas(self) -> tuple[dict, ...]:
        return ()


@pytest.fixture
def log_stream():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="DEBUG")
    yield stream
    configure_logging(stream=io.StringIO())


def events(stream: io.StringIO, name: str) -> list[dict]:
    out = []
    for line in stream.getvalue().splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("event") == name:
            out.append(rec)
    return out


async def run_turn(plan: list[list[str]], wire_model=None) -> _Script:
    repo, tabs = FakeConversationRepository(), FakeTabSessionStore()
    clock, ids = FakeClock(), FakeIdGenerator()
    conv = await CreateConversationUseCase(
        conversations=repo, clock=clock, ids=ids
    ).execute(CreateConversationInput(title="t"))
    tab = ConversationTab.open(tab_id=TabId("tab-1"), conversation_id=conv.id, now=clock.now())
    await tabs.save(tab)
    llm = _Script(plan, wire_model)
    uc = StreamChatUseCase(
        conversations=repo,
        tabs=tabs,
        llm=llm,
        tools=_Tools(),
        abort_registry=FakeStreamAbortRegistry(),
        clock=clock,
        ids=ids,
        guardrail_factory=lambda: InMemoryGuardrailController(),
        tool_result_truncator=AdaptiveToolResultTruncator(),
        max_followup_rounds=len(plan) + 3,
    )
    agen = await uc.execute(
        StreamChatInput(
            tab_id=tab.id,
            conversation_id=conv.id,
            user_message=MessageContent(text="go"),
            model_hint="claude-sonnet-4",
        )
    )
    async for _ in agen:
        pass
    return llm


async def test_a_turn_without_tools_logs_one_round(log_stream) -> None:
    await run_turn([])
    (r,) = events(log_stream, "chat.round")
    assert r["round"] == 0 and r["tools"] == [] and r["finish"] == "stop"
    assert r["model"] == "claude-sonnet-4" and r["tab_id"] == "tab-1"


async def test_every_round_of_a_multi_round_turn_has_a_line(log_stream) -> None:
    plan = [["exec"], ["read", "read", "grep"], ["exec"]]  # 3 tool rounds, then the answer
    llm = await run_turn(plan)
    assert llm.calls == 4

    rounds = events(log_stream, "chat.round")
    assert [r["round"] for r in rounds] == [0, 1, 2, 3]  # none skipped, none repeated
    assert [r["tools"] for r in rounds] == [["exec"], ["read x2", "grep"], ["exec"], []]
    assert [r["tool_count"] for r in rounds] == [1, 3, 1, 0]
    assert [r["finish"] for r in rounds] == ["tool_calls", "tool_calls", "tool_calls", "stop"]
    assert all(r["duration_ms"] is not None and r["duration_ms"] >= 0 for r in rounds)
    assert len({r["conversation_id"] for r in rounds}) == 1


async def test_there_is_one_round_line_per_time_the_model_was_called(log_stream) -> None:
    # The turn-end ``rounds`` counts snapshot ids, which this fake wiring does not create
    # (it said 1 for a 3-round turn); the number that must always agree is how many times the
    # model was actually called.
    llm = await run_turn([["exec"], ["exec"]])
    rounds = events(log_stream, "chat.round")
    assert len(rounds) == llm.calls == 3
    (end,) = events(log_stream, "chat.turn.end")
    assert sum(r["tool_count"] for r in rounds) == end["tool_calls"]


async def test_the_turn_end_line_carries_the_token_totals(log_stream) -> None:
    await run_turn([["exec"]])
    (end,) = events(log_stream, "chat.turn.end")
    assert end["total_tokens"] and end["prompt_tokens"] and end["completion_tokens"]
    assert end["total_tokens"] >= end["completion_tokens"]
    for key in ("cache_read_tokens", "reasoning_tokens"):
        assert key in end  # present even when the provider reported none


async def test_each_round_names_the_model_it_was_actually_sent_to(log_stream) -> None:
    # round n goes out as "wire-n": the line must say so, not repeat the user's pick
    await run_turn([["exec"], ["read"]], wire_model=lambda n: f"wire-{n}")
    rounds = events(log_stream, "chat.round")
    assert [r["model"] for r in rounds] == ["wire-1", "wire-2", "wire-3"]
    assert {r["selected_model"] for r in rounds} == {"claude-sonnet-4"}


async def test_when_the_wire_model_is_the_pick_it_is_not_repeated(log_stream) -> None:
    await run_turn([["exec"]], wire_model=lambda n: "claude-sonnet-4")
    for r in events(log_stream, "chat.round"):
        assert r["model"] == "claude-sonnet-4" and "selected_model" not in r


async def test_without_a_report_the_round_falls_back_to_the_pick(log_stream) -> None:
    await run_turn([["exec"]])  # a transport that does not report back
    assert {r["model"] for r in events(log_stream, "chat.round")} == {"claude-sonnet-4"}


async def test_a_round_line_never_carries_token_numbers(log_stream) -> None:
    await run_turn([["exec"], ["read"]])
    for r in events(log_stream, "chat.round"):
        assert not [k for k in r if "token" in k], r
