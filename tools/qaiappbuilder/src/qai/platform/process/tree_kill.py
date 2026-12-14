# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Cross-context process-tree teardown helper (platform shared kernel).

Several bounded contexts spawn a child process that itself fork/execs real
worker processes — a shell running a user command, a ``rg`` search, a streamed
exec engine. ``proc.kill()`` only signals the DIRECT child, so a command that
spawned grandchildren leaves them orphaned on timeout / cancel / stop. This
module is the SINGLE place that implements the subtree teardown so every
context shares one implementation rather than re-inventing it:

* :func:`best_effort_tree_kill` — synchronous: walk the child tree first
  (Windows ``taskkill /F /T /PID``; POSIX ``killpg(SIGKILL)`` when the child
  leads its own process group) and then FORCE-kill the direct child
  (``proc.kill()``). This is the immediate hard kill used from a synchronous
  drain loop where there is no event loop to await a grace period — it does
  NOT do the graceful ladder.
* :func:`terminate_process_tree` — async: a SIGTERM→grace→SIGKILL ladder plus a
  reap (``await proc.wait()``) so a well-behaved child gets a chance to flush /
  clean up temp files before being force-killed, and the OS does not keep a
  zombie / leave the transport open. Idempotent and never raises.

It lives under ``qai.platform.*`` (the shared kernel), NOT under any single
context, so ``qai.ai_coding`` and ``qai.tools`` can both import it without
crossing the ``context-isolation`` import-linter contract (a context importing
another context would break the 17 layered contracts).

Graceful teardown ladder (async path): the most common reason to kill a child
here is a timeout / user Stop on a long-running command. Sending an immediate
SIGKILL denies a well-behaved child the chance to flush buffers, write a partial
result, or remove a temp file. So :func:`terminate_process_tree` first asks the
child to exit gracefully and only escalates to a hard kill after a short grace
period (:data:`_GRACE_KILL_AFTER_SECONDS`):

* **POSIX** — SIGTERM → wait the grace period → if still alive, SIGKILL. When
  the child leads its own process group (spawned with
  ``start_new_session=True``, as the exec tools do), each signal goes to the
  WHOLE group via ``os.killpg`` so ``bash -c "python x.py"`` does not leave the
  python running after Stop. The group step is guarded
  (:func:`_posix_killpg_if_leader`): it only fires when ``getpgid(pid) == pid``
  and that group is not our own, so a child that shares the server's group is
  never group-killed and we can never signal ourselves. Otherwise the ladder
  falls back to the direct child only (``proc.terminate()`` / ``proc.kill()``).
  Grandchildren that call ``setsid`` themselves leave the group and are not
  reached.
* **Windows** — ``taskkill /F /T /PID`` walks and FORCE-kills the whole tree in
  one step. There is no softer Windows tree signal, so the ladder collapses to a
  single force step (no SIGTERM-equivalent grace stage).

"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys

from qai.platform.logging import get_logger

__all__ = ["best_effort_tree_kill", "terminate_process_tree"]

_log = get_logger(__name__)

# Grace period for the reap ``proc.wait()`` after a kill before we give up.
_REAP_TIMEOUT_SECONDS = 5.0
# Grace period after a graceful SIGTERM before escalating to a force SIGKILL
# (POSIX async ladder). Generous enough for a well-behaved child to flush /
# clean up, short enough that a hung child is force-killed promptly. Mirrors the
# search track's ``_RG_FORCE_KILL_AFTER_SECONDS`` so the timing skeleton is the
# same across contexts.
_GRACE_KILL_AFTER_SECONDS = 3.0


def _sigkill() -> int:
    """``signal.SIGKILL`` (absent on Windows, where the group step is a no-op)."""
    return int(getattr(signal, "SIGKILL", 9))


