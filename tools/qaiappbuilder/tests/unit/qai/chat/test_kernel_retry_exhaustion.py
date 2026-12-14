# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``SingleAgentTurnKernel`` always ends on round-cap exhaustion.

When the LAST allowed round is consumed by an ``on_round_end`` retry
(empty completion / length truncation) the ``for`` loop used to run out
without yielding any terminal event, so the turn ended with no cap notice and
no ``followup_rounds_exhausted`` END.  The kernel now yields exactly one
:class:`KernelMaxRoundsReached` in that case, and still yields exactly one on
the ordinary "tool calls on every round" exhaustion.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from qai.chat.application.use_cases._single_agent_turn import (
    KernelFinished,
    KernelMaxRoundsReached,
    RoundEndDecision,
    SingleAgentTurnKernel,
    ToolExecutionItem,
)
from qai.chat.domain.stream_frame import StreamFrame


def _round_stream(text: str, *, tool_call: bool = False) -> AsyncIterator[StreamFrame]:
    async def _gen() -> AsyncIterator[StreamFrame]:
        seq = 0
        if text:
            yield StreamFrame.chunk(frame_id=f"c{seq}", sequence=seq, text=text)
            seq += 1
        if tool_call:
            yield StreamFrame.tool_call(
                frame_id=f"t{seq}",
                sequence=seq,
                tool_name="read",
                arguments={"path": "a"},
                tool_call_id=f"call_{seq}",
            )
            seq += 1
        yield StreamFrame.end(frame_id=f"e{seq}", sequence=seq, reason="completed")

    return _gen()


async def _executor(
    *, round_no: int, tool_metas: list[tuple[str, dict[str, Any], str]]
) -> AsyncIterator[ToolExecutionItem]:
    for name, args, cid in tool_metas:
        yield ToolExecutionItem(call_id=cid, tool_name=name, arguments=args, result_text="ok")


def _metas(
    tool_calls: list[dict[str, Any]], round_no: int
) -> list[tuple[str, dict[str, Any], str]]:
    return [(tc["tool_name"], tc.get("arguments") or {}, tc["tool_call_id"]) for tc in tool_calls]


def _run(
    *,
    max_rounds: int,
    open_round_stream: Any,
    on_round_end: Any = None,
) -> list[Any]:
    kernel = SingleAgentTurnKernel()

    async def collect() -> list[Any]:
        return [
            ev
            async for ev in kernel.run(
                wire_messages=[{"role": "user", "content": "go"}],
                open_round_stream=open_round_stream,
                tool_executor=_executor,
                build_tool_metas=_metas,
                max_rounds=max_rounds,
                on_round_end=on_round_end,
            )
        ]

    return asyncio.run(collect())


def _terminal(events: list[Any]) -> list[Any]:
    return [e for e in events if isinstance(e, (KernelFinished, KernelMaxRoundsReached))]


def test_retry_consuming_last_round_yields_max_rounds_reached() -> None:
    opened: list[int] = []

    def open_round_stream(
        *, round_no: int, send_wire: list[dict[str, Any]]
    ) -> AsyncIterator[StreamFrame]:
        opened.append(round_no)
        return _round_stream(f"partial {round_no}")

    async def on_round_end(
        round_no: int, end_payload: Any, round_text: str, tool_calls: Any
    ) -> RoundEndDecision:
        return RoundEndDecision(retry=True, retry_wire=[{"role": "user", "content": "continue"}])

    events = _run(
        max_rounds=3,
        open_round_stream=open_round_stream,
        on_round_end=on_round_end,
    )
    assert opened == [1, 2, 3]
    terminal = _terminal(events)
    assert len(terminal) == 1
    ev = terminal[0]
    assert isinstance(ev, KernelMaxRoundsReached)
    assert ev.round_no == 3
    assert ev.max_rounds == 3
    assert ev.last_text == "partial 3"
    assert events[-1] is ev


def test_tool_calls_every_round_yields_exactly_one_max_rounds_reached() -> None:
    def open_round_stream(
        *, round_no: int, send_wire: list[dict[str, Any]]
    ) -> AsyncIterator[StreamFrame]:
        return _round_stream(f"step {round_no}", tool_call=True)

    events = _run(max_rounds=2, open_round_stream=open_round_stream)
    terminal = _terminal(events)
    assert len(terminal) == 1
    ev = terminal[0]
    assert isinstance(ev, KernelMaxRoundsReached)
    assert (ev.round_no, ev.max_rounds, ev.last_text) == (2, 2, "step 2")
    assert events[-1] is ev


def test_retry_then_finish_within_cap_yields_only_finished() -> None:
    async def on_round_end(
        round_no: int, end_payload: Any, round_text: str, tool_calls: Any
    ) -> RoundEndDecision:
        if round_no == 1:
            return RoundEndDecision(retry=True, retry_wire=[{"role": "user", "content": "again"}])
        return RoundEndDecision()

    def open_round_stream(
        *, round_no: int, send_wire: list[dict[str, Any]]
    ) -> AsyncIterator[StreamFrame]:
        return _round_stream("" if round_no == 1 else "done")

    events = _run(
        max_rounds=2,
        open_round_stream=open_round_stream,
        on_round_end=on_round_end,
    )
    terminal = _terminal(events)
    assert len(terminal) == 1
    assert isinstance(terminal[0], KernelFinished)
    assert terminal[0].final_text == "done"


def test_unlimited_rounds_never_yield_max_rounds_reached() -> None:
    async def on_round_end(
        round_no: int, end_payload: Any, round_text: str, tool_calls: Any
    ) -> RoundEndDecision:
        if round_no < 4:
            return RoundEndDecision(retry=True, retry_wire=[{"role": "user", "content": "again"}])
        return RoundEndDecision()

    def open_round_stream(
        *, round_no: int, send_wire: list[dict[str, Any]]
    ) -> AsyncIterator[StreamFrame]:
        return _round_stream(f"r{round_no}")

    events = _run(
        max_rounds=0,
        open_round_stream=open_round_stream,
        on_round_end=on_round_end,
    )
    terminal = _terminal(events)
    assert len(terminal) == 1
    assert isinstance(terminal[0], KernelFinished)
    assert terminal[0].round_no == 4
