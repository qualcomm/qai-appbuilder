# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""A sub-agent hears back about the background processes IT started.

Before: a process's completion notice was written to the shared conversation and woke the main
agent, even when a sub-agent had started the process; the sub-agent itself got nothing although
``exec`` told it "the result will be delivered to you automatically".

Now the notice goes to the sub-agent's own mailbox (never the conversation, never the tab's
coordinator) and the sub-agent folds it into its next round. A finishing round is NOT held open
for a late notice or a live process (same as Claude Code): the ``[Backgrounded]`` receipt tells the
sub-agent to ``background_process wait`` when its answer depends on a job, and the run's mailbox
is closed and its processes stopped when it ends.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from qai.chat.adapters.agent_notice_inbox import AgentNoticeInbox, format_notice_batch
from qai.chat.adapters.agent_tool import AgentToolHandler
from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.sub_agent_abort_registry import InMemorySubAgentAbortRegistry
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.application.ports import ToolInvocationRequest, ToolInvocationResult
from qai.chat.domain.stream_frame import StreamFrame
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = pytest.mark.unit

USAGE = {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105}
PREFIX = "[System notification] "


# --------------------------------------------------------------------------- inbox
def test_inbox_is_fifo_per_agent_and_drain_empties_it() -> None:
    box = AgentNoticeInbox()
    assert box.post("a", dedup_key="k1", source_id="bgp1", text="one")
    assert box.post("a", dedup_key="k2", source_id="bgp2", text="two")
    assert box.post("b", dedup_key="k3", source_id="bgp3", text="other")
    assert box.has_pending("a")
    assert box.drain("a") == [("bgp1", "one"), ("bgp2", "two")]
    assert not box.has_pending("a")
    assert box.drain("a") == []
    assert box.drain("b") == [("bgp3", "other")]  # untouched by a's drain


def test_inbox_dedups_the_same_key_even_after_it_was_drained() -> None:
    box = AgentNoticeInbox()
    assert box.post("a", dedup_key="k", source_id="s", text="x")
    box.drain("a")
    assert not box.post("a", dedup_key="k", source_id="s", text="x")
    assert box.drain("a") == []


def test_inbox_is_bounded_and_ignores_empty() -> None:
    box = AgentNoticeInbox()
    assert not box.post("", dedup_key="k", source_id="s", text="x")
    assert not box.post("a", dedup_key="k", source_id="s", text="")
    for i in range(200):
        box.post("a", dedup_key=f"k{i}", source_id="s", text=str(i))
    drained = box.drain("a")
    assert len(drained) == 64 and drained[-1][1] == "199"


def test_inbox_discard_drops_everything() -> None:
    box = AgentNoticeInbox()
    box.post("a", dedup_key="k", source_id="s", text="x")
    assert box.discard("a") == 1 and not box.has_pending("a")


def test_batch_format_single_is_verbatim_and_many_get_a_header_per_source() -> None:
    assert format_notice_batch([("bgp1", "body")], prefix=PREFIX) == PREFIX + "body"
    many = format_notice_batch([("bgp1", "A out"), ("bgp2", "B out")], prefix=PREFIX)
    assert many.startswith(PREFIX + "2 background tasks have completed")
    assert "bgp1 \u2500\u2500\nA out" in many and "bgp2 \u2500\u2500\nB out" in many


# --------------------------------------------------------------------------- loop
class _Model:
    """Scripted per round; records every wire it was sent."""

    def __init__(self, script: list[str], on_round: Any = None) -> None:
        self.script = script  # per round: "tool" | "text"
        self.on_round = on_round
        self.calls = 0
        self.sent: list[list[dict]] = []

    def stream(self, request: Any) -> AsyncIterator[StreamFrame]:
        self.calls += 1
        return self._frames(self.calls, request)

    async def _frames(self, n: int, request: Any) -> AsyncIterator[StreamFrame]:
        self.sent.append(list((request.extra or {}).get("messages") or []))
        if self.on_round is not None:
            await self.on_round(n)
        kind = self.script[min(n, len(self.script)) - 1]
        if kind == "tool":
            yield StreamFrame.tool_call(
                frame_id=f"t{n}", sequence=0, tool_name="read", arguments={"path": "a"}
            )
        else:
            yield StreamFrame.chunk(frame_id=f"c{n}", sequence=0, text=f"answer {n}")
        yield StreamFrame.end(frame_id=f"e{n}", sequence=1, usage=dict(USAGE))


class _Tools:
    async def invoke(self, request: ToolInvocationRequest) -> ToolInvocationResult:
        return ToolInvocationResult(tool_name=request.tool_name, ok=True, result="ok")

    def schemas(self) -> tuple[dict, ...]:
        return ({"type": "function", "function": {"name": "read", "parameters": {}}},)