def _taskkill_tree(pid: int | None) -> None:
    """Windows ``taskkill /F /T /PID`` subtree kill (best-effort, never raises).

    POSIX is a no-op here; :func:`_posix_killpg_if_leader` handles the group.
    """
    if sys.platform != "win32":  # POSIX: see _posix_killpg_if_leader
        return
    if pid is None:
        return
    try:
        subprocess.run(  # noqa: S603 — fixed argv, no shell; pid is an int
            ["taskkill", "/F", "/T", "/PID", str(int(pid))],  # noqa: S607
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        _log.debug("process.tree_kill.taskkill_failed", pid=pid)


def _posix_killpg_if_leader(pid: int | None, sig: int) -> None:
    """POSIX: send ``sig`` to ``pid``'s process group iff that is safe.

    Acts only when ``pid`` leads its own group (``getpgid(pid) == pid``, i.e.
    it was spawned with ``start_new_session=True``) AND that group is not the
    caller's own (``!= os.getpgrp()``), so we can never signal ourselves or the
    server's siblings. Any other case does nothing extra; the caller still
    signals the direct child. Windows is a no-op. Never raises.
    """
    if sys.platform == "win32" or pid is None:
        return
    try:
        pgid = os.getpgid(pid)
        if pgid != pid or pgid == os.getpgrp():
            return
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        _log.debug("process.tree_kill.killpg_failed", pid=pid, sig=int(sig))


def best_effort_tree_kill(proc: asyncio.subprocess.Process) -> None:
    """Kill ``proc`` AND its child subtree (synchronous, best-effort).

    Signals the direct child via ``proc.kill()`` and first takes down the
    child tree — on Windows via ``taskkill /F /T /PID``, on POSIX via
    ``killpg(SIGKILL)`` when the child leads its own process group — so a
    grandchild process is not orphaned. Never raises: a process that already exited (``ProcessLookup
    Error`` / ``OSError``) is treated as done. Safe to call more than once.

    Use this from a synchronous context (e.g. inside a drain loop) where an
    immediate, non-awaiting kill is needed. For an awaited kill-and-reap use
    :func:`terminate_process_tree`.
    """
    # Walk the subtree FIRST, while the parent is still alive: ``taskkill /T``
    # finds children through the parent PID, so once ``proc.kill()`` has ended
    # the parent it can no longer see them and they are orphaned (seen with a
    # ``cmd.exe`` -> ``ping`` / ``npx.CMD`` -> ``node`` chain).
    _taskkill_tree(proc.pid)
    # POSIX equivalent: SIGKILL the child's process group (only if it leads
    # one that is not ours) while the leader still exists.
    _posix_killpg_if_leader(proc.pid, _sigkill())
    # already exited / not yet started — best-effort
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


async def terminate_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill ``proc``'s subtree gracefully then reap it (async, idempotent).

    Runs the SIGTERM→grace→SIGKILL ladder (see the module docstring) and then
    awaits ``proc.wait()`` so the child is reaped (no zombie, transport closed).
    A process that has already exited (``returncode is not None``) is a no-op.
    Never raises.

    * **POSIX** — SIGTERM to the child's process group (when it leads one) and
      ``proc.terminate()``; if the child has not exited within
      :data:`_GRACE_KILL_AFTER_SECONDS`, escalate to
      :func:`best_effort_tree_kill` (SIGKILL, group then child). A child that exits on the SIGTERM
      is never hard-killed, so it can flush / clean up.
    * **Windows** — there is no softer tree signal, so we go straight to
      :func:`best_effort_tree_kill` (``taskkill /F /T``), the single force step.

    Cancellation note: callers that run this from a ``finally`` / async
    generator ``finally`` that may itself be re-cancelled should wrap the call
    in :func:`asyncio.shield` (so a second cancel cannot interrupt the reap and
    orphan the child) and then re-raise. This function deliberately does NOT
    shield internally — shielding is the caller's policy decision, and a caller
    that simply wants a best-effort reap on the happy path should not pay for a
    shield it does not need.
    """
    if proc.returncode is not None:
        return

    if sys.platform == "win32":
        # No softer Windows tree signal — force-kill the whole tree in one step.
        best_effort_tree_kill(proc)
    else:
        # POSIX graceful ladder: ask the child to exit, give it a grace period,
        # only then force-kill. SIGTERM the whole group first (no-op unless the
        # child leads its own group), then the direct child.
        _posix_killpg_if_leader(proc.pid, signal.SIGTERM)
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.terminate()
        try:
            await asyncio.wait_for(
                proc.wait(), timeout=_GRACE_KILL_AFTER_SECONDS
            )
            return  # exited on SIGTERM — graceful, no force kill, already reaped
        except asyncio.TimeoutError:
            # Still alive after the grace period — escalate to a force kill.
            best_effort_tree_kill(proc)
        except ProcessLookupError:
            return

    try:
        await asyncio.wait_for(proc.wait(), timeout=_REAP_TIMEOUT_SECONDS)
    except (asyncio.TimeoutError, ProcessLookupError):
        pass
    except Exception:  # noqa: BLE001 — last-resort reap, never propagate
        _log.debug("process.tree_kill.reap_failed", pid=proc.pid)
