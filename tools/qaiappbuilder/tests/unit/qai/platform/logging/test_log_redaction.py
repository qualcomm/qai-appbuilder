# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Credentials never reach the written log (file and stderr, console and JSON, traceback)."""

from __future__ import annotations

import io
import json
import logging

import pytest

from qai.platform.logging import config as cfg
from qai.platform.logging import configure_logging, get_logger
from qai.platform.logging.redact_log import redact_log_text

pytestmark = [pytest.mark.unit]

KEY = "sk-abcdefghijklmnopqrstuvwxyz0123456789"


@pytest.fixture
def sinks(tmp_path):
    def make(fmt: str):
        err = io.StringIO()
        path = tmp_path / "t.log"
        configure_logging(level="INFO", fmt=fmt, file_path=path, file_fmt=fmt, stream=err)
        return err, path

    yield make
    logging.getLogger().handlers.clear()
    configure_logging(stream=io.StringIO())


def _emit() -> None:
    log = get_logger("t")
    log.warning(\n        "a", error=f"x api_key={KEY}", password="hunter2", extra={"error": f"api_key={KEY}"}\n    )

    def boom() -> None:
        api_secret = f"token={KEY}"  # noqa: F841 - a local the rich traceback prints
        raise RuntimeError(f"upstream api_key={KEY}")

    try:
        boom()
    except RuntimeError:
        log.exception("tb")
    logging.getLogger("uvicorn").warning("std password=hunter2")
    for h in logging.getLogger().handlers:
        h.flush()


@pytest.mark.parametrize("fmt", ["console", "json"])
def test_no_credential_reaches_file_or_stderr(sinks, fmt: str) -> None:
    err, path = sinks(fmt)
    _emit()
    text = path.read_text(encoding="utf-8") + err.getvalue()
    assert "sk-abcdefghij" not in text and "hunter2" not in text
    assert "***" in text


def test_json_lines_stay_valid_after_masking(sinks) -> None:
    err, path = sinks("json")
    _emit()
    for line in (path.read_text(encoding="utf-8") + err.getvalue()).splitlines():
        json.loads(line)


def test_ordinary_lines_are_untouched(sinks) -> None:
    _, path = sinks("json")
    get_logger("t").info("chat.round", round=3, max_tokens=4096, prompt_tokens=10)
    rec = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert rec["max_tokens"] == 4096 and rec["prompt_tokens"] == 10


@pytest.mark.parametrize(
    "payload",
    [
        {"error": "password=hunter2", "n": 1},
        {"cmd": "set HF_TOKEN=abc12345678", "n": 1},
        {"error": 'password="hunter2" x', "n": 1},
        {"d": '{"password": "hunter2"}'},
    ],
)
def test_masking_a_json_line_keeps_it_valid_json(payload) -> None:
    out = redact_log_text(json.dumps(payload, sort_keys=True))
    json.loads(out)
    assert "hunter2" not in out and "abc12345678" not in out


def test_the_bare_value_rule_does_not_eat_the_closing_quote() -> None:
    assert redact_log_text('{"e": "password=hunter2"}') == '{"e": "password=***"}'

def test_a_json_key_inside_a_json_string_is_masked() -> None:
    # {"d": "{\"password\": \"hunter2\"}"}: the key is wrapped in ESCAPED quotes
    out = redact_log_text(json.dumps({"d": '{"password": "hunter2"}'}))
    assert "hunter2" not in out
    json.loads(out)


def test_a_mask_that_breaks_the_json_line_falls_back_to_value_by_value(sinks, monkeypatch) -> None:
    real = cfg.redact_log_text
    calls = {"n": 0}

    def breaking(text: str) -> str:
        calls["n"] += 1
        # a whole JSON line: break it, as the old rule did; a single value: mask normally
        return real(text).replace('"n": 1', '"n": 1,') + "}" if text.startswith("{") else real(text)

    monkeypatch.setattr(cfg, "redact_log_text", breaking)
    _, path = sinks("json")
    get_logger("t").warning("a", error="password=hunter2", n=1)
    for h in logging.getLogger().handlers:
        h.flush()
    for line in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
    assert "hunter2" not in path.read_text(encoding="utf-8")
    assert rec["error"] == "password=***"
