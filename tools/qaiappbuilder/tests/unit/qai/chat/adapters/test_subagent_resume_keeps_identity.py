# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A resumed sub-agent keeps its id; its second run is not mistaken for the first.

Field bug: ``resume`` handed the model (and the UI) a NEW handle id, but the run
wrote its session, events and card under the ORIGINAL session id. The handle had
no session row, so every poll of it answered 404, the card ended up marked as
failed although the run succeeded, and the 404s came back on every restart.

Now a resume's handle IS the session id. That makes the two runs of one
sub-agent share an id, so three things must still tell them apart:

* the completion notice key (``subagent:<id>:done``) - the second run needs its
  own, or it is dropped as a repeat of the first's already delivered notice;
* ``wait`` / ``wait_any`` - the session row keeps the previous run's terminal
  status until the resumed run saves its first round, which is not "settled";
* "is it running?" - answered by the run (job), not by the id.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters import sub_agent_tool_handler as mod
from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.adapters.sub_agent_tool_handler import SubAgentToolHandler
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import ConversationId, MessageId, SubAgentSessionId
from qai.chat.domain.message import Message
from qai.chat.domain.sub_agent_session import SubAgentSessionStatus
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

CONV = "conv-1"
T0 = datetime(2026, 12, 9, tzinfo=UTC)


class _Handler:
    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def iter_events(self, request: Any, **kwargs: Any):
        kwargs["on_running_persisted"]()
        await self.release.wait()
        yield {"type": "subagent_done", "result": "ok"}


def _bridge(known: set[str] | None = None):
    h = _Handler()

    async def exists(sid: str) -> bool:
        return known is None or sid in known

    b = SubAgentBridge(
        async_job_manager=AsyncJobManager(max_running=8),
        agent_tool_handler_factory=lambda: h,
        session_exists=exists,
    )
    return b, h


async def _spawn(b: SubAgentBridge, prompt: str, *, resume: str | None = None):
    extra = {"resume_session_id": SimpleNamespace(value=resume)} if resume else None
    return await b.spawn(
        conv_id=CONV, parent_depth=0, parent_agent_type=None,
        spawn_request=SubAgentSpawnRequest(agent_type="general", prompt=prompt), extra=extra,
    )


async def _finish(b: SubAgentBridge, h: _Handler) -> None:
    h.release.set()
    await asyncio.gather(*list(b._tasks))  # noqa: SLF001
    h.release.clear()


# --- the handle ----------------------------------------------------------------


async def test_a_resume_hands_out_the_session_id_as_its_handle() -> None:
    b, h = _bridge()
    first = await _spawn(b, "build it")
    await _finish(b, h)
    again = await _spawn(b, "fix it", resume=first.subagent_id)
    assert again.subagent_id == first.subagent_id
    assert again.job_id != first.job_id
    await _finish(b, h)


async def test_an_unknown_session_id_falls_back_to_a_fresh_sub_agent() -> None:
    """The kernel runs a resume of a missing session as a NEW task; the handle must
    then be that new task's id, not the id that resolved to nothing."""
    b, h = _bridge(known=set())
    fresh = await _spawn(b, "fix it", resume="01NOSUCHSESSION00000000000")
    assert fresh.subagent_id != "01NOSUCHSESSION00000000000"
    await _finish(b, h)


# --- the notice key ------------------------------------------------------------


async def test_only_a_resumed_run_carries_a_key_suffix() -> None:
    b, h = _bridge()
    first = await _spawn(b, "build it")
    assert b.run_tag(first.subagent_id) == ""  # a first run keeps the plain key
    await _finish(b, h)
    again = await _spawn(b, "fix it", resume=first.subagent_id)
    tag = b.run_tag(again.subagent_id)
    assert tag.startswith(":") and again.job_id.startswith(tag[1:])
    await _finish(b, h)


async def test_a_second_resume_gets_a_different_key_than_the_first() -> None:
    b, h = _bridge()
    first = await _spawn(b, "build it")
    await _finish(b, h)
    r1 = await _spawn(b, "fix it", resume=first.subagent_id)
    t1 = b.run_tag(r1.subagent_id)
    await _finish(b, h)
    r2 = await _spawn(b, "fix it again", resume=first.subagent_id)
    t2 = b.run_tag(r2.subagent_id)
    assert t1 != t2 and t1 and t2
    await _finish(b, h)


async def test_a_fresh_run_after_nothing_has_no_tag() -> None:
    b, _ = _bridge()
    assert b.run_tag("never-registered") == ""


# --- wait ----------------------------------------------------------------------


def _session(sid: str, status: SubAgentSessionStatus, text: str) -> Any:
    return SimpleNamespace(
        id=SubAgentSessionId.of(sid), status=status, rounds=2, updated_at=T0,
        messages=[Message(id=MessageId.of(f"{sid}-m"), role=MessageRole.ASSISTANT,
                          content=MessageContent(text=text), created_at=T0)],
    )


