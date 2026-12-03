# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The service-log record of an ``exec`` call: start / heartbeat / end, and command masking.

The point of these tests is what a person reading ``backend.log`` can rely on: every call has
a start and exactly one end with the exit code and duration, a long call keeps saying it is
alive, and no credential in a command line ever reaches the log.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import time

import pytest

from qai.platform.logging import configure_logging
from qai.platform.logging.exec_log import ExecCallLog, classify_outcome
from qai.platform.logging.redact_command import MAX_COMMAND_CHARS, redact_command
from qai.platform.logging.redact_log import redact_log_text

pytestmark = [pytest.mark.unit]


@pytest.fixture
def log_lines():
    """Capture what the logger really writes, as parsed JSON records."""
    stream = io.StringIO()
    configure_logging(stream=stream, fmt="json", level="DEBUG")
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    logging.getLogger().handlers.clear()
    configure_logging(stream=io.StringIO())


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ---- masking the command ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "secret"),
    [
        ("pip install x --token abc12345678", "abc12345678"),
        ("python x.py --password hunter2 --user bob", "hunter2"),
        ("python x.py --api-key hunter2", "hunter2"),
        ("python x.py --api_key=hunter2", "hunter2"),
        ("python x.py --db-password 'my secret'", "my secret"),
        ("python x.py --client-secret s3cr3tvalue", "s3cr3tvalue"),
        ("set API_KEY=sk-abcdefghijklmnopqrstuvwx && run", "sk-abcdefghijklmnopqrstuvwx"),
        ('curl -H "Authorization: Bearer abcdefgh12345678" https://x', "abcdefgh12345678"),
        ("pip install x --index-url https://user:pw0rd@host/simple", "pw0rd"),
        ("git clone https://ghp_abcdefghijklmnopqrstuvwxyz0123@github.com/a/b", "ghp_abcdef"),
        ("echo a\nset TOKEN=abcdefgh\necho b", "abcdefgh"),
        # a variable NAME with a prefix: the review found every one of these logged in clear
        ("export HF_TOKEN=abcdefghijklmnop", "abcdefghijklmnop"),
        ("set AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMIK7MDENGbPxRfiCY", "wJalrXUtnFEMIK7"),
        ("set QAI_API_KEY=abc123def456", "abc123def456"),
        ('$env:DB_PASSWORD="hunter2"', "hunter2"),
        ("$env:DB_PASSWORD = 'hunter2'; python app.py", "hunter2"),
        ("DB_PASSWORD=hunter2 python app.py", "hunter2"),
        ("set AZURE_CLIENT_SECRET=xyz789 && az login", "xyz789"),
        ("set HF_TOKEN=abc123&& python x.py", "abc123"),
        ("set GITHUB-TOKEN=abc123", "abc123"),
        # short flags that are a password for one command only
        ("mysql -u root -pS3cret db", "S3cret"),
        ("mysqldump -p'S3 cret' db", "S3 cret"),
        ("docker login -u me -p hunter2 registry.io", "hunter2"),
        ("sshpass -p hunter2 ssh host", "hunter2"),
        ("curl -u admin:pw0rd http://host", "pw0rd"),
        ("curl -s --user 'admin:pw0rd' http://host", "pw0rd"),
        ("curl -uadmin:pw0rd http://host", "pw0rd"),  # attached to the flag
        ("curl --user=admin:pw0rd http://host", "pw0rd"),
        # the credential of an Authorization header is the word AFTER the scheme
        ('curl -H "Authorization: Basic dXNlcjpwYXNzd29yZA==" https://h', "dXNlcjpwYXNzd29yZA"),
        ('git -c http.extraheader="AUTHORIZATION: basic dXNlcjpwYXNz" fetch', "dXNlcjpwYXNz"),
        # names the suffix rule missed
        ("PGPASSWORD=hunter2 psql -h db", "hunter2"),
        ("set OPENAI_KEY=abc123def456", "abc123def456"),
        ("$env:GITLAB_PAT=glpat-abc123def456", "abc123def456"),
    ],
)
def test_a_credential_in_a_command_never_reaches_the_log_text(command: str, secret: str) -> None:
    out = redact_command(command)
    assert secret not in out
    assert "***" in out


@pytest.mark.parametrize(
    "command",
    [
        "python -c \"print(1)\"",
        "dir C:\\WoS_AI\\real_esrgan_x4plus",
        "python x.py -p 8080 --port 9",  # -p is a port / path far more often than a password
        "python x.py --passenger 5",  # not a credential name
        "python x.py --token --verbose",  # the next word is a flag, not the value
        # the new rules must not eat ordinary text
        "ssh -p 2222 host",
        "docker run -p 80:80 img",
        "echo done && ssh -p 22 host",  # -p of ANOTHER command in the chain
        "mysql -p db",  # mysql prompts; 'db' is the database
        "curl -o out.bin http://host",
        "set TOKENIZER=bert && run",  # not a secret word, just starts like one
        "python x.py max_tokens=4096 prompt_tokens=10",  # token COUNTS
        "set HAS_API_KEY=True",  # a flag's state
        "mysql -h host -P3306 -u root",  # capital -P is the PORT, only -p is a password
        "python x.py --max-token 512 --num-tokens 8",  # token COUNTS
        "python x.py checkpoint_key=a dedup_key=b month_key=c",  # *_key that is not a secret
        "echo Basic configuration loaded",  # "Basic" without the Authorization header
    ],
)
def test_an_ordinary_command_is_left_alone(command: str) -> None:
    assert redact_command(command) == command


