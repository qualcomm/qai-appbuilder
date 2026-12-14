# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""One service-log line per model round: what the model asked for, and how long it took.

A chat turn with tools is many rounds: the model answers, asks for tools, gets results,
answers again. The log used to carry eight lines of token bookkeeping per round and not one
that said WHAT the model did, so "why did this take 85 minutes?" could not be answered from
the log: 58 rounds, 75 tool calls, and no way to see which tools or which round was slow.

``chat.round`` is that one line:

    chat.round  round=12 model=qwen3.7-max duration_ms=14210 tools=['exec','read'] finish=tool_calls

``model`` is the model the request was actually SENT to (the transport reports it back);
``selected_model`` is added only when the user's pick differs from it
(``qai-service::qwen3.7-max`` -> ``qwen3.7-max``), so the usual case stays one short line.

Token numbers are NOT here: they are stored with the message (``chat_message.usage_json``,
``meta_json.task_summary``) and the end-of-turn line carries the turn total. The per-round
accounting that used to fill the log is still available at DEBUG.

Never raises: a diagnostic must not break the turn it describes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from qai.platform.logging import get_logger

__all__ = ["MAX_TOOL_NAMES", "log_round", "tool_names"]

_log = get_logger("qai.chat.round")

#: A round that fans out to dozens of calls still logs a short line.
MAX_TOOL_NAMES = 12


def tool_names(tool_calls: Iterable[Mapping[str, Any]] | None) -> list[str]:
    """The tools a round asked for, in order, ``name`` or ``name xN`` when repeated.

    Accepts the TOOL_CALL frame payloads (``{"tool_name": ...}``) and the OpenAI wire shape
    (``{"function": {"name": ...}}``), because both reach the callers. Anything it cannot read
    is counted as ``?`` rather than dropped, so the count stays honest.
    """
    names: list[str] = []
    for call in tool_calls or ():
        name: Any = None
        if isinstance(call, Mapping):
            name = call.get("tool_name") or call.get("name")
            if not name:
                fn = call.get("function")
                if isinstance(fn, Mapping):
                    name = fn.get("name")
        names.append(str(name) if name else "?")
    counts = Counter(names)
    out: list[str] = []
    seen: set[str] = set()
    for n in names:  # first-seen order, one entry per distinct tool
        if n in seen:
            continue
        seen.add(n)
        out.append(n if counts[n] == 1 else f"{n} x{counts[n]}")
    if len(out) > MAX_TOOL_NAMES:
        extra = len(out) - MAX_TOOL_NAMES
        out = [*out[:MAX_TOOL_NAMES], f"+{extra} more"]
    return out


def _agent_call_args(tool_calls: Iterable[Mapping[str, Any]] | None) -> list[str]:
    """Truncated raw arguments of ``agent`` / ``sub_agent`` calls (diagnostics only)."""
    out: list[str] = []
    for call in tool_calls or ():
        if not isinstance(call, Mapping):
            continue
        fn = call.get("function")
        fn = fn if isinstance(fn, Mapping) else {}
        name = call.get("tool_name") or call.get("name") or fn.get("name")
        if name not in ("agent", "sub_agent"):
            continue
        raw = (
            call.get("arguments")
            if call.get("arguments") is not None
            else call.get("args", call.get("input", fn.get("arguments")))
        )
        out.append(f"{name}:{str(raw)[:200]}")
    return out[:6]


def log_round(
    *,
    round_no: int,
    model: str | None,
    duration_ms: int | None,
    selected_model: str | None = None,
    tool_calls: Iterable[Mapping[str, Any]] | None = None,
    finish: str = "",
    conversation_id: str | None = None,
    tab_id: str | None = None,
    event: str = "chat.round",
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Write the ``chat.round`` line. ``finish`` is why the round ended (``tool_calls`` /
    ``stop`` / ``length`` / ``error``), whatever the provider reported, or ``""``.

    ``event`` / ``extra`` let a sub-agent write the same line shape under its own name
    (``subagent.round``) with its id; ``extra`` never overrides the standard fields."""
    try:
        names = tool_names(tool_calls)
        fields: dict[str, Any] = {
            "round": round_no,
            "model": model or "",
            "duration_ms": duration_ms,
            "tool_count": len(list(tool_calls or ())) if tool_calls is not None else 0,
            "tools": names,
            "finish": finish or ("tool_calls" if names else "stop"),
            "conversation_id": conversation_id,
            "tab_id": tab_id,
        }
        if selected_model and selected_model != model:
            fields["selected_model"] = selected_model
        agent_args = _agent_call_args(tool_calls)
        if agent_args:
            fields["agent_args"] = agent_args
        for key, value in (extra or {}).items():
            fields.setdefault(key, value)
        _log.info(event, **fields)
    except Exception:  # noqa: BLE001 - never break the turn
        return