class _Repo:
    def __init__(self, session: Any) -> None:
        self.session = session

    async def find_status(self, sid: Any) -> Any:
        return self.session

    async def list_statuses_by_root_conversation(self, root: Any) -> tuple[Any, ...]:
        return (self.session,)

    async def find(self, sid: Any) -> Any:
        return self.session


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch) -> None:
    monkeypatch.setattr(mod, "_WAIT_POLL_S", 0.001)


async def _resumed_but_row_still_shows_the_old_result():
    """The session row says DONE (previous run); its new run is still going."""
    b, h = _bridge()
    first = await _spawn(b, "build it")
    await _finish(b, h)
    again = await _spawn(b, "fix it", resume=first.subagent_id)
    repo = _Repo(_session(again.subagent_id, SubAgentSessionStatus.DONE, "OLD RESULT"))
    handler = SubAgentToolHandler(
        sub_agent_sessions=repo, async_job_manager=b._jobs._ajm, bridge=b,  # noqa: SLF001
    )
    return b, h, again, handler


async def test_wait_does_not_return_the_previous_runs_result() -> None:
    b, h, again, handler = await _resumed_but_row_still_shows_the_old_result()
    out = await handler._wait_loop(  # noqa: SLF001
        repo=handler._sub_agent_sessions, sa_id=again.subagent_id, job_id=again.job_id,  # noqa: SLF001
        timeout_s=0.05, settled=None,
    )
    assert out.startswith("settled=false")
    assert "OLD RESULT" not in out
    await _finish(b, h)


async def test_wait_any_does_not_return_the_previous_runs_result() -> None:
    b, h, again, handler = await _resumed_but_row_still_shows_the_old_result()
    out = await handler._wait_any_loop(  # noqa: SLF001
        repo=handler._sub_agent_sessions, conversation_id=ConversationId.of(CONV),  # noqa: SLF001
        timeout_s=0.05, first=None,
    )
    assert out.startswith("settled=false")
    assert "OLD RESULT" not in out
    await _finish(b, h)


async def test_once_the_resumed_run_settles_wait_returns_its_result() -> None:
    b, h, again, handler = await _resumed_but_row_still_shows_the_old_result()
    await _finish(b, h)  # the run completes: its job is terminal now
    handler._sub_agent_sessions.session = _session(  # noqa: SLF001
        again.subagent_id, SubAgentSessionStatus.DONE, "NEW RESULT",
    )
    out = await handler._wait_loop(  # noqa: SLF001
        repo=handler._sub_agent_sessions, sa_id=again.subagent_id, job_id=again.job_id,  # noqa: SLF001
        timeout_s=0.5, settled=None,
    )
    assert out.startswith("settled=true") and "NEW RESULT" in out


# --- the dispatcher and the wait tool agree on the key ---------------------------


async def test_the_dispatcher_appends_the_run_tag_to_the_notice_key() -> None:
    from qai.chat.adapters.background_job_dispatcher import BackgroundJobDispatcher
    from qai.chat.domain.events import SubAgentSessionTerminated
    from qai.chat.domain.ids import TabId
    from qai.platform.ids import UlidGenerator

    seen: list[str] = []

    class _D(BackgroundJobDispatcher):
        async def _dispatch(self, **kw: Any) -> None:  # type: ignore[override]
            seen.append(kw["dedup_key"])

    b, h = _bridge()
    first = await _spawn(b, "build it")
    await _finish(b, h)
    d = _D(
        bus=SimpleNamespace(), conversations=SimpleNamespace(), coordinator=SimpleNamespace(),
        ids=UlidGenerator(), subagent_run_tag=b.run_tag,  # type: ignore[arg-type]
    )

    def _ev() -> Any:
        return SimpleNamespace(event=SubAgentSessionTerminated(
            parent_tab_id=TabId.of("t"), parent_conversation_id=ConversationId.of(CONV),
            subagent_id=first.subagent_id, subagent_name="n", status="done",
            result_text="x", terminated_at=T0,
        ))

    await d._on_subagent_terminated(_ev())  # noqa: SLF001
    again = await _spawn(b, "fix it", resume=first.subagent_id)
    await d._on_subagent_terminated(_ev())  # noqa: SLF001
    plain, tagged = seen
    assert plain == f"subagent:{first.subagent_id}:done"
    assert tagged == f"subagent:{again.subagent_id}:done:{again.job_id[:12]}"
    await _finish(b, h)


async def test_wait_marks_the_same_key_the_dispatcher_will_check() -> None:
    marked: list[str] = []
    b, h = _bridge()
    first = await _spawn(b, "build it")
    await _finish(b, h)
    again = await _spawn(b, "fix it", resume=first.subagent_id)
    handler = SubAgentToolHandler(
        dispatcher=SimpleNamespace(mark_delivered=marked.append), bridge=b,
    )
    handler._suppress_dispatcher(again.subagent_id, "done")  # noqa: SLF001
    assert marked == [f"subagent:{again.subagent_id}:done:{again.job_id[:12]}"]
    await _finish(b, h)
