# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLC0415, PLR0911 - ported runtime: lazy imports break import cycles between the skill modules; one exit per outcome
"""Confirmation gate for operations that change QSC data.

Adding CRs to a request and creating a Standard Request go through two stages:
``prepare`` registers the operation and returns a short-lived token; ``execute``
runs it. The extension exposes ``prepare`` to the model and ``execute`` only to a
button the user clicks, so the model alone can never complete a write.

Guarantees kept here:

* a token expires after :data:`CONFIRM_TTL` seconds;
* a token belongs to the conversation that prepared it and is refused anywhere
  else (a second chat tab, another user of the same app);
* a token runs at most once: a second click, or a click while the first run is
  still going, is refused instead of submitting twice;
* a write is never retried automatically (the caller reports an unknown outcome
  and asks the user to check QSC first).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import log

CONFIRM_TTL = 300  # seconds a prepared operation stays valid

STATE_PENDING = "pending"
STATE_RUNNING = "running"
STATE_EXECUTED = "executed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"
STATE_EXPIRED = "expired"


@dataclass
class ConfirmContext:
    """One prepared write operation."""

    token: str
    operation: str
    summary: str
    execute_fn: Callable[[], Any]
    conversation_id: str = ""
    state: str = STATE_PENDING
    created_at: float = field(default_factory=time.time)
    executed_at: float = 0.0
    result: Any = None
    error: str = ""

    @property
    def is_expired(self) -> bool:
        return (time.time() - self.created_at) > CONFIRM_TTL

    @property
    def remaining_seconds(self) -> int:
        return max(0, int(CONFIRM_TTL - (time.time() - self.created_at)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "operation": self.operation,
            "state": self.state,
            "remaining_s": self.remaining_seconds,
            "has_result": self.result is not None,
        }


_lock = threading.Lock()
_contexts: dict[str, ConfirmContext] = {}


def _result(ok: bool, message: str, data: Any = None):
    from .skills.st_skills import SkillResult

    return SkillResult(ok=ok, data=data, message=message)


def _expire_old() -> None:
    """Mark stale pending contexts expired and drop old finished ones (lock held)."""
    now = time.time()
    for token, ctx in list(_contexts.items()):
        if ctx.state == STATE_PENDING and ctx.is_expired:
            ctx.state = STATE_EXPIRED
        if ctx.state != STATE_RUNNING and (now - ctx.created_at) > CONFIRM_TTL * 6:
            del _contexts[token]


def get_context(token: str) -> ConfirmContext | None:
    with _lock:
        return _contexts.get(token)


def pending_for(conversation_id: str) -> list[ConfirmContext]:
    """Pending, unexpired operations prepared in ``conversation_id`` (newest first)."""
    with _lock:
        _expire_old()
        found = [
            c
            for c in _contexts.values()
            if c.state == STATE_PENDING and c.conversation_id == conversation_id
        ]
    return sorted(found, key=lambda c: c.created_at, reverse=True)


def prepare(
    operation: str,
    summary: str,
    execute_fn: Callable[[], Any],
    *,
    conversation_id: str = "",
) -> ConfirmContext:
    """Register a write operation and return its context (token + summary)."""
    ctx = ConfirmContext(
        token=uuid.uuid4().hex[:8],
        operation=operation,
        summary=summary,
        execute_fn=execute_fn,
        conversation_id=conversation_id,
    )
    with _lock:
        _expire_old()
        _contexts[ctx.token] = ctx
    log.info("prepared token=%s operation=%s", ctx.token, operation)
    return ctx


def execute(token: str, *, conversation_id: str = ""):
    """Run a prepared operation. Called only from the user's confirm button."""
    with _lock:
        ctx = _contexts.get(token)
        if ctx is None:
            return _result(
                False, f"Confirmation code '{token}' was not found. Prepare the operation again."
            )
        if ctx.conversation_id and ctx.conversation_id != conversation_id:
            log.warning("token=%s refused: prepared in another conversation", token)
            return _result(
                False, "This confirmation belongs to a different conversation and was not run."
            )
        if ctx.state == STATE_PENDING and ctx.is_expired:
            ctx.state = STATE_EXPIRED
        if ctx.state == STATE_EXPIRED:
            return _result(
                False,
                f"The confirmation expired ({CONFIRM_TTL // 60} minutes). Ask for the operation "
                f"again.",
            )
        if ctx.state == STATE_RUNNING:
            return _result(False, "This operation is already running. Wait for it to finish.")
        if ctx.state == STATE_EXECUTED:
            prior = ctx.result.message if ctx.result is not None else ""
            return _result(
                False,
                "This operation was already submitted; it was not run again. " + prior,
                data=getattr(ctx.result, "data", None),
            )
        if ctx.state == STATE_CANCELLED:
            return _result(False, "This operation was cancelled.")
        if ctx.state == STATE_FAILED:
            return _result(
                False,
                "This operation failed earlier and is not retried automatically. "
                "Check QSC for its state, then prepare it again if needed.",
            )
        ctx.state = STATE_RUNNING

    log.info("executing token=%s operation=%s", token, ctx.operation)
    try:
        result = ctx.execute_fn()
    except Exception as exc:  # noqa: BLE001 - a failed write must be reported, never raised
        with _lock:
            ctx.state = STATE_FAILED
            ctx.error = str(exc)
        log.error("token=%s failed: %s", token, type(exc).__name__)
        return _result(
            False,
            f"The operation failed with an error ({exc}). Its outcome is unknown: "
            "check QSC before preparing it again.",
        )

    with _lock:
        ctx.state = STATE_EXECUTED
        ctx.executed_at = time.time()
        ctx.result = result
    log.info("token=%s finished ok=%s", token, bool(getattr(result, "ok", False)))
    return result


def cancel(token: str, *, conversation_id: str = ""):
    """Cancel a pending operation."""
    with _lock:
        ctx = _contexts.get(token)
        if ctx is None:
            return _result(False, f"Confirmation code '{token}' was not found.")
        if ctx.conversation_id and ctx.conversation_id != conversation_id:
            return _result(False, "This confirmation belongs to a different conversation.")
        if ctx.state != STATE_PENDING:
            return _result(False, f"This operation cannot be cancelled (state: {ctx.state}).")
        ctx.state = STATE_CANCELLED
    log.info("cancelled token=%s", token)
    return _result(True, "The operation was cancelled.")


def format_confirm_prompt(ctx: ConfirmContext) -> str:
    """The text the model shows the user after preparing an operation.

    It points at the confirm button: the user does not type a code, and the model
    has no tool that can confirm.
    """
    minutes, seconds = divmod(ctx.remaining_seconds, 60)
    ttl = f"{minutes} min {seconds} s" if minutes else f"{seconds} s"
    return (
        f"## Ready to run: {ctx.operation}\n\n"
        f"{ctx.summary}\n\n"
        "---\n"
        "This changes data in QSC and cannot be undone automatically.\n\n"
        "To run it, click the **Confirm QSC write** button under the input box. "
        "To drop it, click **Cancel QSC write** or ignore this message.\n\n"
        f"(Valid for {ttl}.)"
    )