def test_a_multi_line_script_becomes_one_log_line() -> None:
    out = redact_command("line1\nline2 --secret abc\n  line3")
    assert "\n" not in out and out == "line1 line2 --secret *** line3"


def test_a_long_command_is_cut_and_says_how_much_was_dropped() -> None:
    out = redact_command("x" * (MAX_COMMAND_CHARS + 50))
    assert out.startswith("x" * MAX_COMMAND_CHARS) and out.endswith("…(+50)")


def test_the_mask_is_applied_before_the_cut() -> None:
    # a secret that straddles the cut must not leak its first half
    command = "x" * (MAX_COMMAND_CHARS - 5) + " --token supersecretvalue123"
    assert "supersecret" not in redact_command(command)


def test_redaction_never_raises() -> None:
    class Bad:
        def __str__(self) -> str:
            raise RuntimeError("no")

    assert redact_command(Bad()) == "<command not logged>"  # type: ignore[arg-type]


# ---- how a call ended ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"exit_code": 0}, "ok"),
        ({"exit_code": 3}, "failed"),
        ({"exit_code": 0, "timed_out": True}, "timeout"),
        ({"exit_code": None, "backgrounded": True}, "backgrounded"),
        ({"exit_code": None, "aborted": True}, "aborted"),
        ({"exit_code": None, "denied": True}, "denied"),
        ({"exit_code": None, "error": True}, "error"),
        ({"exit_code": 0, "timed_out": True, "aborted": True}, "aborted"),
        ({"exit_code": 1, "denied": True, "error": True}, "denied"),
    ],
)
def test_outcome_has_one_word_and_a_fixed_precedence(kwargs: dict, expected: str) -> None:
    assert classify_outcome(**kwargs) == expected


# ---- the three log lines ---------------------------------------------------------------


def _events(lines, name: str):
    return [r for r in lines() if r.get("event") == name]


def test_a_call_has_a_start_and_one_end_that_share_an_id(log_lines) -> None:
    clock = Clock()
    call = ExecCallLog(
        command="python build.py --token abc12345678", cwd="C:\\w", timeout=60, shell="cmd",
        clock=clock, heartbeat_interval_s=0,
    )
    call.started(4242)
    call.output(stdout=100, stderr=7)
    clock.now += 83.5
    call.end(exit_code=0)

    (start,) = _events(log_lines, "exec.start")
    (end,) = _events(log_lines, "exec.end")
    assert start["id"] == end["id"] == call.call_id and len(call.call_id) == 8
    assert start["command"] == "python build.py --token ***" and start["cwd"] == "C:\\w"
    assert start["timeout_s"] == 60 and start["shell"] == "cmd"
    assert end["outcome"] == "ok" and end["exit_code"] == 0
    assert end["duration_ms"] == 83500 and end["stdout_bytes"] == 100 and end["stderr_bytes"] == 7
    assert "abc12345678" not in json.dumps(log_lines())


def test_the_end_is_written_once(log_lines) -> None:
    call = ExecCallLog(command="x", heartbeat_interval_s=0)
    call.end(exit_code=0)
    call.end(exit_code=1)  # a safety net calling again must not add a second, different end
    (end,) = _events(log_lines, "exec.end")
    assert end["exit_code"] == 0 and call.ended


@pytest.mark.parametrize(
    ("kwargs", "level"),
    [
        ({"exit_code": 0}, "info"),
        ({"exit_code": None, "backgrounded": True}, "info"),
        ({"exit_code": None, "aborted": True}, "info"),  # the user pressed Stop: not a fault
        ({"exit_code": 2}, "warning"),
        ({"exit_code": 0, "timed_out": True}, "warning"),
        ({"exit_code": None, "denied": True}, "warning"),
        ({"exit_code": None, "error": RuntimeError("boom")}, "warning"),
    ],
)
def test_a_failure_is_a_warning_and_the_rest_are_info(log_lines, kwargs: dict, level: str) -> None:
    call = ExecCallLog(command="x", heartbeat_interval_s=0)
    call.end(**kwargs)
    (end,) = _events(log_lines, "exec.end")
    assert end["level"].lower() == level


def test_an_error_end_carries_what_went_wrong_without_a_secret(log_lines) -> None:
    call = ExecCallLog(command="x", heartbeat_interval_s=0)
    call.end(exit_code=None, error=RuntimeError("bad --token abcdefgh1234"))
    (end,) = _events(log_lines, "exec.end")
    assert end["outcome"] == "error" and "RuntimeError: bad" in end["error"]
    assert "abcdefgh1234" not in end["error"]


