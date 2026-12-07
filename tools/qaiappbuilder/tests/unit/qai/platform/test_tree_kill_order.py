# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""best_effort_tree_kill walks the subtree BEFORE it kills the parent.

``taskkill /T`` finds children through the parent PID. When the parent was
killed first, ``taskkill`` no longer saw them and a grandchild (``cmd.exe`` ->
``ping``, ``npx.CMD`` -> ``node``) kept running as an orphan.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from qai.platform.process import tree_kill


class _FakeProc:
    pid = 4242
    returncode = None

    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    def kill(self) -> None:
        self._calls.append("kill")


def test_subtree_is_walked_before_the_parent_is_killed(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(tree_kill, "_taskkill_tree", lambda pid: calls.append(f"taskkill:{pid}"))
    tree_kill.best_effort_tree_kill(_FakeProc(calls))  # type: ignore[arg-type]
    assert calls == ["taskkill:4242", "kill"]


def test_a_parent_that_already_exited_is_not_an_error(monkeypatch) -> None:
    monkeypatch.setattr(tree_kill, "_taskkill_tree", lambda pid: None)

    class _Gone(_FakeProc):
        def kill(self) -> None:
            raise ProcessLookupError

    tree_kill.best_effort_tree_kill(_Gone([]))  # type: ignore[arg-type]


def _child_pids(ppid: int) -> list[int]:
    out = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "powershell",
            "-NoProfile",
            "-Command",
            f"(Get-CimInstance Win32_Process -Filter 'ParentProcessId={ppid}').ProcessId",
        ],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    return [int(x) for x in out if x.isdigit()]


def _alive(pid: int) -> bool:
    out = subprocess.run(  # noqa: S603
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return str(pid) in out


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process tree")
def test_a_grandchild_does_not_survive_terminate_process_tree() -> None:
    async def scenario() -> tuple[list[int], list[int]]:
        proc = await asyncio.create_subprocess_exec("cmd.exe", "/c", "ping -n 60 127.0.0.1 >NUL")
        kids: list[int] = []
        for _ in range(20):  # wait for cmd.exe to start its child
            await asyncio.sleep(0.25)
            kids = _child_pids(proc.pid)
            if kids:
                break
        await tree_kill.terminate_process_tree(proc)
        await asyncio.sleep(0.5)
        return [k for k in kids if _alive(k)], kids

    survivors, kids = asyncio.run(scenario())
    for pid in survivors:  # never leave our own test process behind
        subprocess.run(  # noqa: S603
            ["taskkill", "/F", "/PID", str(pid)],  # noqa: S607
            capture_output=True,
            check=False,
        )
    assert kids, "cmd.exe never started its child"
    assert survivors == []
