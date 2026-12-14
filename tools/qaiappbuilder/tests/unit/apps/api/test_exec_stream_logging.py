# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The chat ``exec`` path writes its own service-log record (start / end).

``exec`` in chat runs through ``_StreamingToolInvocationBridge._exec_stream``, which does not
pass the wrapper that logs ``read`` / ``write`` / ``glob``. These tests drive the REAL bridge
with a fake process runner (no process is started) and read back what reached the log, so a
future refactor that drops the wiring fails here instead of silently losing the record again.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from apps.api.di import _StreamingToolInvocationBridge
from qai.chat.application.ports import ToolStreamChunkKind
from qai.platform.logging import configure_logging
from qai.platform.process.ports import (
    ProcessExitStatus,
    ProcessStartedFrame,
    ProcessStderrFrame,
    ProcessStdoutFrame,
    ProcessTerminatedFrame,
)

pytestmark = [pytest.mark.unit]


class FakeRunner:
    """A ``ProcessRunnerPort`` that replays frames instead of starting anything."""

    def __init__(self, frames: list[Any], *, raises: Exception | None = None) -> None:
        self._frames = frames
        self._raises = raises
        self.requests: list[Any] = []

    async def run(self, request: Any):
        self.requests.append(request)
        for frame in self._frames:
            yield frame
        if self._raises is not None:
            raise self._raises


def finished(exit_code: int = 0, *, timed_out: bool = False) -> list[Any]:
    return [
        ProcessStartedFrame(pid=4321),
        ProcessStdoutFrame(data=b"hello\n"),
        ProcessStderrFrame(data=b"warn\n"),
        ProcessTerminatedFrame(status=ProcessExitStatus(exit_code=exit_code, timed_out=timed_out)),
    ]


@pytest.fixture
def lines():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="INFO")
    yield lambda: [json.loads(x) for x in stream.getvalue().splitlines() if x.strip()]
    logging.getLogger().handlers.clear()
    configure_logging(stream=io.StringIO())


def bridge(runner: Any, *, guard: Any = None) -> _StreamingToolInvocationBridge:
    return _StreamingToolInvocationBridge(
        inner=SimpleNamespace(), process_runner=runner, file_guard=guard
    )


def request(command: str, **extra: Any) -> Any:
    return SimpleNamespace(
        tool_name="exec",
        arguments={"command": command, **extra},
        tab_id=SimpleNamespace(value="tab-1"),
        conversation_id=SimpleNamespace(value="conv-1"),
    )


def run(b: _StreamingToolInvocationBridge, req: Any) -> list[Any]:
    async def go() -> list[Any]:
        return [c async for c in b.invoke_streaming(req)]

    return asyncio.run(go())


def ev(lines, name: str) -> list[dict[str, Any]]:
    return [r for r in lines() if r.get("event") == name]


def test_a_finished_command_leaves_a_start_and_an_end_with_the_exit_code(lines) -> None:
    chunks = run(bridge(FakeRunner(finished(0))), request("python build.py", cwd="C:\\w"))
    assert chunks[-1].kind is ToolStreamChunkKind.DONE and chunks[-1].ok

    (start,) = ev(lines, "exec.start")
    (end,) = ev(lines, "exec.end")
    assert start["id"] == end["id"]
    assert start["command"] == "python build.py" and start["cwd"] == "C:\\w"
    assert end["outcome"] == "ok" and end["exit_code"] == 0
    assert end["stdout_bytes"] == len(b"hello\n") and end["stderr_bytes"] == len(b"warn\n")
    assert end["duration_ms"] >= 0


def test_a_non_zero_exit_is_a_warning_with_the_code(lines) -> None:
    chunks = run(bridge(FakeRunner(finished(3))), request("python fail.py"))
    assert chunks[-1].ok is False
    (end,) = ev(lines, "exec.end")
    assert end["outcome"] == "failed" and end["exit_code"] == 3 and end["level"] == "WARNING"


def test_a_timeout_is_recorded_as_a_timeout(lines) -> None:
    run(bridge(FakeRunner(finished(1, timed_out=True))), request("sleep 999", timeout=1))
    (end,) = ev(lines, "exec.end")
    assert end["outcome"] == "timeout"
    (start,) = ev(lines, "exec.start")
    assert start["timeout_s"] == 1


def test_the_command_is_masked_before_it_is_logged(lines) -> None:
    run(
        bridge(FakeRunner(finished(0))),
        request("pip install x --token abc12345678 --index-url https://u:pw0rd@h/s"),
    )
    blob = json.dumps(lines())
    assert "abc12345678" not in blob and "pw0rd" not in blob
    assert "--token ***" in ev(lines, "exec.start")[0]["command"]


def test_a_command_the_guard_refuses_is_logged_as_denied(lines) -> None:
    from qai.ai_coding.infrastructure.tools.errors import ToolGuardDenied

    class Guard:
        async def enforce_exec(self, *a: Any, **k: Any) -> None:
            raise ToolGuardDenied(message="not allowed", error_code="ai_coding.tool.denied")

        def __getattr__(self, name: str) -> Any:
            async def _noop(*a: Any, **k: Any) -> None:
                return None

            return _noop

    runner = FakeRunner(finished(0))
    chunks = run(bridge(runner, guard=Guard()), request("rm -rf /"))
    assert chunks[-1].ok is False and runner.requests == []  # nothing was started
    (end,) = ev(lines, "exec.end")
    assert end["outcome"] == "denied" and end["exit_code"] is None
    assert len(ev(lines, "exec.start")) == 1  # the refused command still has its start line


def test_a_runner_that_fails_midway_still_gets_an_end_line(lines) -> None:
    runner = FakeRunner([ProcessStartedFrame(pid=1)], raises=RuntimeError("pipe broke"))
    chunks = run(bridge(runner), request("x"))
    assert chunks[-1].ok is False
    (end,) = ev(lines, "exec.end")
    assert end["outcome"] == "error" and "pipe broke" in end["error"]


def test_every_call_has_exactly_one_end_even_when_the_consumer_walks_away(lines) -> None:
    async def go() -> None:
        agen = bridge(FakeRunner(finished(0))).invoke_streaming(request("long task"))
        await agen.__anext__()  # take the first chunk, then the user presses Stop
        await agen.aclose()

    asyncio.run(go())
    assert len(ev(lines, "exec.start")) == 1 and len(ev(lines, "exec.end")) == 1
    assert ev(lines, "exec.end")[0]["outcome"] == "aborted"


def test_two_calls_have_different_ids(lines) -> None:
    b = bridge(FakeRunner(finished(0)))
    run(b, request("a"))
    run(b, request("b"))
    ids = {r["id"] for r in ev(lines, "exec.start")}
    assert len(ids) == 2
    assert {r["id"] for r in ev(lines, "exec.end")} == ids


def test_the_done_chunk_the_model_sees_is_unchanged_by_logging(lines) -> None:
    chunks = run(bridge(FakeRunner(finished(0))), request("echo hi"))
    done = chunks[-1]
    assert done.kind is ToolStreamChunkKind.DONE and "hello" in done.result
    assert [c.kind for c in chunks[:-1]] == [ToolStreamChunkKind.STDOUT, ToolStreamChunkKind.STDERR]
