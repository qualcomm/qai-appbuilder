# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""SubAgentBridge.spawn hands out a handle only for a run whose RUNNING session exists.

Field bug (v3.2.0): a sub-agent failed ~1 ms after spawn (no usable task description), before its session
row existed. The handle - and the "started" card built from it - had already reached the UI, so the card's
GET / interrupt answered 404 forever and the card came back on every restart. Now:

* the run's ``on_running_persisted`` signal releases the handle;
* a run that fails before that raises its SubAgentError to the caller (no handle -> no card);
* a slow run still gets its handle after the bound, and is NOT cancelled;
* an empty task is refused by the preflight before any job is registered;
* every failure is logged.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from qai.chat.adapters import subagent_bridge as bridge_mod
from qai.chat.adapters.async_job_manager import AsyncJobManager
from qai.chat.adapters.subagent_bridge import SubAgentBridge
from qai.chat.domain.sub_agent_error import SubAgentError, SubAgentErrorKind
from qai.chat.domain.sub_agent_spawn_request import SubAgentSpawnRequest

pytestmark = pytest.mark.unit


class _Handler:
    """Fake AgentToolHandler: scripted by ``behaviour``."""

    def __init__(self, behaviour: str, release: asyncio.Event | None = None) -> None:
        self.behaviour = behaviour
        self.release = release or asyncio.Event()
        self.finished = False

    async def iter_events(self, request: Any, **kwargs: Any):  # noqa: ANN201
        signal = kwargs.get("on_running_persisted")
        if self.behaviour == "error_before_row":
            yield {"type": "subagent_error", "message": "'description' argument is required"}
            return
        if self.behaviour == "raise_before_row":
            raise RuntimeError("handler exploded")
        if self.behaviour == "slow_row":
            await asyncio.sleep(0.3)  # longer than the (patched) bound
        assert signal is not None
        signal()
        await self.release.wait()  # the run keeps going after the handle was returned
        self.finished = True
        yield {"type": "subagent_done", "result": "ok"}


def _bridge(handler: _Handler) -> tuple[SubAgentBridge, AsyncJobManager]:
    ajm = AsyncJobManager(max_running=4)
    return SubAgentBridge(async_job_manager=ajm, agent_tool_handler_factory=lambda: handler), ajm


def _request(prompt: str = "summarise the logs") -> SubAgentSpawnRequest:
    return SubAgentSpawnRequest(agent_type="general", prompt=prompt)


async def _spawn(b: SubAgentBridge, prompt: str = "summarise the logs"):  # noqa: ANN202
    return await b.spawn(conv_id="c-1", parent_depth=0, parent_agent_type=None, spawn_request=_request(prompt))


def test_handle_is_returned_once_the_running_row_is_signalled() -> None:
    async def run() -> None:
        h = _Handler("ok")
        b, ajm = _bridge(h)
        handle = await _spawn(b)
        job = ajm.get(handle.job_id)
        assert job is not None and job.status.value in ("running", "queued")
        h.release.set()
        await asyncio.sleep(0.05)
        assert h.finished

    asyncio.run(run())


@pytest.mark.parametrize("behaviour", ["error_before_row", "raise_before_row"])
def test_a_run_that_fails_before_its_row_raises_instead_of_returning_a_handle(behaviour: str, caplog) -> None:
    async def run() -> None:
        b, ajm = _bridge(_Handler(behaviour))
        with pytest.raises(SubAgentError) as ei:
            await _spawn(b)
        assert ei.value.kind is not SubAgentErrorKind.PREFLIGHT  # it was admitted, then failed
        # exactly one job, and it is failed (not left running) - nothing for a card to wait on
        jobs = list(ajm._jobs.values())  # noqa: SLF001
        assert len(jobs) == 1 and jobs[0].status.value == "failed"

    asyncio.run(run())


def test_a_slow_run_still_gets_its_handle_after_the_bound_and_is_not_cancelled(monkeypatch) -> None:
    monkeypatch.setattr(bridge_mod, "SPAWN_PERSIST_TIMEOUT_SECONDS", 0.05)

    async def run() -> None:
        h = _Handler("slow_row")
        b, ajm = _bridge(h)
        handle = await _spawn(b)  # returns after ~0.05 s although the row is not there yet
        assert ajm.get(handle.job_id) is not None
        await asyncio.sleep(0.4)
        h.release.set()
        await asyncio.sleep(0.05)
        assert h.finished  # the run kept going

    asyncio.run(run())


def test_an_empty_task_is_refused_before_any_job_exists() -> None:
    async def run() -> None:
        b, ajm = _bridge(_Handler("ok"))
        for prompt in ("", "   "):
            with pytest.raises(SubAgentError) as ei:
                await _spawn(b, prompt=prompt)
            assert ei.value.kind is SubAgentErrorKind.PREFLIGHT
            assert "no task was given" in ei.value.message
        assert ajm._jobs == {}  # noqa: SLF001

    asyncio.run(run())


def test_every_failure_is_logged(monkeypatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    class _Log:
        def warning(self, event: str, **kw: Any) -> None:
            seen.append((event, kw))

        def info(self, event: str, **kw: Any) -> None:
            pass

    monkeypatch.setattr(bridge_mod, "_log", _Log())

    async def run() -> None:
        b, _ = _bridge(_Handler("error_before_row"))
        with pytest.raises(SubAgentError):
            await _spawn(b)

    asyncio.run(run())
    events = [e for e, _ in seen]
    assert "subagent.bridge.run_failed" in events
    kw = dict(seen[events.index("subagent.bridge.run_failed")][1])
    assert "'description' argument is required" in kw["error"]


def test_run_failed_does_not_log_a_credential_from_the_error_text(monkeypatch) -> None:
    from types import SimpleNamespace

    seen: list[dict[str, Any]] = []

    class _Log:
        def warning(self, event: str, **kw: Any) -> None:
            seen.append(kw)

    monkeypatch.setattr(bridge_mod, "_log", _Log())
    run = SimpleNamespace(
        subagent_id="s", job_id="j", conv_id="c", request=SimpleNamespace(agent_type="general")
    )
    secret = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
    err = SubAgentError(
        kind=SubAgentErrorKind.EXECUTION, message=f"upstream 401 api_key={secret} rejected"
    )
    bridge_mod._log_run_failed(run, err)  # type: ignore[arg-type]
    assert secret not in seen[0]["error"] and "api_key=***" in seen[0]["error"]