class _Sessions:
    def __init__(self) -> None:
        self.saved: dict[str, Any] = {}

    async def save(self, session: Any, *, conn: Any = None) -> None:
        self.saved[session.id.value] = session

    async def find(self, session_id: Any) -> Any:
        return self.saved.get(session_id.value)


class _Bus:
    async def publish(self, event: Any) -> None:
        return None


_HANDLERS: dict[int, AgentToolHandler] = {}


def _wire(model: _Model, *, inbox: AgentNoticeInbox | None):
    registry = InMemorySubAgentAbortRegistry()
    sessions = _Sessions()
    handler = AgentToolHandler(
        llm=model,  # type: ignore[arg-type]
        tool_executor=_Tools(),
        sub_agent_sessions=sessions,
        abort_registry=registry,
        event_bus=_Bus(),
    )
    handler._notice_inbox = inbox  # noqa: SLF001
    stopped: list[tuple[str, str]] = []

    async def _stop(conversation_id: str, subagent_id: str) -> list[str]:
        stopped.append((conversation_id, subagent_id))
        return []

    handler._stop_owned_processes = _stop  # noqa: SLF001
    bridge = SubAgentBridge(
        async_job_manager=AsyncJobManager(max_running=4),
        agent_tool_handler_factory=lambda: handler,
        subagent_abort_registry=registry,
    )
    _HANDLERS[id(bridge)] = handler
    return bridge, sessions, stopped


async def _run(bridge: SubAgentBridge, agent_type: str = "explore") -> str:
    handle = await bridge.spawn(
        conv_id="conv-1", parent_depth=0, parent_agent_type=None, tab_id="tab-1",
        spawn_request=SubAgentSpawnRequest(prompt="look into it", agent_type=agent_type),
    )
    for _ in range(300):
        job = bridge.status(handle.subagent_id)
        if job is not None and job.is_terminal:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    return handle.subagent_id


def _user_texts(wire: list[dict]) -> list[str]:
    return [m["content"] for m in wire if m.get("role") == "user" and isinstance(m.get("content"), str)]


async def test_a_notice_posted_mid_run_reaches_the_next_round_and_is_stored() -> None:
    box = AgentNoticeInbox()
    sid_holder: dict[str, str] = {}

    async def on_round(n: int) -> None:
        if n == 1:  # the process "finishes" while round 1 is streaming
            (sid,) = [k for k in sessions_ref[0].saved] or [None]
            sid_holder["sid"] = sid
            box.post(sid, dedup_key="bgp:1:failed", source_id="bgp_1", text="process bgp_1 failed: boom")

    model = _Model(["tool", "text"], on_round)
    bridge, sessions, _ = _wire(model, inbox=box)
    sessions_ref = [sessions]
    sid = await _run(bridge)

    assert sid_holder["sid"] == sid
    round2 = _user_texts(model.sent[1]) if len(model.sent) > 1 else []
    assert any(t == PREFIX + "process bgp_1 failed: boom" for t in round2)
    assert not box.has_pending(sid)  # consumed, not left behind
    # and it is part of the sub-agent's stored transcript (survives resume / reload)
    stored = " ".join(
        getattr(m.content, "text", "") or "" for m in sessions.saved[sid].messages
    )
    assert "process bgp_1 failed: boom" in stored


async def test_a_notice_for_another_agent_is_not_read() -> None:
    box = AgentNoticeInbox()
    box.post("someone-else", dedup_key="k", source_id="bgp_9", text="not yours")
    model = _Model(["tool", "text"])
    bridge, sessions, _ = _wire(model, inbox=box)
    await _run(bridge)
    assert all("not yours" not in t for w in model.sent for t in _user_texts(w))
    assert box.has_pending("someone-else")


async def _result_of(bridge: SubAgentBridge, sid: str) -> str:
    job = bridge.status(sid)
    assert job is not None and job.is_terminal
    return str(job.result_text or "")


async def test_a_finishing_round_is_not_held_open_for_a_late_notice() -> None:
    """No extra round (Claude Code parity): the run ends, its mailbox is closed and the late
    notice is dropped instead of being read by nobody or leaking into a resume."""
    box = AgentNoticeInbox()

    async def on_round(n: int) -> None:
        if n == 1:  # round 1 is the final answer; the notice arrives during it
            sid = next(iter(sessions_ref[0].saved))
            box.post(sid, dedup_key="bgp:1:exited", source_id="bgp_1", text="bgp_1 exited 0: ready")

    model = _Model(["text", "text"], on_round)
    bridge, sessions, _ = _wire(model, inbox=box)
    sessions_ref = [sessions]
    sid = await _run(bridge)
    assert model.calls == 1
    assert await _result_of(bridge, sid) == "answer 1"
    assert not box.has_pending(sid)


