# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

import pytest

from qai.platform.background_process.shell import nul_redirects_to_dev_null as f


@pytest.mark.parametrize(
    ("cmd", "want"),
    [
        ("del x 2>nul && echo ok", "del x 2>/dev/null && echo ok"),
        ("dir /s /b C:/WoS_AI/samples 2>nul", "dir /s /b C:/WoS_AI/samples 2>/dev/null"),
        ("cmd >nul 2>&1 && x", "cmd >/dev/null 2>&1 && x"),
        ("a > nul", "a > /dev/null"),
        ("a >NUL", "a >/dev/null"),
        ("a 2>> nul", "a 2>> /dev/null"),
        ("a &>nul", "a &>/dev/null"),
        ("x 2>nul || y 2>nul", "x 2>/dev/null || y 2>/dev/null"),
    ],
)
def test_rewrites_cmd_null_device(cmd: str, want: str) -> None:
    assert f(cmd) == want


@pytest.mark.parametrize(
    "cmd",
    [
        'echo "2>nul" && true',
        "echo '2>nul' && true",
        "cat nul.txt && true",
        "x > nullable && y",
        "x 2>nul.log && y",
        "x >/dev/null && y",
        "x > C:/tmp/nul && y",
        "no redirect here",
        "",
    ],
)
def test_leaves_everything_else_alone(cmd: str) -> None:
    assert f(cmd) == cmd


def test_heredoc_body_untouched_but_outside_is_rewritten() -> None:
    cmd = "python - <<'PY'\nprint('2>nul')\nos.system('a 2>nul')\nPY\nrm x 2>nul && echo done"
    want = "python - <<'PY'\nprint('2>nul')\nos.system('a 2>nul')\nPY\nrm x 2>/dev/null && echo done"
    assert f(cmd) == want


def test_bash_argv_uses_dev_null() -> None:
    from qai.platform.background_process.shell import args

    tail = args("bash", "del x 2>nul && echo ok", "/tmp")
    assert tail[-1] == "del x 2>/dev/null && echo ok"


def test_cmd_and_powershell_argv_keep_nul() -> None:
    from qai.platform.background_process.shell import args

    assert "2>nul" in args("cmd.exe", "del x 2>nul", "")[-1]


def test_sh_argv_of_exec_tool_uses_dev_null(monkeypatch) -> None:
    from qai.ai_coding.infrastructure.tools.handlers import exec as E

    monkeypatch.setattr(E.sys, "platform", "win32")
    monkeypatch.setattr(E, "_resolve_portable_git_shell", lambda name: "C:/git/bin/sh.exe")
    argv, _ = E._select_shell("del x 2>nul && echo ok", "sh")
    assert argv[0] == "C:/git/bin/sh.exe"
    assert "2>nul" not in argv[-1] and "/dev/null" in argv[-1]
