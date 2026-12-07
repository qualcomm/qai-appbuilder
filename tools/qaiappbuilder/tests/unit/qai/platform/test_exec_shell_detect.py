# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""exec shell auto-detection must read shell SYNTAX, not the text inside quoted strings.

Regression (2026-12-07): ``node -e "...getElementById('new-game')..."`` matched the Verb-Noun
cmdlet pattern (``New-Game``), was run by PowerShell ``-File``, and a failing node exited 0.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from qai.ai_coding.infrastructure.tools.handlers import exec as ex

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _no_portable_git(monkeypatch):
    # Keep the POSIX arm out of these cases: they are about the PowerShell-vs-cmd verdict.
    monkeypatch.setattr(ex, "_resolve_portable_git_shell", lambda *_a, **_k: None)


@pytest.mark.parametrize(
    "command",
    [
        "node -e \"document.getElementById('new-game').click()\"",
        "node -e 'x = \"get-data\"'",
        "python -c \"print('Set-Value')\"",
        'node -e "a(\'b\\\'-in c\')"',
        'echo "x -eq y"',
        "node -e \"console.log(/a$?/.test('a'))\"",  # ``$?`` in a regex is the program's
    ],
)
def test_text_inside_quotes_is_not_powershell_syntax(command):
    assert ex._detect_shell_type(command) == "cmd"


@pytest.mark.parametrize(
    "command",
    [
        "Get-ChildItem C:\\x",
        "Get-ChildItem 'C:\\x y' | Select-Object Name",
        "& 'C:\\a b\\x.exe' --v",
        "Write-Host \"$env:TEMP\"",
        "echo hi | Out-File x.txt",
        "if ($a -eq 1) { }",
        # ``$?`` outside quotes: cmd would hand ``--version;`` to node (exit 9)
        "node --version; if ($?) { node -e \"console.log(1)\" }",
        "npm test; if (-not $?) { exit 1 }",
    ],
)
def test_real_powershell_syntax_is_still_powershell(command):
    assert ex._detect_shell_type(command) == "powershell"


def test_quoted_string_stripper_empties_strings_and_handles_escapes():
    # both quote kinds become an empty string; an escaped quote does not end the string
    assert ex._strip_quoted_strings("a 'b c' \"d\\\"e\" f") == 'a "" "" f'


def test_wrapped_command_forwards_native_exit_code():
    wrapped = ex._wrap_powershell_command("node bad.js")
    assert wrapped.rstrip().endswith("{ exit $LASTEXITCODE }")
    assert "LASTEXITCODE=0" in wrapped
    # the alias-prelude-already-present branch is wrapped the same way
    pre = ex._wrap_powershell_command("Remove-Item Alias:ls; node bad.js")
    assert pre.rstrip().endswith("{ exit $LASTEXITCODE }")


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows PowerShell")
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('cmd /c exit 7', 7),
        ('cmd /c exit 0', 0),
        ('cmd /c exit 3; Write-Host done', 0),  # the LAST statement succeeded
        ('Write-Host hi', 0),
    ],
)
def test_powershell_file_mode_exit_code(command, expected, tmp_path):
    script = ex._write_powershell_script_temp(ex._wrap_powershell_command(command))
    try:
        # fixed argv, a script this test wrote itself; the same call shape exec uses
        proc = subprocess.run(  # noqa: S603
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",  # noqa: S607
             "-File", str(script)],
            capture_output=True,
            check=False,
        )
    finally:
        script.unlink(missing_ok=True)
    assert proc.returncode == expected
