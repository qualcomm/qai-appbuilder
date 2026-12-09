# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Repro: a mid-turn todowrite snapshot must not leak into the history wire."""

from __future__ import annotations

import datetime

import pytest
from tests.unit.qai.chat.test_history_image_replay import (
    _build_uc,
    _make_conv,
    _request,
    _user,
)

from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import MessageId
from qai.chat.domain.message import Message

pytestmark = [pytest.mark.unit]


def _todowrite_tail() -> Message:
    # What _persist_todowrite_snapshot_if_needed saves BEFORE the tool result
    # arrives: assistant tool message whose call has no ``output`` yet.
    return Message(
        id=MessageId("a-tail"),
        role=MessageRole.ASSISTANT,
        content=MessageContent(text="[tool_calls]"),
        created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        tool_calls=({"id": "c1", "tool": "todowrite", "args": {"todos": []}, "status": "done"},),
    )


@pytest.mark.asyncio
async def test_inflight_todowrite_tail_is_not_replayed_as_history(caplog) -> None:
    conv = await _make_conv([_user(1, "build minesweeper"), _todowrite_tail()])
    uc = _build_uc(None)
    wire = uc._build_base_wire_messages(
        conv=conv,
        request=_request(conv, "build minesweeper"),
        compressed_history=None,
    )
    # Only the current user turn; no empty assistant row, no duplicated user.
    assert [m["role"] for m in wire] == ["user"]
    assert wire[0]["content"] == "build minesweeper"
