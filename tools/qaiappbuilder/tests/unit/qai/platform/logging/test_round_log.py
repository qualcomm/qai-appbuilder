# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``chat.round``: one line per model round, saying what the model asked for."""

from __future__ import annotations

import io
import json
import logging

import pytest

from qai.platform.logging import configure_logging
from qai.platform.logging.round_log import MAX_TOOL_NAMES, log_round, tool_names

pytestmark = [pytest.mark.unit]


@pytest.fixture
def records():
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="INFO")
    yield lambda: [json.loads(x) for x in stream.getvalue().splitlines() if x.strip()]
    logging.getLogger().handlers.clear()
    configure_logging(stream=io.StringIO())


def call(name: str) -> dict:
    return {"tool_name": name, "arguments": {}}


def test_tool_names_keeps_first_seen_order_and_folds_repeats() -> None:
    assert tool_names([call("exec"), call("read"), call("exec"), call("exec")]) == [
        "exec x3",
        "read",
    ]


def test_tool_names_reads_both_payload_shapes() -> None:
    wire = {"function": {"name": "glob", "arguments": "{}"}}
    plain = {"name": "write"}
    assert tool_names([call("exec"), wire, plain]) == ["exec", "glob", "write"]


def test_an_unreadable_call_is_counted_not_dropped() -> None:
    assert tool_names([call("exec"), {}, "junk"]) == ["exec", "? x2"]  # type: ignore[list-item]


def test_nothing_in_nothing_out() -> None:
    assert tool_names(None) == [] and tool_names([]) == []


def test_a_wide_fan_out_stays_short() -> None:
    names = tool_names([call(f"tool{i}") for i in range(MAX_TOOL_NAMES + 5)])
    assert len(names) == MAX_TOOL_NAMES + 1 and names[-1] == "+5 more"


def test_a_tool_round_says_which_tools_and_how_long(records) -> None:
    log_round(
        round_no=12, model="qwen3.7-max", duration_ms=14210,
        tool_calls=[call("exec"), call("read")], conversation_id="c1", tab_id="t1",
    )
    (r,) = [x for x in records() if x["event"] == "chat.round"]
    assert r["round"] == 12 and r["model"] == "qwen3.7-max" and r["duration_ms"] == 14210
    assert r["tools"] == ["exec", "read"] and r["tool_count"] == 2
    assert r["finish"] == "tool_calls" and r["conversation_id"] == "c1" and r["level"] == "INFO"


def test_a_round_without_tools_is_a_final_answer(records) -> None:
    log_round(round_no=3, model="m", duration_ms=900, tool_calls=[])
    (r,) = [x for x in records() if x["event"] == "chat.round"]
    assert r["tools"] == [] and r["tool_count"] == 0 and r["finish"] == "stop"


def test_the_reason_the_provider_gave_wins(records) -> None:
    log_round(round_no=1, model="m", duration_ms=1, tool_calls=[], finish="length")
    (r,) = [x for x in records() if x["event"] == "chat.round"]
    assert r["finish"] == "length"


def test_the_line_carries_no_token_numbers(records) -> None:
    """Tokens are stored with the message and summed on chat.turn.end; not repeated per round."""
    log_round(round_no=0, model="m", duration_ms=1, tool_calls=[call("exec")])
    (r,) = [x for x in records() if x["event"] == "chat.round"]
    assert not [k for k in r if "token" in k]


def test_an_unknown_duration_is_null_not_zero(records) -> None:
    log_round(round_no=0, model="m", duration_ms=None, tool_calls=[])
    (r,) = [x for x in records() if x["event"] == "chat.round"]
    assert r["duration_ms"] is None


def test_it_never_raises(monkeypatch) -> None:
    from qai.platform.logging import round_log

    class Broken:
        def info(self, *a, **k):
            raise RuntimeError("disk full")

    monkeypatch.setattr(round_log, "_log", Broken())
    log_round(round_no=1, model="m", duration_ms=1, tool_calls=[call("exec")])  # no exception
