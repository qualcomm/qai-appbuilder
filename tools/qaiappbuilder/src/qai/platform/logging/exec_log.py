# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The service-log record of one ``exec`` call: start, heartbeat, end.

Why this exists
---------------
``read`` / ``write`` / ``glob`` each leave a ``tool <name> <ms>ms | ...`` line in the log. A
chat ``exec`` left nothing: it runs through the streaming path in ``apps/api/di.py``, which
does not pass the wrapper that writes that line. So the one tool that spends minutes (a build,
a model conversion, an install) was the one a log could not explain: no command, no duration,
no exit code. A 23-minute quantisation was visible only as a silent gap.

What is written (all on the ``qai.exec`` logger, one line each)
----------------------------------------------------------------
``exec.start``      id, command (masked, one line, cut), cwd, timeout, shell
``exec.heartbeat``  id, pid, running_s, since_output_s   (only for a command that outlives
                    :data:`HEARTBEAT_INTERVAL_S`; tells "still working" from "stuck")
``exec.end``        id, outcome, exit_code, duration_ms, stdout_bytes, stderr_bytes
                    (+ ``stderr_tail`` when the call wrote to stderr: the first
                    :data:`STDERR_HEAD_CHARS` and last :data:`STDERR_TAIL_CHARS`
                    characters of stderr, masked, one line)

``id`` is a short random token shared by the three, so a ``grep`` for it gives the whole call.
``outcome`` is ``ok`` / ``failed`` (non-zero exit) / ``timeout`` / ``backgrounded`` /
``aborted`` / ``denied`` (the exec guard refused it) / ``error``. The command goes
through :func:`redact_command`.

Never breaks the call it observes: every method swallows its own errors.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import Callable
from typing import Any

from qai.platform.logging import get_logger
from qai.platform.logging.redact_command import redact_command

__all__ = [
    "HEARTBEAT_INTERVAL_S",
    "STDERR_HEAD_CHARS",
    "STDERR_TAIL_CHARS",
    "ExecCallLog",
    "classify_outcome",
]

#: A command that runs longer than this gets a heartbeat line every this many seconds.
HEARTBEAT_INTERVAL_S: float = 300.0

#: What a call that wrote to stderr leaves in the log: the FIRST ``STDERR_HEAD_CHARS`` and the LAST
#: ``STDERR_TAIL_CHARS`` characters. The cause sits at the bottom of a traceback / node dump, but
#: at the TOP of a tool that prints its error and then a long usage text (``git`` -> "not a git
#: repository" then 7 KB of options), so either end alone misses one of the two. A call with no
#: stderr logs none.
STDERR_HEAD_CHARS: int = 300
STDERR_TAIL_CHARS: int = 500
_STDERR_GAP = " [...] "

_log = get_logger("qai.exec")


def classify_outcome(
    *,
    exit_code: int | None,
    timed_out: bool = False,
    backgrounded: bool = False,
    aborted: bool = False,
    error: bool = False,
    denied: bool = False,
    benign: bool = False,
) -> str:
    """One word for how the call ended. The order is the order of precedence.

    ``benign``: the non-zero exit is a normal result (``grep`` found nothing)."""
    if denied:
        return "denied"
    if error:
        return "error"
    if aborted:
        return "aborted"
    if backgrounded:
        return "backgrounded"
    if timed_out:
        return "timeout"
    return "ok" if exit_code == 0 or benign else "failed"


