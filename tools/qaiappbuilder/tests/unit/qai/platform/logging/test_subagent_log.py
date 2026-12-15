# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``SubAgentRunLog``: one run's start / round / end lines."""

from __future__ import annotations

import io
import json
import logging

import pytest

from qai.platform.logging import configure_logging, subagent_log
from qai.platform.logging.round_log import log_round
from qai.platform.logging.subagent_log import SubAgentRunLog

pytestmark = [pytest.mark.unit]


@pytest.fixture
def records():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="INFO")
    yield lambda: [json.loads(x) for x in stream.getvalue().splitlines() if x.strip()]
    logging.getLogger().handlers.clear()
    configure_logging(stream=io.StringIO())


class _Clock:
    def __init__(self) -> None:
        self.t = 1_000

    def __call__(self) -> int:
        return self.t


def _run(clock: _Clock | None = None) -> SubAgentRunLog:
    log = SubAgentRunLog(conversation_id="c", tab_id="t", agent_index=1, now_ms=clock)
    log.start(subagent_id="sa-1", subagent_type="explore", model="pick", depth=2)
    return log


def test_rounds_are_timed_and_the_end_sums_them(records) -> None:
    clock = _Clock()
    log = _run(clock)
    box = log.round_opened(1)
    box["model"] = "sent"
    clock.t += 250
    log.round_ended(
        1, tool_calls=[{"tool_name": "read"}], usage={"prompt_tokens": 10, "total_tokens": 12}
    )
    log.round_opened(2)
    clock.t += 50
    log.round_ended(2, usage={"prompt_tokens": 20, "total_tokens": 25, "cache_read_tokens": 8})
    clock.t += 5
    log.end("ok", result_chars=3)

    start, r1, r2, end = records()
    assert start["event"] == "subagent.start" and start["depth"] == 2
    assert (r1["event"], r1["duration_ms"], r1["model"], r1["selected_model"]) == (
        "subagent.round", 250, "sent", "pick",
    )
    assert r1["subagent_id"] == "sa-1"
    assert start["agent_index"] == 1 == end["agent_index"]
    assert r2["model"] == "pick" and "selected_model" not in r2  # no report -> the pick
    assert end["rounds"] == 2 and end["tool_calls"] == 1 and end["duration_ms"] == 305
    assert (end["prompt_tokens"], end["total_tokens"], end["cache_read_tokens"]) == (30, 37, 8)
    assert end["completion_tokens"] is None  # nothing reported: unknown, not 0


def test_end_is_written_once(records) -> None:
    log = _run()
    log.end("ok")
    log.end("cancelled")  # the cancel backstop after a normal end
    ends = [r for r in records() if r["event"] == "subagent.end"]
    assert [e["outcome"] for e in ends] == ["ok"] and log.ended


def test_an_open_round_is_closed_by_the_end(records) -> None:
    log = _run()
    log.round_opened(1)
    log.end("cancelled")
    rnd = [r for r in records() if r["event"] == "subagent.round"]
    assert [(r["round"], r["finish"]) for r in rnd] == [(1, "cancelled")]


def test_only_a_failed_run_is_a_warning(records) -> None:
    for outcome in subagent_log.OUTCOMES:
        log = _run()
        log.end(outcome)
    levels = {r["outcome"]: r["level"] for r in records() if r["event"] == "subagent.end"}
    assert levels.pop("error") == "WARNING"
    assert set(levels.values()) == {"INFO"}  # a user stop or a cancel is not a fault


def test_the_error_text_is_masked_and_cut(records) -> None:
    log = _run()
    log.end("error", error="boom api_key=sk-abcdefghijklmnopqrstuvwxyz0123456789\n" + "x" * 900)
    (end,) = [r for r in records() if r["event"] == "subagent.end"]
    assert "sk-abcdefghijklmnop" not in end["error"]
    assert "\n" not in end["error"] and len(end["error"]) < 260


def test_a_broken_logger_never_raises(monkeypatch) -> None:
    class _Boom:
        def __getattr__(self, name):
            raise RuntimeError("logger down")

    monkeypatch.setattr(subagent_log, "_log", _Boom())
    log = _run()
    log.round_opened(1)
    log.round_ended(1, tool_calls=[object()], usage={"prompt_tokens": "x"})  # type: ignore[list-item]
    log.end("ok")


def test_log_round_extra_adds_fields_but_cannot_override(records) -> None:
    log_round(
        event="x.round", round_no=3, model="m", duration_ms=1,
        extra={"subagent_id": "sa", "round": 99, "model": "forged"},
    )
    (r,) = records()
    assert r["event"] == "x.round" and r["subagent_id"] == "sa"
    assert r["round"] == 3 and r["model"] == "m"
