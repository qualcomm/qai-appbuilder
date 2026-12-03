# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Service-log lines for one sub-agent run: start, one line per round, one end.

A sub-agent runs its own loop of model rounds, but the log only said it started
(``chat.agent_tool.iter_events.start``) and, per round, one line of token bookkeeping
(``chat.diag.subagent_usage``). How many rounds it took, which tools it asked for, how
long it ran, what it cost and how it ended were not in the log: a parent turn that sat
for 20 minutes on a sub-agent could not be explained.

    subagent.start  subagent_id=.. subagent_type=explore model=.. depth=1
    subagent.round  subagent_id=.. round=3 duration_ms=8120 tools=['read x2'] finish=tool_calls
    subagent.end    subagent_id=.. outcome=ok rounds=5 tool_calls=9 duration_ms=41230

``subagent.round`` has the shape of the main agent's ``chat.round`` (same helper) plus
``subagent_id``, so one filter finds a run's rounds. ``subagent.end`` is written exactly
once per run, including a run cancelled by a parent Stop (``outcome=cancelled``); it is a
WARNING when the run failed.

Shape only: no prompt, no model text, no tool arguments. Never raises.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from qai.platform.logging import get_logger
from qai.platform.logging.redact_command import redact_command
from qai.platform.logging.round_log import log_round

__all__ = ["OUTCOMES", "SubAgentRunLog"]

_log = get_logger("qai.chat.subagent")

#: ``subagent.end`` outcomes. ``ok`` finished; ``incomplete`` hit the round ceiling;
#: ``stopped`` was ended by a guard (no progress / token budget); ``interrupted`` the user
#: stopped it; ``cancelled`` the parent went away before it finished; ``error`` a round failed.
OUTCOMES = ("ok", "incomplete", "stopped", "interrupted", "cancelled", "error")
_FAILED = frozenset({"error"})

#: Usage keys summed over the run's rounds for the end line (what the run cost).
_USAGE_KEYS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_read_tokens",
    "reasoning_tokens",
)

_ERROR_CHARS = 200


def _ms() -> int:
    return int(time.monotonic() * 1000)


class SubAgentRunLog:
    """Collects one run's numbers and writes its lines. Every method swallows its errors."""

    __slots__ = (
        "_ended",
        "_fields",
        "_now",
        "_open",
        "_rounds",
        "_started",
        "_tool_calls",
        "_usage",
    )

    def __init__(
        self,
        *,
        conversation_id: str | None,
        tab_id: str | None,
        agent_index: int = 0,
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        self._now = now_ms or _ms
        self._started = self._now()
        self._fields: dict[str, Any] = {
            "subagent_id": None,
            "conversation_id": conversation_id,
            "tab_id": tab_id,
            "agent_index": agent_index,
        }
        self._rounds = 0
        self._tool_calls = 0
        self._usage: dict[str, int] = {}
        #: The round in flight: number, start, the box the transport reports the sent model in.
        self._open: dict[str, Any] | None = None
        self._ended = False

    # ── identity ────────────────────────────────────────────────────────────
    def start(
        self,
        *,
        subagent_id: str | None,
        subagent_type: str | None,
        model: str | None,
        depth: int | None = None,
        parent_subagent_id: str | None = None,
        resumed: bool = False,
        max_rounds: int | None = None,
    ) -> None:
        """Known once the session resolved: write ``subagent.start``."""
        try:
            self._fields.update(
                subagent_id=subagent_id,
                subagent_type=subagent_type,
                model=model or "",
            )
            line: dict[str, Any] = {**self._fields, "depth": depth, "max_rounds": max_rounds}
            if parent_subagent_id:
                line["parent_subagent_id"] = parent_subagent_id
            if resumed:
                line["resumed"] = True
            _log.info("subagent.start", **line)
        except Exception:  # noqa: BLE001 - never break the run
            return

    # ── rounds ──────────────────────────────────────────────────────────────
    def round_opened(self, round_no: int) -> dict[str, Any]:
        """Mark a round as started; returns the box to put in the request's ``extra``
        (``__sent_model_out__``) so the transport can report the model it sent."""
        box: dict[str, Any] = {}
        try:
            self._open = {"round": round_no, "started": self._now(), "box": box}
        except Exception:  # noqa: BLE001 - a broken clock leaves the round untimed
            self._open = None
        return box

    def round_box(self) -> dict[str, Any] | None:
        """The open round's sent-model box (``None`` if no round is open)."""
        return self._open["box"] if self._open else None

    def round_ended(
        self,
        round_no: int,
        *,
        tool_calls: Iterable[Mapping[str, Any]] | None = None,
        usage: Mapping[str, Any] | None = None,
        finish: str = "",
    ) -> None:
        """Write ``subagent.round`` for the round that just ended (once per round)."""
        try:
            opened = self._open if self._open and self._open["round"] == round_no else None
            self._open = None
            calls = list(tool_calls or ())
            self._rounds += 1
            self._tool_calls += len(calls)
            for key in _USAGE_KEYS:
                value = (usage or {}).get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    self._usage[key] = self._usage.get(key, 0) + int(value)
            selected = self._fields.get("model") or None
            sent = ((opened or {}).get("box") or {}).get("model") or selected
            log_round(
                event="subagent.round",
                round_no=round_no,
                model=sent,
                selected_model=selected,
                duration_ms=(
                    max(0, self._now() - opened["started"]) if opened else None
                ),
                tool_calls=calls,
                finish=finish,
                conversation_id=self._fields.get("conversation_id"),
                tab_id=self._fields.get("tab_id"),
                extra={"subagent_id": self._fields.get("subagent_id")},
            )
        except Exception:  # noqa: BLE001
            return

    @property
    def has_open_round(self) -> bool:
        """A round was sent and never ended (no END frame reached ``round_ended``)."""
        return self._open is not None

    def _close_open_round(self, outcome: str) -> None:
        """A round that never reached its END frame (error frame, Stop or cancel mid-stream)
        is closed by the end of the run. Its ``finish`` is how it was cut: ``error`` for a
        failed run, ``aborted`` for a user Stop, ``cancelled`` for a parent cancel."""
        if self._open is not None:
            finish = {"interrupted": "aborted"}.get(outcome, outcome)
            self.round_ended(self._open["round"], finish=finish)

    # ── end ─────────────────────────────────────────────────────────────────
    @property
    def ended(self) -> bool:
        return self._ended

    def end(
        self,
        outcome: str,
        *,
        rounds: int | None = None,
        result_chars: int | None = None,
        error: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Write ``subagent.end``. Only the first call writes; later ones are no-ops, so the
        normal path and the cancel backstop can both call it."""
        if self._ended:
            return
        self._ended = True
        try:
            self._close_open_round(outcome)  # a round still in flight dies with the run
            line: dict[str, Any] = {
                **self._fields,
                "outcome": outcome,
                "rounds": self._rounds if rounds is None else rounds,
                "tool_calls": self._tool_calls,
                "duration_ms": max(0, self._now() - self._started),
            }
            for key in _USAGE_KEYS:
                line[key] = self._usage.get(key)
            if reason:
                line["reason"] = reason  # why a guard stopped it (no_progress / budget)
            if result_chars is not None:
                line["result_chars"] = result_chars
            if error:
                # masked first (a provider error can echo a key), then cut
                line["error"] = redact_command(str(error), max_chars=_ERROR_CHARS)
            (_log.warning if outcome in _FAILED else _log.info)("subagent.end", **line)
        except Exception:  # noqa: BLE001
            return