async def test_a_finishing_round_ends_the_run_and_stops_its_processes() -> None:
    """The final answer is the result verbatim; whatever the run started is stopped."""
    model = _Model(["tool", "text", "text"])
    bridge, _, stopped = _wire(model, inbox=AgentNoticeInbox())
    sid = await _run(bridge)
    assert model.calls == 2
    assert await _result_of(bridge, sid) == "answer 2"
    assert stopped == [("conv-1", sid)]


async def test_without_a_mailbox_the_loop_is_unchanged() -> None:
    model = _Model(["tool", "text"])
    bridge, _, _ = _wire(model, inbox=None)
    sid = await _run(bridge)
    job = bridge.status(sid)
    assert job is not None and job.is_terminal and model.calls == 2


def _spy_round_end_decisions(monkeypatch) -> list[tuple[int, bool]]:
    """Record ``(round_no, retry)`` of every ``on_round_end`` the sub-agent loop answers.

    The kernel ends silently when a retry is requested from the LAST allowed round, and the
    loop's own fallbacks can mask that in the final result - so assert the DECISION, which is
    what the guard actually controls.
    """
    import qai.chat.application.use_cases._single_agent_turn as kernel

    seen: list[tuple[int, bool]] = []
    original = kernel.SingleAgentTurnKernel.run

    async def traced(self, **kw):  # noqa: ANN001, ANN202
        hook = kw["on_round_end"]

        async def wrapped(round_no, end_payload, round_text, tool_calls):  # noqa: ANN001, ANN202
            decision = await hook(round_no, end_payload, round_text, tool_calls)
            seen.append((round_no, bool(decision.retry)))
            return decision

        kw["on_round_end"] = wrapped
        async for ev in original(self, **kw):
            yield ev

    monkeypatch.setattr(kernel.SingleAgentTurnKernel, "run", traced)
    return seen


async def test_the_empty_reply_retry_is_not_requested_from_the_last_allowed_round(monkeypatch) -> None:
    """Round 2 (the last) is empty after a tool round: a retry would end the run silently."""
    seen = _spy_round_end_decisions(monkeypatch)

    class _ToolThenEmpty(_Model):
        async def _frames(self, n: int, request: Any) -> AsyncIterator[StreamFrame]:
            self.sent.append(list((request.extra or {}).get("messages") or []))
            if n == 1:
                yield StreamFrame.tool_call(
                    frame_id="t1", sequence=0, tool_name="read", arguments={"path": "a"}
                )
            yield StreamFrame.end(frame_id=f"e{n}", sequence=1, usage=dict(USAGE))

    model = _ToolThenEmpty(["tool"])
    bridge, _, _ = _wire(model, inbox=AgentNoticeInbox())
    _HANDLERS[id(bridge)]._max_rounds = 2  # noqa: SLF001
    await _run(bridge, "general")
    assert seen[-1] == (2, False), seen
    assert model.calls == 2


async def test_the_empty_reply_retry_is_still_requested_when_there_is_room(monkeypatch) -> None:
    seen = _spy_round_end_decisions(monkeypatch)

    class _ToolThenEmpty(_Model):
        async def _frames(self, n: int, request: Any) -> AsyncIterator[StreamFrame]:
            self.sent.append([])
            if n == 1:
                yield StreamFrame.tool_call(
                    frame_id="t1", sequence=0, tool_name="read", arguments={"path": "a"}
                )
            yield StreamFrame.end(frame_id=f"e{n}", sequence=1, usage=dict(USAGE))

    model = _ToolThenEmpty(["tool"])
    bridge, _, _ = _wire(model, inbox=AgentNoticeInbox())
    _HANDLERS[id(bridge)]._max_rounds = 4  # noqa: SLF001
    await _run(bridge, "general")
    assert (2, True) in seen, seen


async def test_a_finished_run_closes_its_mailbox_so_late_notices_do_not_pile_up_or_leak_into_a_resume() -> None:
    box = AgentNoticeInbox()
    model = _Model(["tool", "text"])
    bridge, _, _ = _wire(model, inbox=box)
    sid = await _run(bridge)
    # a process of that run reports after the run settled: nobody is left to read it
    assert not box.post(sid, dedup_key="late", source_id="bgp_9", text="stale")
    assert not box.has_pending(sid)


def test_the_closed_set_is_bounded() -> None:
    import qai.chat.adapters.agent_notice_inbox as mod

    box = AgentNoticeInbox()
    for i in range(mod._CLOSED_MAX + 50):  # noqa: SLF001
        box.close(f"agent-{i}")
    assert len(box._closed) == mod._CLOSED_MAX  # noqa: SLF001
    # the OLDEST forgot, the newest still refuse
    assert box.post("agent-0", dedup_key="k", source_id="s", text="x")
    assert not box.post(f"agent-{mod._CLOSED_MAX + 49}", dedup_key="k", source_id="s", text="x")  # noqa: SLF001
