# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Stop ends a parallel tool round even when one tool ignores the cancel.

After Stop the parallel round cancels its gather task and used to ``await`` it
with no bound, so a tool whose teardown swallowed CancelledError kept the round
(and the whole turn) from ever ending. The wait is now capped at
``_PARALLEL_CANCEL_GRACE_S``; the same bound applies to the per-call reaps in
``_tool_round_executor``.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from qai.chat.application.use_cases import _tool_round_executor, streaming


class _Handle:
    def __init__(self) -> None:
        self.aborted = False

    def is_set(self) -> bool:
        return self.aborted


class _StubbornStream:
    """A per-call stream whose ``aclose`` ignores cancellation until released."""

    def __init__(self, release: asyncio.Event) -> None:
        self._release = release

    def __aiter__(self) -> _StubbornStream:
        return self

    async def __anext__(self) -> Any:
        await asyncio.sleep(3600)
        raise StopAsyncIteration

    async def aclose(self) -> None:
        while True:
            try:
                await self._release.wait()
            except asyncio.CancelledError:
                continue
            else:
                return


class _EmptyStream:
    def __aiter__(self) -> _EmptyStream:
        return self

    async def __anext__(self) -> Any:
        raise StopAsyncIteration

    async def aclose(self) -> None:
        return None


def _fake_use_case(release: asyncio.Event) -> Any:
    def execute(*, tc_frame: Any, **_kw: Any) -> Any:
        if tc_frame.payload["tool_name"] == "stubborn":
            return _StubbornStream(release)
        return _EmptyStream()

    return SimpleNamespace(
        _tool_concurrency=None,
        _clock=SimpleNamespace(now=lambda: datetime.now(UTC)),
        _execute_tool_call_streaming=execute,
    )


def _tc(name: str, call_id: str) -> Any:
    return SimpleNamespace(payload={"tool_name": name, "tool_call_id": call_id})


async def test_stop_ends_parallel_round_when_a_tool_swallows_cancel(monkeypatch) -> None:
    monkeypatch.setattr(streaming, "_PARALLEL_CANCEL_GRACE_S", 0.2)
    warnings: list[str] = []
    monkeypatch.setattr(
        streaming._log, "warning", lambda event, **_kw: warnings.append(event), raising=False
    )
    release = asyncio.Event()
    handle = _Handle()
    outcome = streaming._FollowupRoundOutcome(seq=0)
    tool_results: list[dict[str, Any]] = []

    gen = streaming.StreamChatUseCase._dispatch_tool_calls_parallel_streaming(
        _fake_use_case(release),
        other_tc_frames=[_tc("stubborn", "c1"), _tc("quick", "c2")],
        tab=None,
        conv=None,
        guardrail=None,
        request=None,
        tool_results=tool_results,
        handle=handle,
        seq_start=0,
        outcome=outcome,
    )

    async def _drain() -> None:
        async for _ in gen:
            pass

    async def _stop_soon() -> None:
        await asyncio.sleep(0.1)
        handle.aborted = True

    stopper = asyncio.create_task(_stop_soon())
    started = time.monotonic()
    try:
        # Merge-loop poll (0.5 s) + grace (0.2 s) + slack. Before the fix this
        # never finished.
        await asyncio.wait_for(_drain(), timeout=5)
    finally:
        release.set()
        await stopper
        await asyncio.sleep(0.05)  # let the leaked stubborn task finish

    assert time.monotonic() - started < 3
    assert outcome.aborted is True
    assert tool_results == []
    assert "chat.parallel_tools_cancel_timeout" in warnings


async def test_round_executor_reap_is_bounded(monkeypatch) -> None:
    monkeypatch.setattr(_tool_round_executor, "_CANCEL_REAP_GRACE_S", 0.1)
    release = asyncio.Event()

    async def stubborn() -> None:
        while True:
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue
            else:
                return

    task = asyncio.ensure_future(stubborn())
    await asyncio.sleep(0)
    task.cancel()
    started = time.monotonic()
    await _tool_round_executor._reap_cancelled(task, tool="exec")
    assert time.monotonic() - started < 2
    release.set()
    await asyncio.wait_for(task, timeout=2)