class ExecCallLog:
    """Logs one exec call. Create it where the command is known, call :meth:`end` once."""

    def __init__(
        self,
        *,
        command: str,
        cwd: str | None = None,
        timeout: float | None = None,
        shell: str = "",
        agent_id: str = "",
        heartbeat_interval_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.call_id = secrets.token_hex(4)
        self._clock = clock
        self._started = clock()
        self._interval = (
            HEARTBEAT_INTERVAL_S if heartbeat_interval_s is None else heartbeat_interval_s
        )
        self._last_output = self._started
        self._stdout = 0
        self._stderr = 0
        self._stderr_head = ""
        self._stderr_tail = ""
        self._stderr_cut = False  # True once text fell between the head and the tail
        self._pid: int | None = None
        self._ended = False
        self._task: asyncio.Task[None] | None = None
        self._safe(
            "exec.start",
            command=redact_command(command),
            cwd=cwd or "",
            timeout_s=timeout if timeout else 0,
            shell=shell,
            agent=agent_id,
        )

    @property
    def ended(self) -> bool:
        """``True`` once :meth:`end` has logged (so a safety net can tell whether it is needed)."""
        return self._ended

    # -- recording ----------------------------------------------------------------------

    def started(self, pid: int | None) -> None:
        """The child exists. Starts the heartbeat (a no-op without a running loop)."""
        self._pid = pid
        if self._interval <= 0 or self._task is not None:
            return
        with contextlib.suppress(RuntimeError):
            self._task = asyncio.get_running_loop().create_task(self._beat())

    def output(self, *, stdout: int = 0, stderr: int = 0, stderr_text: str = "") -> None:
        """Bytes the child just wrote, and WHEN. Of stderr only the last few hundred characters
        are kept (``stderr_text``), to be logged if the call fails; stdout is never kept."""
        self._stdout += max(0, stdout)
        self._stderr += max(0, stderr)
        if stderr_text:
            room = STDERR_HEAD_CHARS - len(self._stderr_head)
            if room > 0:
                self._stderr_head += stderr_text[:room]
                stderr_text = stderr_text[room:]
            if stderr_text:
                merged = self._stderr_tail + stderr_text
                if len(merged) > STDERR_TAIL_CHARS:
                    self._stderr_cut = True
                self._stderr_tail = merged[-STDERR_TAIL_CHARS:]
        self._last_output = self._clock()

    def end(
        self,
        *,
        exit_code: int | None,
        timed_out: bool = False,
        backgrounded: bool = False,
        aborted: bool = False,
        denied: bool = False,
        benign: bool = False,
        error: BaseException | str | None = None,
    ) -> None:
        """Log the end once, stop the heartbeat. A second call does nothing."""
        if self._ended:
            return
        self._ended = True
        self._stop_heartbeat()
        outcome = classify_outcome(
            exit_code=exit_code,
            timed_out=timed_out,
            backgrounded=backgrounded,
            aborted=aborted,
            error=error is not None,
            denied=denied,
            benign=benign,
        )
        fields: dict[str, Any] = {
            "outcome": outcome,
            "exit_code": exit_code,
            "duration_ms": round((self._clock() - self._started) * 1000),
            "stdout_bytes": self._stdout,
            "stderr_bytes": self._stderr,
        }
        if error is not None:
            text = (
                f"{type(error).__name__}: {error}"
                if isinstance(error, BaseException)
                else str(error)
            )
            fields["error"] = redact_command(text)
        # Any call that wrote to stderr, not only a failed one: a call can exit 0 and still have
        # failed (a shell that swallows the child's exit code), and stderr is then the only trace.
        if self._stderr_head or self._stderr_tail:
            gap = _STDERR_GAP if self._stderr_cut else ""
            fields["stderr_tail"] = redact_command(
                self._stderr_head + gap + self._stderr_tail,
                max_chars=STDERR_HEAD_CHARS + STDERR_TAIL_CHARS + len(_STDERR_GAP),
            )
        emit = _log.info if outcome in ("ok", "backgrounded", "aborted") else _log.warning
        self._safe("exec.end", emit=emit, **fields)

    # -- heartbeat ----------------------------------------------------------------------

    async def _beat(self) -> None:
        try:
            while not self._ended:
                await asyncio.sleep(self._interval)
                if self._ended:
                    return
                now = self._clock()
                self._safe(
                    "exec.heartbeat",
                    pid=self._pid,
                    running_s=round(now - self._started),
                    since_output_s=round(now - self._last_output),
                    stdout_bytes=self._stdout,
                    stderr_bytes=self._stderr,
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a diagnostic never breaks the call
            return

    def _stop_heartbeat(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()

    # -- emit ---------------------------------------------------------------------------

    def _safe(
        self,
        event: str,
        *,
        emit: Callable[..., Any] | None = None,
        **fields: Any,
    ) -> None:
        try:
            (emit or _log.info)(event, id=self.call_id, **fields)
        except Exception:  # noqa: BLE001 - logging never breaks the logged call
            return
