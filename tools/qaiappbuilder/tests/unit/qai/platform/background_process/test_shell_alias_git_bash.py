# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``background_process`` must refuse ``shell='sh'`` without Git Bash on Windows.

It used to fall back silently to cmd / PowerShell and run the POSIX command under
the wrong shell, while ``exec`` refused the same request.
"""

from __future__ import annotations

import asyncio

import pytest

from qai.platform.background_process import manager as mgr
from qai.platform.background_process.ports import ManagerError, ShellUnavailable
from qai.platform.background_process.tool_handlers import handle_background_process


def _no_git(monkeypatch):
    monkeypatch.setattr(mgr, "_resolve_portable_git_shell", lambda name: None)


@pytest.mark.parametrize("alias", ["sh", "bash"])
def test_windows_without_git_bash_raises(monkeypatch, alias):
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    _no_git(monkeypatch)
    with pytest.raises(ShellUnavailable) as ei:
        mgr._resolve_shell_alias(alias)
    msg = str(ei.value)
    # Same guidance as the exec tool: do not retry sh, use cmd / powershell.
    assert "shell='cmd'" in msg and "shell='powershell'" in msg
    assert "Do NOT retry" in msg


def test_shell_unavailable_is_a_manager_error():
    assert issubclass(ShellUnavailable, ManagerError)


@pytest.mark.parametrize("alias", ["sh", "bash"])
def test_windows_with_git_bash_returns_it(monkeypatch, alias):
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    monkeypatch.setattr(
        mgr, "_resolve_portable_git_shell", lambda name: r"C:\Program Files\Git\bin\bash.exe"
    )
    assert mgr._resolve_shell_alias(alias) == r"C:\Program Files\Git\bin\bash.exe"


@pytest.mark.parametrize("alias", ["sh", "bash"])
def test_posix_never_raises_and_uses_the_os_shell(monkeypatch, alias):
    # Linux / macOS have their own sh/bash: no Git Bash is needed or looked for.
    monkeypatch.setattr(mgr.sys, "platform", "linux")
    _no_git(monkeypatch)
    monkeypatch.setattr(mgr.shell_module, "acceptable", lambda: "/bin/sh")
    assert mgr._resolve_shell_alias(alias) == "/bin/sh"


@pytest.mark.parametrize("alias", [None, "", "auto"])
def test_auto_is_unchanged_without_git_bash(monkeypatch, alias):
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    _no_git(monkeypatch)
    monkeypatch.setattr(mgr.shell_module, "acceptable", lambda: "C:/pwsh.exe")
    assert mgr._resolve_shell_alias(alias) == "C:/pwsh.exe"


def test_cmd_and_powershell_do_not_need_git_bash(monkeypatch):
    monkeypatch.setattr(mgr.sys, "platform", "win32")
    _no_git(monkeypatch)
    monkeypatch.setattr(mgr.shutil, "which", lambda name: f"C:/Windows/{name}")
    assert mgr._resolve_shell_alias("cmd") == "C:/Windows/cmd.exe"
    assert mgr._resolve_shell_alias("powershell") == "C:/Windows/powershell.exe"


class _RaisingManager:
    """Minimal manager whose ``start`` raises what ``_launch`` now raises."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    async def start(self, _input):
        raise self._exc


def test_tool_layer_reports_a_distinct_error_code():
    out = asyncio.run(
        handle_background_process(
            {"action": "start", "command": "ls && echo hi", "shell": "sh"},
            manager=_RaisingManager(ShellUnavailable("no git bash")),
            session_id="s1",
        )
    )
    assert out["ok"] is False
    assert out["error_code"] == "shell_unavailable"
    assert out["message"] == "no git bash"


def test_other_manager_errors_keep_the_generic_code():
    out = asyncio.run(
        handle_background_process(
            {"action": "start", "command": "echo hi"},
            manager=_RaisingManager(ManagerError("boom")),
            session_id="s1",
        )
    )
    assert out["error_code"] == "manager_error"
