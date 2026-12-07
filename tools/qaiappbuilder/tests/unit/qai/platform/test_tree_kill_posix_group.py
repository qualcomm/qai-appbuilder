# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""On POSIX the tree kill takes down the child's whole process group.

The exec tools spawn with ``start_new_session=True`` so ``bash -c "python
x.py"`` leads its own group; Stop / timeout must kill the python too, not just
the shell. The group step only fires for a group leader that is not our own
group, so it can never signal the server itself.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from qai.platform.process import tree_kill

_SIGKILL = int(getattr(signal, "SIGKILL", 9))
_OUR_PGRP = 1000


class _FakeProc:
    def __init__(self, pid: int, calls: list[str], *, exits_on_term: bool = True) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self._calls = calls
        self._exits_on_term = exits_on_term

    def kill(self) -> None:
        self._calls.append("kill")
        self.returncode = -9

    def terminate(self) -> None:
        self._calls.append("terminate")
        if self._exits_on_term:
            self.returncode = -15

    async def wait(self) -> int:
        while self.returncode is None:
            await asyncio.sleep(0.01)
        return self.returncode


def _posix(
    monkeypatch: pytest.MonkeyPatch, calls: list[str], *, pgid_of=None, killpg_exc=None
) -> None:
    """Pretend to be POSIX with controllable process-group primitives."""
    monkeypatch.setattr(tree_kill.sys, "platform", "linux")
    monkeypatch.setattr(tree_kill, "_taskkill_tree", lambda pid: None)

    def getpgid(pid: int) -> int:
        return pgid_of(pid) if pgid_of is not None else pid

    def killpg(pgid: int, sig: int) -> None:
        calls.append(f"killpg:{pgid}:{int(sig)}")
        if killpg_exc is not None:
            raise killpg_exc

    monkeypatch.setattr(tree_kill.os, "getpgid", getpgid, raising=False)
    monkeypatch.setattr(tree_kill.os, "getpgrp", lambda: _OUR_PGRP, raising=False)
    monkeypatch.setattr(tree_kill.os, "killpg", killpg, raising=False)


def test_group_leader_gets_sigkill_to_the_group_before_the_parent(monkeypatch) -> None:
    calls: list[str] = []
    _posix(monkeypatch, calls)
    tree_kill.best_effort_tree_kill(_FakeProc(4242, calls))  # type: ignore[arg-type]
    assert calls == [f"killpg:4242:{_SIGKILL}", "kill"]


async def test_terminate_ladder_sends_sigterm_to_the_group(monkeypatch) -> None:
    calls: list[str] = []
    _posix(monkeypatch, calls)
    await tree_kill.terminate_process_tree(_FakeProc(4242, calls))  # type: ignore[arg-type]
    assert calls == [f"killpg:4242:{int(signal.SIGTERM)}", "terminate"]


async def test_terminate_ladder_escalates_to_group_sigkill(monkeypatch) -> None:
    calls: list[str] = []
    _posix(monkeypatch, calls)
    monkeypatch.setattr(tree_kill, "_GRACE_KILL_AFTER_SECONDS", 0.05)
    proc = _FakeProc(4242, calls, exits_on_term=False)
    await tree_kill.terminate_process_tree(proc)  # type: ignore[arg-type]
    assert calls == [
        f"killpg:4242:{int(signal.SIGTERM)}",
        "terminate",
        f"killpg:4242:{_SIGKILL}",
        "kill",
    ]


def test_non_leader_gets_no_killpg(monkeypatch) -> None:
    calls: list[str] = []
    _posix(monkeypatch, calls, pgid_of=lambda pid: 777)
    tree_kill.best_effort_tree_kill(_FakeProc(4242, calls))  # type: ignore[arg-type]
    assert calls == ["kill"]


def test_process_in_our_own_group_gets_no_killpg(monkeypatch) -> None:
    calls: list[str] = []
    _posix(monkeypatch, calls)
    # Leader of a group that happens to be ours: never signal our own group.
    tree_kill.best_effort_tree_kill(_FakeProc(_OUR_PGRP, calls))  # type: ignore[arg-type]
    assert calls == ["kill"]


@pytest.mark.parametrize("exc", [ProcessLookupError(), PermissionError(), OSError("boom")])
def test_killpg_errors_are_swallowed(monkeypatch, exc: OSError) -> None:
    calls: list[str] = []
    _posix(monkeypatch, calls, killpg_exc=exc)
    tree_kill.best_effort_tree_kill(_FakeProc(4242, calls))  # type: ignore[arg-type]
    assert calls == [f"killpg:4242:{_SIGKILL}", "kill"]


@pytest.mark.parametrize("exc", [ProcessLookupError(), PermissionError(), OSError("boom")])
def test_getpgid_errors_are_swallowed(monkeypatch, exc: OSError) -> None:
    calls: list[str] = []

    def bad(pid: int) -> int:
        raise exc

    _posix(monkeypatch, calls, pgid_of=bad)
    tree_kill.best_effort_tree_kill(_FakeProc(4242, calls))  # type: ignore[arg-type]
    assert calls == ["kill"]


def test_windows_never_touches_process_groups(monkeypatch) -> None:
    calls: list[str] = []
    _posix(monkeypatch, calls)
    monkeypatch.setattr(tree_kill.sys, "platform", "win32")
    tree_kill.best_effort_tree_kill(_FakeProc(4242, calls))  # type: ignore[arg-type]
    assert calls == ["kill"]


def _alive(pid: int) -> bool:
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        try:
            # A reaped-by-init zombie still has an entry; state "Z" is dead.
            return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _group_members(pgid: int) -> list[int]:
    out = subprocess.run(  # noqa: S603
        ["pgrep", "-g", str(pgid)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return [int(x) for x in out.stdout.split()]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.parametrize("graceful", [False, True])
async def test_real_grandchild_is_killed_with_the_group(graceful: bool) -> None:
    proc = await asyncio.create_subprocess_exec(
        "sh",
        "-c",
        "sleep 60 & wait",
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 5
        grandchildren: list[int] = []
        while time.monotonic() < deadline:
            grandchildren = [p for p in _group_members(proc.pid) if p != proc.pid]
            if grandchildren:
                break
            await asyncio.sleep(0.05)
        assert grandchildren, "sleep grandchild never appeared"

        if graceful:
            await tree_kill.terminate_process_tree(proc)
        else:
            tree_kill.best_effort_tree_kill(proc)
            await asyncio.wait_for(proc.wait(), timeout=5)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(_alive(p) for p in grandchildren):
            await asyncio.sleep(0.05)
        assert not any(_alive(p) for p in grandchildren)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
