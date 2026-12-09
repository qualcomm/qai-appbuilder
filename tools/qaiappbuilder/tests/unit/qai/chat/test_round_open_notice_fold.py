# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Background (sub-agent) results reach the main agent at the NEXT round.

Regression for the "the sub-agent's test findings arrive only after the main
agent already wrote its final summary" bug. A completion notice used to be
folded in ONLY when a round ended with no tool calls, so a main agent that
kept calling tools never saw the sub-agent's result until it was done — it
could not act on it, and it re-summarised once the notice finally landed.

Pinned here:

* a notice that lands during a tool round is on the very next request;
* it is acknowledged (and chip-tracked) once, only after that request was
  built, and never re-delivered at round end;
* a mid-turn compaction rebuild keeps it (and a mid-turn user injection) on
  every later round;
* the context compressor treats such a row as part of the current turn, so
  the turn's real user prompt is still protected;
* the internal marker never reaches the payload handed to the LLM adapter.
"""

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import AsyncIterator
from typing import Any

import pytest
from tests.unit.qai.chat.fakes import (
    FakeClock,
    FakeConversationRepository,
    FakeIdGenerator,
    FakeStreamAbortRegistry,
    FakeTabSessionStore,
)

from qai.chat.adapters.agent_session_coordinator import AgentSessionCoordinator
from qai.chat.adapters.context_compressor import (
    ThreeLevelContextCompressor,
    _parse_turns,
    _split_system_prefix,
)
from qai.chat.adapters.guardrail import InMemoryGuardrailController
from qai.chat.adapters.injection_registry import InMemoryInjectionRegistry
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
from qai.chat.application.use_cases._single_agent_turn import (
    MID_TURN_USER_META_KEY,
    build_send_wire,
)
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import MessageId, TabId
from qai.chat.domain.message import (
    SYSTEM_NOTICE_META_DEDUP_KEY,
    SYSTEM_NOTICE_META_SOURCE_ID,
    Message,
)
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.tab import ConversationTab
from qai.chat.infrastructure.llm_stream import HttpOpenAICompatibleLLMStream

pytestmark = [pytest.mark.unit]

_NOTICE_KEY = "subagent:sa-1:done"
_NOTICE_TEXT = "Sub-agent sa-1 finished: the double-click chord also reveals a cell."
_NOTICE_PREFIX = "[System notification] "
_INJECT_TEXT = "also keep the board centred"


def _now() -> datetime.datetime:
    return datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


class _ScriptedLLM:
    """Tool call for ``tool_rounds`` rounds, then a final answer.

    ``on_request(n)`` runs BEFORE request ``n`` (1-based) is answered, so a
    test can land a notice / injection "during" a given tool round.
    """

    def __init__(self, *, tool_rounds: int, on_request=None, prompt_tokens: int = 100) -> None:
        self._tool_rounds = tool_rounds
        self._on_request = on_request
        self._prompt_tokens = prompt_tokens
        self.sent_wires: list[list[dict[str, Any]]] = []

    def stream(self, request: LLMStreamRequest) -> AsyncIterator[StreamFrame]:
        msgs = (request.extra or {}).get("messages")
        self.sent_wires.append([dict(m) for m in (msgs or [])])
        return self._iter(len(self.sent_wires))

    async def _iter(self, n: int) -> AsyncIterator[StreamFrame]:
        if self._on_request is not None:
            await self._on_request(n)
        usage = {"prompt_tokens": self._prompt_tokens, "completion_tokens": 10}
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
            yield StreamFrame.chunk(frame_id=f"c-{n}", sequence=0, text="done")
            yield StreamFrame.end(frame_id=f"e-{n}", sequence=1, usage=usage)


class _Tools:
    def __init__(self, output: str = "ok") -> None:
        self._output = output

    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result=self._output)

    def schemas(self) -> tuple[dict, ...]:
        return ()


class _NoticeStoreRepo(FakeConversationRepository):
    """Keeps dispatcher-written notice rows OUTSIDE the turn's in-memory conv.

    The plain fake stores the aggregate by reference, so a notice appended to
    it would land in the use case's own ``conv.messages`` and be wiped by the
    per-round "truncate tail + rebuild from frames" persist. Production writes
    the row to the DB through its own path (it is never in that list), so
    ``find`` here returns the stored conv plus the separately-held rows.
    """

    def __init__(self) -> None:
        super().__init__()
        self.notice_rows: list[Message] = []

    async def find(self, conversation_id: Any) -> Any:
        conv = await super().find(conversation_id)
        if conv is None or not self.notice_rows:
            return conv
        return dataclasses.replace(conv, messages=[*conv.messages, *self.notice_rows])


class _Harness:
    def __init__(self) -> None:
        self.repo = _NoticeStoreRepo()
        self.tabs = FakeTabSessionStore()
        self.clock = FakeClock()
        self.ids = FakeIdGenerator()
        self.streaming: set[str] = set()
        self.headless_runs = 0

        async def _headless(*_a: Any) -> frozenset[str]:
            self.headless_runs += 1
            return frozenset()

        self.coord = AgentSessionCoordinator(
            headless_runner=_headless,
            is_tab_streaming=lambda tab_id: tab_id.value in self.streaming,
        )
        self.injections = InMemoryInjectionRegistry()
        self.conv: Any = None
        self.tab: Any = None

    async def setup(self, *, history_pairs: int = 0) -> None:
        self.conv = await CreateConversationUseCase(
            conversations=self.repo,
            clock=self.clock,
            ids=self.ids,
        ).execute(CreateConversationInput(title="t"))
        for i in range(history_pairs):
            self.conv.append_message(
                Message(
                    id=MessageId(f"hu-{i}"),
                    role=MessageRole.USER,
                    content=MessageContent(text=f"old question {i} " + "q" * 400),
                    created_at=_now(),
                )
            )
            self.conv.append_message(
                Message(
                    id=MessageId(f"ha-{i}"),
                    role=MessageRole.ASSISTANT,
                    content=MessageContent(text=f"old answer {i} " + "a" * 400),
                    created_at=_now(),
                )
            )
        await self.repo.save(self.conv)
        self.tab = ConversationTab.open(
            tab_id=TabId("tab-1"),
            conversation_id=self.conv.id,
            now=self.clock.now(),
        )
        await self.tabs.save(self.tab)
        self.streaming.add(self.tab.id.value)

    async def land_notice(self) -> None:
        """What the dispatcher does: persist the SYSTEM_NOTICE row, then notify."""
        self.repo.notice_rows.append(
            Message(
                id=MessageId("notice-1"),
                role=MessageRole.SYSTEM_NOTICE,
                content=MessageContent(text=_NOTICE_TEXT),
                created_at=_now(),
                meta={
                    SYSTEM_NOTICE_META_DEDUP_KEY: _NOTICE_KEY,
                    SYSTEM_NOTICE_META_SOURCE_ID: "sa-1",
                },
            )
        )
        await self.coord.notify(
            tab_id=self.tab.id,
            conversation_id=self.conv.id,
            dedup_key=_NOTICE_KEY,
        )

    def use_case(self, llm: Any, *, tools: Any = None, compressor: Any = None) -> StreamChatUseCase:
        return StreamChatUseCase(
            conversations=self.repo,
            tabs=self.tabs,
            llm=llm,
            tools=tools or _Tools(),
            abort_registry=FakeStreamAbortRegistry(),
            clock=self.clock,
            ids=self.ids,
            guardrail_factory=InMemoryGuardrailController,
            tool_result_truncator=AdaptiveToolResultTruncator(),
            max_followup_rounds=12,
            context_compressor=compressor,
            agent_session_coordinator=self.coord,
            injection_registry=self.injections,
        )

    async def run(self, uc: StreamChatUseCase, text: str = "build minesweeper, test it") -> None:
        agen = await uc.execute(
            StreamChatInput(
                tab_id=self.tab.id,
                conversation_id=self.conv.id,
                user_message=MessageContent(text=text),
                model_hint="claude-sonnet-4",
            )
        )
        async for _ in agen:
            pass


def _notice_rows(wire: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        m for m in wire if m.get("role") == "user" and _NOTICE_TEXT in str(m.get("content") or "")
    ]


def _has_text(wire: list[dict[str, Any]], text: str) -> bool:
    return any(m.get("role") == "user" and text in str(m.get("content") or "") for m in wire)


@pytest.mark.asyncio
async def test_notice_landing_during_a_tool_round_is_on_the_next_request() -> None:
    """THE REGRESSION: the result reaches the model while it is still working."""
    h = _Harness()
    await h.setup()

    async def _during(n: int) -> None:
        if n == 1:  # the sub-agent finishes while round 1's tool runs
            await h.land_notice()

    llm = _ScriptedLLM(tool_rounds=4, on_request=_during)
    await h.run(h.use_case(llm))

    # Request 1 was sent before the notice existed; request 2 is the first
    # one opened after it landed — it MUST carry the notice, long before the
    # model stops calling tools (request 5).
    assert not _notice_rows(llm.sent_wires[0])
    assert len(_notice_rows(llm.sent_wires[1])) == 1
    # Every later round keeps it (the growing wire), exactly once.
    for wire in llm.sent_wires[1:]:
        assert len(_notice_rows(wire)) == 1
    # The folded row is the envelope the history rebuild uses too.
    row = _notice_rows(llm.sent_wires[1])[0]
    assert str(row["content"]).startswith(_NOTICE_PREFIX)


@pytest.mark.asyncio
async def test_notice_is_acked_once_and_not_redelivered_at_round_end() -> None:
    h = _Harness()
    await h.setup()

    async def _during(n: int) -> None:
        if n == 1:
            await h.land_notice()

    llm = _ScriptedLLM(tool_rounds=3, on_request=_during)
    await h.run(h.use_case(llm))

    # Acked by the round that carried it: nothing left for the headless drain.
    assert h.coord.snapshot(h.tab.id).pending_keys == ()
    assert h.headless_runs == 0
    # No extra "reopen for the notice" round: 3 tool rounds + 1 final answer.
    assert len(llm.sent_wires) == 4
    # The finalised answer carries the chip data for exactly that notice.
    conv = await h.repo.get(h.conv.id)
    final = [m for m in conv.messages if m.role is MessageRole.ASSISTANT][-1]
    assert (final.meta or {}).get("integrated_notice_ids") == [_NOTICE_KEY]


@pytest.mark.asyncio
async def test_notice_stays_pending_when_the_request_build_fails() -> None:
    """ACK only after the request exists: a failure keeps the notice pending.

    The turn's own fold must NOT ack (and must not chip-track) a notice whose
    request never got built; the key is left for the coordinator, whose
    post-turn headless drain is what delivers it (and acks it) instead.
    """
    h = _Harness()
    await h.setup()
    turn_acks: list[str] = []
    real = h.coord

    class _AckSpy:
        """The real coordinator, with the use case's ``ack`` calls recorded."""

        def __getattr__(self, name: str) -> Any:
            return getattr(real, name)

        def ack(self, *, tab_id: Any, dedup_key: str) -> None:
            turn_acks.append(dedup_key)
            real.ack(tab_id=tab_id, dedup_key=dedup_key)

    h.coord = _AckSpy()  # type: ignore[assignment]

    async def _during(n: int) -> None:
        if n == 1:
            await h.land_notice()

    llm = _ScriptedLLM(tool_rounds=2, on_request=_during)
    uc = h.use_case(llm)
    real_build = uc._build_llm_request
    calls = {"n": 0}

    async def _flaky_build(**kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:  # round 1's request: the first carrying the notice
            raise RuntimeError("boom")
        return await real_build(**kwargs)

    uc._build_llm_request = _flaky_build  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await h.run(uc)
    # The failing turn acked nothing and chip-tracked nothing; the notice was
    # left for the coordinator's headless drain (which acks it itself).
    assert turn_acks == []
    assert h.headless_runs == 1


@pytest.mark.asyncio
async def test_round_end_fold_still_covers_a_notice_landing_in_the_final_round() -> None:
    """The closing round's notice still reopens one round (existing seam)."""
    h = _Harness()
    await h.setup()

    async def _during(n: int) -> None:
        if n == 3:  # lands while the model writes its final answer
            await h.land_notice()

    llm = _ScriptedLLM(tool_rounds=2, on_request=_during)
    await h.run(h.use_case(llm))

    assert h.coord.snapshot(h.tab.id).pending_keys == ()
    assert len(_notice_rows(llm.sent_wires[-1])) == 1
    # Folded once on the retry wire — not again by the reopened round's open.
    assert len(llm.sent_wires) == 4


class _DropOldestUserTurnCompressor:
    """Production-shaped fake: keep only the LAST turn (by the real parser).

    Uses the production ``_parse_turns`` so the test pins how a mid-turn row
    is classified, then drops every turn but the current one.
    """

    async def compress(self, messages: list[dict[str, Any]], **_kw: Any) -> list[dict[str, Any]]:
        system, body = _split_system_prefix(messages)
        turns = _parse_turns(body)
        return [dict(m) for m in system] + [dict(m) for m in (turns[-1] if turns else [])]


@pytest.mark.asyncio
async def test_compaction_rebuild_keeps_notice_injection_and_real_prompt() -> None:
    """Rows living only on the wire survive a mid-turn compaction rebuild.

    Round 4 triggers compaction (``round_no % 4 == 0`` + measured size over
    the gate). The notice and the injection landed before it; both must be on
    every request from then on, and the compacted head must still hold the
    turn's real user prompt (the compressor must not mistake either row for
    the start of the current turn).
    """
    h = _Harness()
    await h.setup(history_pairs=3)

    async def _during(n: int) -> None:
        if n == 1:
            await h.land_notice()
        if n == 2:
            h.injections.inject(h.tab.id, _INJECT_TEXT)

    llm = _ScriptedLLM(tool_rounds=6, on_request=_during, prompt_tokens=190_000)
    uc = h.use_case(llm, tools=_Tools("R" * 2000), compressor=_DropOldestUserTurnCompressor())
    await h.run(uc, text="REAL PROMPT: build minesweeper and test it")

    ckpt = uc._compaction_checkpoints.get(uc._conv_key(h.conv))
    assert ckpt is not None and ckpt.anchor_index > 0, "mid-turn compaction did not fire"
    head = ckpt.compacted_wire
    assert _has_text(head, "REAL PROMPT"), "real user prompt was dropped by compaction"
    assert not _has_text(head, "old question 0"), "old history was not compacted"

    # Every request after the notice / injection landed keeps them, once.
    for wire in llm.sent_wires[2:]:
        assert len(_notice_rows(wire)) == 1
        assert sum(_INJECT_TEXT in str(m.get("content") or "") for m in wire) == 1
        assert _has_text(wire, "REAL PROMPT")


def test_compressor_keeps_real_prompt_in_current_turn() -> None:
    """``_parse_turns``: a marked row continues the turn, an unmarked one starts one."""
    body = [
        {"role": "user", "content": "old"},
        {"role": "assistant", "content": "a"},
        {"role": "user", "content": "REAL PROMPT"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "r"},
        {"role": "user", "content": _NOTICE_PREFIX + "x", MID_TURN_USER_META_KEY: True},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2"}]},
        {"role": "tool", "tool_call_id": "c2", "content": "r"},
    ]
    turns = _parse_turns(body)
    assert len(turns) == 2
    assert turns[-1][0]["content"] == "REAL PROMPT"
    assert len(turns[-1]) == 6


@pytest.mark.asyncio
async def test_fold_of_current_turn_keeps_mid_turn_rows_verbatim() -> None:
    """Phase-3 fold never clips a notice / injection into the progress block."""
    compressor = ThreeLevelContextCompressor()
    big = "x" * 6000
    notice = {
        "role": "user",
        "content": _NOTICE_PREFIX + _NOTICE_TEXT,
        MID_TURN_USER_META_KEY: True,
    }
    turn: list[dict[str, Any]] = [{"role": "user", "content": "REAL PROMPT"}]
    for i in range(6):
        turn.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"c{i}",
                        "type": "function",
                        "function": {"name": "grep", "arguments": "{}"},
                    },
                ],
            }
        )
        turn.append({"role": "tool", "tool_call_id": f"c{i}", "content": big})
        if i == 1:
            turn.append(notice)
    folded = compressor._fold_current_turn(turn, budget_tokens=3000, tok_per_byte=0.25)
    assert folded[0]["content"].startswith("REAL PROMPT")
    rows = [m for m in folded if m.get(MID_TURN_USER_META_KEY) is True]
    assert rows == [notice], "notice must survive the fold verbatim"
    assert folded[1] is notice, "notice sits right after the folded head"


