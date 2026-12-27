# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A background process the USER stopped is recorded but starts no follow-up turn.

Without this, pressing Stop immediately woke the agent to report the very process
the user had just ended - a new model call, possibly restarting the command.
"""

from __future__ import annotations

from typing import Any

import pytest

from qai.chat.adapters.background_job_dispatcher import BackgroundJobDispatcher
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.background_process.events import BackgroundProcessUpdated
from qai.platform.background_process.ports import Info, Time
from qai.platform.ids import UlidGenerator

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

CONV = "conv-1"


def _info(status: str, pid_id: str = "bgp_aaa") -> Info:
    return Info(
        id=pid_id, session_id=CONV, pid=123, command="python -m http.server", cwd="C:/w",
        description="server", ports=(), status=status, lifetime="session", ready=False,
        exit_code=1, signal=None, output="",
        time=Time(started=1, updated=2, ended=3), owner_agent_id="main",
    )


class _Coordinator:
    def __init__(self) -> None:
        self.notified: list[str] = []

    async def notify(
        self, *, tab_id: Any, conversation_id: Any, dedup_key: str, model_hint: Any
    ) -> None:
        self.notified.append(dedup_key)

    def register_pending_future(self, **kw: Any) -> None:
        return None


class _Conversations:
    async def get(self, cid: Any) -> Any:
        return type("C", (), {"messages": ()})()


class _Bus:
    async def publish(self, event: Any) -> None:
        return None


def _make() -> tuple[BackgroundJobDispatcher, _Coordinator, list[Any]]:
    coord = _Coordinator()
    writes: list[Any] = []

    class _D(BackgroundJobDispatcher):  # no __slots__: lets the test stub the two I/O seams
        async def _resolve_bgp_owner(self, session_id: str):  # type: ignore[override]
            return TabId.of("tab-1"), ConversationId(CONV)

        async def _submit_notice_write(self, *, conversation_id: Any, message: Any):  # type: ignore[override]
            writes.append(message)

            async def _ack() -> None:
                return None

            return _ack()

    d = _D(bus=_Bus(), conversations=_Conversations(), coordinator=coord, ids=UlidGenerator())  # type: ignore[arg-type]
    return d, coord, writes


async def _terminal(d: BackgroundJobDispatcher, info: Info) -> None:
    envelope = type("E", (), {"event": BackgroundProcessUpdated(info=info, scope="global")})()
    await d._on_bg_updated(envelope)


async def test_a_user_stop_is_recorded_but_wakes_nobody() -> None:
    d, coord, writes = _make()
    d.mark_user_stopped("bgp_aaa")

    await _terminal(d, _info("stopped"))

    assert coord.notified == []
    assert len(writes) == 1


async def test_a_process_nobody_stopped_still_wakes_the_agent() -> None:
    d, coord, _ = _make()

    await _terminal(d, _info("stopped"))

    assert coord.notified == ["bgp:bgp_aaa:stopped"]


async def test_a_process_that_had_already_exited_is_still_reported() -> None:
    d, coord, _ = _make()
    d.mark_user_stopped("bgp_aaa")  # Stop pressed just after it ended by itself

    await _terminal(d, _info("exited"))

    assert coord.notified == ["bgp:bgp_aaa:exited"]
