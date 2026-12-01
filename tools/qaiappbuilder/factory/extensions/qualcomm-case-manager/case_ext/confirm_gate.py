# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Two-stage confirmation gate for writes to the Case system.

``prepare`` registers an operation and returns a short-lived random token;
``execute`` runs it. Only the Submit dialog's routes reach either, and the
assistant has no tool for them, so the model alone can never complete a write.

* a token expires after :data:`CONFIRM_TTL` seconds;
* a token runs at most once (a second click, or a click while running, is refused);
* a write is never retried automatically: the outcome of a failure is unknown.

Messages are :class:`~.messages.Msg` / :class:`~.messages.Lines` objects (or plain
text), rendered in the dialog's language by the route that returns them.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import log
from .messages import Msg

CONFIRM_TTL = 300

PENDING, RUNNING, EXECUTED, FAILED, CANCELLED, EXPIRED = (
    "pending",
    "running",
    "executed",
    "failed",
    "cancelled",
    "expired",
)


@dataclass
class Result:
    ok: bool
    message: Any  # str, Msg or Lines
    data: Any = None


@dataclass
class Pending:
    token: str
    operation: Any  # str or Msg
    summary: Any  # str, Msg or Lines
    execute_fn: Callable[[], Result]
    state: str = PENDING
    created_at: float = field(default_factory=time.time)
    result: Result | None = None

    @property
    def remaining_seconds(self) -> int:
        return max(0, int(CONFIRM_TTL - (time.time() - self.created_at)))


_lock = threading.Lock()
_items: dict[str, Pending] = {}


def _expire_old() -> None:
    now = time.time()
    for token, item in list(_items.items()):
        if item.state == PENDING and now - item.created_at > CONFIRM_TTL:
            item.state = EXPIRED
        if item.state != RUNNING and now - item.created_at > CONFIRM_TTL * 6:
            del _items[token]


def get(token: str) -> Pending | None:
    with _lock:
        return _items.get(token)


def prepare(operation: Any, summary: Any, execute_fn: Callable[[], Result]) -> Pending:
    item = Pending(uuid.uuid4().hex, operation, summary, execute_fn)
    with _lock:
        _expire_old()
        _items[item.token] = item
    # the confirmation id is what lets a write run, so it is never logged
    log.info("prepared a confirmation for: %s", operation)
    return item


_REFUSALS = {
    EXPIRED: "The confirmation expired. Check the draft again.",
    RUNNING: "This operation is already running. Wait for it to finish.",
    EXECUTED: "This operation was already submitted; it was not run again.",
    CANCELLED: "This operation was cancelled.",
    FAILED: "This operation failed earlier and is not retried automatically. "
    "Check the case on the server first.",
}


def execute(token: str) -> Result:
    with _lock:
        item = _items.get(token)
        if item is None:
            return Result(False, Msg("This confirmation was not found. Check the draft again."))
        if item.state == PENDING and time.time() - item.created_at > CONFIRM_TTL:
            item.state = EXPIRED
        refusal = _REFUSALS.get(item.state)
        if refusal:
            return Result(False, Msg(refusal), getattr(item.result, "data", None))
        item.state = RUNNING
    log.info("executing: %s", item.operation)
    try:
        result = item.execute_fn()
    except Exception as exc:  # noqa: BLE001 - a failed write is reported, never raised
        with _lock:
            item.state = FAILED
        log.error("%s failed: %s", item.operation, type(exc).__name__)
        return Result(
            False,
            Msg(
                "The operation failed ({kind}). Its outcome is unknown: "
                "check the case on the server before trying again.",
                kind=type(exc).__name__,
            ),
        )
    with _lock:
        item.state = EXECUTED
        item.result = result
    log.info("%s finished, ok=%s", item.operation, result.ok)
    return result


def cancel(token: str) -> Result:
    with _lock:
        item = _items.get(token)
        if item is None:
            return Result(False, Msg("This confirmation was not found."))
        if item.state != PENDING:
            return Result(
                False,
                Msg("This operation cannot be cancelled (state: {state}).", state=item.state),
            )
        item.state = CANCELLED
    log.info("cancelled: %s", item.operation)
    return Result(True, Msg("The operation was cancelled."))