def test_a_refused_command_is_logged_with_no_exit_code(log_lines) -> None:
    call = ExecCallLog(command="rm -rf /", heartbeat_interval_s=0)
    call.end(exit_code=None, denied=True)
    (end,) = _events(log_lines, "exec.end")
    assert end["outcome"] == "denied" and end["exit_code"] is None


def test_what_was_printed_is_counted_never_stored(log_lines) -> None:
    call = ExecCallLog(command="x", heartbeat_interval_s=0)
    call.output(stdout=3)
    call.output(stdout=4, stderr=5)
    call.output(stdout=-9)  # nonsense is ignored, never makes a count negative
    call.end(exit_code=0)
    (end,) = _events(log_lines, "exec.end")
    assert (end["stdout_bytes"], end["stderr_bytes"]) == (7, 5)


# ---- the heartbeat ---------------------------------------------------------------------


def test_a_long_call_says_it_is_alive_and_how_long_since_it_last_printed(log_lines) -> None:
    async def scenario() -> None:
        clock = Clock()
        call = ExecCallLog(command="quantize", clock=clock, heartbeat_interval_s=0.02)
        call.started(777)
        call.output(stdout=10)
        clock.now += 300
        await asyncio.sleep(0.07)
        clock.now += 300
        await asyncio.sleep(0.05)
        call.end(exit_code=0)

    asyncio.run(scenario())
    beats = _events(log_lines, "exec.heartbeat")
    assert len(beats) >= 2
    assert all(b["pid"] == 777 and b["id"] for b in beats)
    assert beats[0]["running_s"] == 300 and beats[0]["since_output_s"] == 300
    assert beats[-1]["running_s"] >= beats[0]["running_s"]  # a stuck command: since_output grows
    assert beats[0]["stdout_bytes"] == 10


def test_no_heartbeat_after_the_end(log_lines) -> None:
    async def scenario() -> int:
        call = ExecCallLog(command="x", heartbeat_interval_s=0.02)
        call.started(1)
        await asyncio.sleep(0.01)
        call.end(exit_code=0)
        before = len(_events(log_lines, "exec.heartbeat"))
        await asyncio.sleep(0.08)
        return len(_events(log_lines, "exec.heartbeat")) - before

    assert asyncio.run(scenario()) == 0


def test_a_short_call_writes_no_heartbeat(log_lines) -> None:
    async def scenario() -> None:
        call = ExecCallLog(command="x", heartbeat_interval_s=5)
        call.started(1)
        call.end(exit_code=0)
        await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert _events(log_lines, "exec.heartbeat") == []


def test_the_default_interval_is_five_minutes() -> None:
    from qai.platform.logging.exec_log import HEARTBEAT_INTERVAL_S

    assert HEARTBEAT_INTERVAL_S == 300.0


def test_starting_outside_an_event_loop_is_harmless(log_lines) -> None:
    call = ExecCallLog(command="x", heartbeat_interval_s=1)
    call.started(1)  # no running loop: no heartbeat task, and no error
    call.end(exit_code=0)
    assert len(_events(log_lines, "exec.end")) == 1


# ---- never breaks the call it observes -------------------------------------------------


def test_a_broken_logger_never_raises(monkeypatch) -> None:
    from qai.platform.logging import exec_log

    class Broken:
        def info(self, *a, **k):
            raise RuntimeError("disk full")

        warning = info

    monkeypatch.setattr(exec_log, "_log", Broken())
    call = ExecCallLog(command="x", heartbeat_interval_s=0)  # start fails inside, silently
    call.started(1)
    call.output(stdout=1)
    call.end(exit_code=0)  # and so does the end
    assert call.ended


@pytest.mark.parametrize("unit", ["a-", "a.", "a+", "a_", "x=", "authorization: ", "password"])
def test_masking_a_long_hostile_line_is_linear(unit: str) -> None:
    """A long run with no ``://`` and no secret used to be retried from every ``-`` (quadratic:
    40 KB took 4 s, on the event loop, for every exec.start). Quadrupling the input must not
    take 16x as long. Compared as a ratio with a generous bound, so a slow CI box does not
    flake it."""

    def best(n: int) -> float:
        text = unit * n
        runs = []
        for _ in range(3):
            t0 = time.perf_counter()
            redact_log_text(text)
            runs.append(time.perf_counter() - t0)
        return min(runs)

    # 2 000 / 8 000 repeats (4-16 KB): small enough that the OLD quadratic code still finishes
    # in a few seconds, so a regression FAILS the test instead of hanging the suite.
    small, large = best(2_000), best(8_000)  # 4x the input
    # linear -> ~4x the time, quadratic -> ~16x. 9x sits between with room on both sides.
    assert large < max(small * 9, 0.05), f"{unit!r}: {small:.4f}s -> {large:.4f}s for 4x input"
    assert large < 0.5  # and an absolute ceiling