def test_marker_never_reaches_the_send_wire() -> None:
    wire = [
        {"role": "user", "content": "REAL PROMPT"},
        {"role": "user", "content": _NOTICE_PREFIX + "x", MID_TURN_USER_META_KEY: True},
    ]
    sent = build_send_wire(wire)
    assert all(MID_TURN_USER_META_KEY not in m for m in sent)
    # The growing wire itself is untouched (the marker is still needed there).
    assert wire[1][MID_TURN_USER_META_KEY] is True


def test_cloud_adapter_never_forwards_the_marker() -> None:
    """Belt-and-braces: even a caller that skips ``build_send_wire`` is safe."""
    stream = HttpOpenAICompatibleLLMStream(
        base_url="https://x/v1",
        api_key="k",
        model="m",
        ids=None,
    )
    payload = stream._build_payload(
        LLMStreamRequest(
            conversation_id="c",
            tab_id="t",
            prompt=MessageContent(text="hi"),
            history=(),
            model_hint=None,
            extra={
                "messages": [
                    {"role": "user", "content": "REAL PROMPT"},
                    {
                        "role": "user",
                        "content": _NOTICE_PREFIX + "x",
                        MID_TURN_USER_META_KEY: True,
                    },
                ],
            },
        )
    )
    assert [m["content"] for m in payload["messages"]][-2:] == [
        "REAL PROMPT",
        _NOTICE_PREFIX + "x",
    ]
    assert all(MID_TURN_USER_META_KEY not in m for m in payload["messages"])


@pytest.mark.asyncio
async def test_marker_is_absent_from_every_request_payload() -> None:
    h = _Harness()
    await h.setup()

    async def _during(n: int) -> None:
        if n == 1:
            await h.land_notice()
            h.injections.inject(h.tab.id, _INJECT_TEXT)

    llm = _ScriptedLLM(tool_rounds=3, on_request=_during)
    await h.run(h.use_case(llm))
    assert any(_notice_rows(w) for w in llm.sent_wires)
    for wire in llm.sent_wires:
        for m in wire:
            assert MID_TURN_USER_META_KEY not in m
