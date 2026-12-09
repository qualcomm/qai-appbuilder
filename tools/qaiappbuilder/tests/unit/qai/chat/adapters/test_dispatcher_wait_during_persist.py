# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A ``wait`` that lands while the notice row is being written must win.

The dispatcher checked "already delivered by wait" once, before persisting the
SYSTEM_NOTICE row. A ``sub_agent(wait)`` returning in the few milliseconds the
write takes then slipped past, and the same result reached the agent a second
time through the notice. The check is repeated right before notifying.
"""

from __future__ import annotations

from typing import Any

import pytest

from qai.chat.adapters.background_job_dispatcher import BackgroundJobDispatcher
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.ids import UlidGenerator

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

KEY = "subagent:SA1:done"


class _Coordinator:
    def __init__(self) -> None:
        self.notified: list[str] = []
        self.futures: list[str] = []

    async def notify(self, *, tab_id: Any, conversation_id: Any, dedup_key: str, model_hint: Any) -> None:
        self.notified.append(dedup_key)

    def register_pending_future(self, **kw: Any) -> None:
        self.futures.append(kw["dedup_key"])


class _Conv:
    messages: tuple = ()


class _Conversations:
    async def get(self, cid: Any) -> Any:
        return _Conv()


class _Bus:
    async def publish(self, event: Any) -> None:
        return None


def _make(*, wait_lands_during_write: bool):
    coord = _Coordinator()
    writes: list[Any] = []
    holder: dict[str, BackgroundJobDispatcher] = {}

    class _D(BackgroundJobDispatcher):
        async def _submit_notice_write(self, *, conversation_id: Any, message: Any):  # type: ignore[override]
            writes.append(message)

            async def _ack() -> None:
                if wait_lands_during_write:
                    holder["d"].mark_delivered(KEY)  # the wait tool returning

            return _ack()

    d = _D(
        bus=_Bus(), conversations=_Conversations(), coordinator=coord, ids=UlidGenerator(),  # type: ignore[arg-type]
    )
    holder["d"] = d
    return d, coord, writes


async def _dispatch(d: BackgroundJobDispatcher) -> None:
    await d._dispatch(  # noqa: SLF001
        tab_id=TabId.of("tab-1"), conversation_id=ConversationId.of("conv-1"),
        dedup_key=KEY, kind="subagent_completion", source_id="SA1",
        content_text="done", model_hint=None,
    )


async def test_a_wait_returning_during_the_write_stops_the_notify() -> None:
    d, coord, writes = _make(wait_lands_during_write=True)
    await _dispatch(d)
    assert coord.notified == []
    assert len(writes) == 1  # the row (the UI card) is still written


async def test_without_a_wait_the_notify_goes_out() -> None:
    d, coord, _ = _make(wait_lands_during_write=False)
    await _dispatch(d)
    assert coord.notified == [KEY]


async def test_a_wait_before_the_event_still_skips_everything() -> None:
    d, coord, writes = _make(wait_lands_during_write=False)
    d.mark_delivered(KEY)
    await _dispatch(d)
    assert coord.notified == [] and writes == []
