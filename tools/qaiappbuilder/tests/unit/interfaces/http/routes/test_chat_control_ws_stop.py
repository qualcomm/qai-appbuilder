# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""The control-WS ``stop`` frame must mirror ``POST /api/chat/stop``.

In particular, when the stop actually aborted a run, the broadcaster has to be
told (``mark_aborted``) just like the REST route does, so attached viewers and
the running-sessions list see the stop at once.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from interfaces.http.routes.chat import _control_ws
from qai.chat.domain.ids import TabId


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)


class _FakeStopUseCase:
    def __init__(self, *, aborted: bool) -> None:
        self.aborted = aborted
        self.calls: list[Any] = []

    async def execute(self, inp: Any) -> Any:
        self.calls.append(inp)
        return SimpleNamespace(aborted=self.aborted, reason=inp.reason)


class _FakeBroadcaster:
    def __init__(self) -> None:
        self.marked: list[tuple[TabId, str]] = []

    def mark_aborted(self, tab_id: TabId, *, reason: str) -> None:
        self.marked.append((tab_id, reason))


def _container(*, aborted: bool) -> tuple[Any, _FakeStopUseCase, _FakeBroadcaster]:
    uc = _FakeStopUseCase(aborted=aborted)
    bc = _FakeBroadcaster()
    container = SimpleNamespace(
        chat=SimpleNamespace(stop_chat_use_case=uc, chat_stream_broadcaster=bc),
    )
    return container, uc, bc


async def test_stop_frame_marks_broadcaster_aborted_when_run_was_aborted() -> None:
    container, uc, bc = _container(aborted=True)
    ws = _FakeWebSocket()

    await _control_ws._handle_stop_frame(
        websocket=ws,  # type: ignore[arg-type]
        container=container,
        frame={"type": "stop", "tab_id": "tab-1", "reason": "user_requested"},
        client_msg_id="m1",
    )

    assert len(uc.calls) == 1
    assert bc.marked == [(TabId.of("tab-1"), "user_requested")]
    assert ws.sent[-1]["type"] == "ack"
    assert ws.sent[-1]["result"] == {"aborted": True, "reason": "user_requested"}


async def test_stop_frame_default_reason_is_forwarded_to_broadcaster() -> None:
    container, _uc, bc = _container(aborted=True)
    ws = _FakeWebSocket()

    await _control_ws._handle_stop_frame(
        websocket=ws,  # type: ignore[arg-type]
        container=container,
        frame={"type": "stop", "tab_id": "tab-2"},
        client_msg_id=None,
    )

    assert bc.marked == [(TabId.of("tab-2"), "user_requested")]


async def test_stop_frame_does_not_mark_when_nothing_was_running() -> None:
    container, uc, bc = _container(aborted=False)
    ws = _FakeWebSocket()

    await _control_ws._handle_stop_frame(
        websocket=ws,  # type: ignore[arg-type]
        container=container,
        frame={"type": "stop", "tab_id": "tab-3", "reason": "user_requested"},
        client_msg_id="m3",
    )

    assert len(uc.calls) == 1
    assert bc.marked == []
    assert ws.sent[-1]["result"]["aborted"] is False
