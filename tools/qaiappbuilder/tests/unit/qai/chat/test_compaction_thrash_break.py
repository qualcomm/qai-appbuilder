# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A turn that keeps overflowing its window is stopped, with a notice.

Field case: one SDK turn was compacted 120 times mid-turn and ran for hours
until the API quota was gone; no guard fired because each round's tool batch
differed. Once the turn has been compacted ``_COMPACTION_THRASH_LIMIT`` times,
the next tool round ends it with a visible notice and a WARNING.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator

import pytest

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
from qai.chat.application.use_cases import streaming as streaming_mod
from qai.chat.domain.content import MessageContent
from qai.chat.domain.ids import TabId
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.tab import ConversationTab
from qai.platform.logging import configure_logging
from tests.unit.qai.chat.fakes import (
    FakeClock,
    FakeConversationRepository,
    FakeIdGenerator,
    FakeStreamAbortRegistry,
    FakeTabSessionStore,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

MAX_ROUNDS = 8


class _AlwaysAnotherToolLLM:
    """Every round calls a tool with NEW arguments (the no-progress guard never fires)."""

    def __init__(self) -> None:
        self.calls = 0

    def stream(self, request: LLMStreamRequest) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        return self._iter(self.calls)

    async def _iter(self, n: int) -> AsyncIterator[StreamFrame]:
        yield StreamFrame.tool_call(
            frame_id=f"tc-{n}", sequence=0, tool_name="grep",
            arguments={"pattern": f"p{n}", "path": "fw.txt"},
        )
        yield StreamFrame.end(frame_id=f"e-{n}", sequence=1, usage={"prompt_tokens": 100})


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="found")

    def schemas(self) -> tuple[dict, ...]:
        return ()


@pytest.fixture
def log_stream():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json")
    yield stream
    configure_logging(stream=io.StringIO())


def _events(stream: io.StringIO, name: str) -> list[dict]:
    out = []
    for line in stream.getvalue().splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("event") == name:
            out.append(rec)
    return out


async def _run(llm: _AlwaysAnotherToolLLM, *, mid_turn_compactions: int) -> list[StreamFrame]:
    repo, tabs = FakeConversationRepository(), FakeTabSessionStore()
    clock, ids = FakeClock(), FakeIdGenerator()
    conv = await CreateConversationUseCase(
        conversations=repo, clock=clock, ids=ids,
    ).execute(CreateConversationInput(title="t"))
    tab = ConversationTab.open(tab_id=TabId("tab-1"), conversation_id=conv.id, now=clock.now())
    await tabs.save(tab)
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
        max_followup_rounds=MAX_ROUNDS,
    )
    # Stand-in for a turn that has already been compacted N times mid-turn.
    uc._compaction_engine.get_consecutive_mid_turn_compacts = (  # noqa: SLF001
        lambda key: mid_turn_compactions
    )
    agen = await uc.execute(
        StreamChatInput(
            tab_id=tab.id,
            conversation_id=conv.id,
            user_message=MessageContent(text="investigate"),
            model_hint="claude-sonnet-4",
        )
    )
    return [f async for f in agen]


def _text(frames: list[StreamFrame]) -> str:
    return "".join(
        str(f.payload.get("text") or "") for f in frames if f.frame_type.value == "chunk"
    )


async def test_thrashing_turn_is_stopped_with_a_notice(log_stream) -> None:
    llm = _AlwaysAnotherToolLLM()
    limit = streaming_mod._COMPACTION_THRASH_LIMIT  # noqa: SLF001
    frames = await _run(llm, mid_turn_compactions=limit)
    assert llm.calls < MAX_ROUNDS  # stopped early, not at the round cap
    assert f"已反复压缩 {limit} 次" in _text(frames)
    (warn,) = _events(log_stream, "chat.followup_compaction_thrash_break")
    assert warn["level"] == "WARNING"
    assert warn["mid_turn_compactions"] == limit


async def test_below_the_limit_the_turn_runs_on(log_stream) -> None:
    llm = _AlwaysAnotherToolLLM()
    limit = streaming_mod._COMPACTION_THRASH_LIMIT  # noqa: SLF001
    frames = await _run(llm, mid_turn_compactions=limit - 1)
    assert llm.calls >= MAX_ROUNDS
    assert "已反复压缩" not in _text(frames)
    assert not _events(log_stream, "chat.followup_compaction_thrash_break")
