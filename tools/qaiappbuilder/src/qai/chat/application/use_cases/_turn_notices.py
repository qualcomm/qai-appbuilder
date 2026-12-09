# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Mid-turn ``role:user`` rows of a live turn: background notices + injections.

A live agentic turn grows two kinds of ``role:user`` rows AFTER its real user
prompt:

* a **background notice** — the SYSTEM_NOTICE row(s) a finished sub-agent /
  background job left on the conversation, folded into ONE wire message with
  the :data:`SYSTEM_NOTICE_WIRE_PREFIX` envelope;
* a **mid-turn injection** — the text the user typed with the "inject" button.

Neither starts a new user turn, yet both are ``role:user`` on the wire. This
module owns the three pieces every consumer of those rows needs:

* :func:`fold_pending_notices` — read + batch the pending notices into one
  wire message WITHOUT acknowledging them (the caller ACKs only after the
  round's request was built, so a failure leaves them pending);
* :data:`MID_TURN_USER_META_KEY` + :func:`is_mid_turn_user_row` — the marker
  that tells the context compressor (and the wire rebuilders) "this
  ``role:user`` row continues the current turn, it is not a turn boundary";
* :func:`strip_mid_turn_markers` — removes the marker from a send copy so it
  never reaches a provider payload.

Pure: no I/O beyond the ``coordinator`` / ``conversations`` objects passed in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from qai.chat.application.use_cases._single_agent_turn import (
    MID_TURN_USER_META_KEY,
)
from qai.chat.domain.content import MessageRole
from qai.chat.domain.message import (
    SYSTEM_NOTICE_META_DEDUP_KEY,
    SYSTEM_NOTICE_META_SOURCE_ID,
)
from qai.platform.logging import get_logger

__all__ = [
    "MAX_UNSETTLED_REMINDERS",
    "MID_TURN_USER_META_KEY",
    "NoticeFold",
    "already_waited_subagents",
    "explore_needs_runtime_hint",
    "fold_notice_bodies",
    "fold_pending_notices",
    "is_mid_turn_user_row",
    "mark_mid_turn_user_row",
    "render_unsettled_reminder",
    "strip_mid_turn_markers",
    "unsettled_subagents",
]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class NoticeFold:
    """One batched notice wire message plus the keys it carries.

    ``content`` is the full ``role:user`` content (envelope prefix included);
    ``keys`` are the coordinator dedup keys folded into it, in transcript
    order. Nothing is acknowledged by building a fold.
    """

    content: str
    keys: tuple[str, ...]

    def wire_message(self) -> dict[str, Any]:
        """The ``role:user`` wire row for this fold, marked as mid-turn."""
        return mark_mid_turn_user_row({"role": "user", "content": self.content})


def mark_mid_turn_user_row(row: dict[str, Any]) -> dict[str, Any]:
    """Return ``row`` tagged as a mid-turn ``role:user`` row (mutates + returns)."""
    row[MID_TURN_USER_META_KEY] = True
    return row


def is_mid_turn_user_row(row: Any) -> bool:
    """True for a ``role:user`` wire row that continues the current turn."""
    return (
        isinstance(row, dict)
        and row.get("role") == "user"
        and row.get(MID_TURN_USER_META_KEY) is True
    )


def strip_mid_turn_markers(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy of ``messages`` with the mid-turn marker removed (rows copied only if marked)."""
    return [
        {k: v for k, v in m.items() if k != MID_TURN_USER_META_KEY}
        if isinstance(m, dict) and MID_TURN_USER_META_KEY in m
        else m
        for m in messages
    ]


def fold_notice_bodies(bodies: list[tuple[str, str]], *, prefix: str) -> str:
    """Batch ``(source_id, body)`` pairs into one envelope text.

    One body → that body verbatim. Several → a count header plus one
    ``── <source> ──`` section per body, so the model can attribute each
    result by text rather than by row position.
    """
    if len(bodies) == 1:
        batch = bodies[0][1]
    else:
        parts: list[str] = [
            f"{len(bodies)} background tasks have completed."
            f" Resume your work using the results below."
        ]
        for src, body in bodies:
            parts.append(f"\u2500\u2500 {src} \u2500\u2500\n{body}" if src else body)
        batch = "\n".join(parts)
    return f"{prefix}{batch}"


async def fold_pending_notices(  # noqa: PLR0911, PLR0912 -- each early exit is a distinct "leave the keys pending" reason.
    *,
    coordinator: Any,
    conversations: Any,
    tab_id: Any,
    conversation_id: Any,
    settle_timeout_ms: int,
    prefix: str,
) -> NoticeFold | None:
    """Fold every pending, readable notice of ``tab_id`` into ONE wire message.

    Returns ``None`` (fold nothing) when there is no coordinator, nothing is
    pending, a headless drain already owns the keys, the producer's writes did
    not settle in time, or no pending key has a readable row. Never raises.

    Does NOT acknowledge anything: the caller ACKs ``fold.keys`` once the
    message really is on a request it built, so a failure in between leaves
    the keys pending for the coordinator's post-turn headless drain.
    """
    if coordinator is None:
        return None
    try:
        snap = coordinator.snapshot(tab_id)
    except Exception as exc:  # noqa: BLE001 — never break a turn
        _log.warning(
            "chat.coord.pending_snapshot_failed",
            tab_id=str(tab_id),
            error=type(exc).__name__,
            error_msg=str(exc),
        )
        return None
    if not snap.has_pending:
        return None
    # A headless drain already owns these keys — it rebuilds its own wire from
    # the live conversation, so folding them here too would double-summarise.
    if snap.is_headless_running:
        return None
    # The rows must be readable before we can fold their text in.
    settled, _flushed = await coordinator.settle_pending(tab_id, settle_timeout_ms)
    if not settled:
        return None
    wanted = set(snap.pending_keys)
    try:
        snapshot_conv = await conversations.find(conversation_id)
    except Exception as exc:  # noqa: BLE001 — never break a turn
        _log.warning(
            "chat.coord.pending_notice_lookup_failed",
            tab_id=str(tab_id),
            error=type(exc).__name__,
            error_msg=str(exc),
        )
        return None
    if snapshot_conv is None:
        return None
    keys: list[str] = []
    bodies: list[tuple[str, str]] = []
    for m in snapshot_conv.messages:
        if m.role is not MessageRole.SYSTEM_NOTICE:
            continue
        meta = m.meta if isinstance(m.meta, dict) else None
        if meta is None:
            continue
        key = meta.get(SYSTEM_NOTICE_META_DEDUP_KEY)
        if not isinstance(key, str) or key not in wanted or key in keys:
            continue
        text = getattr(getattr(m, "content", None), "text", "") or ""
        if not text:
            continue
        src = meta.get(SYSTEM_NOTICE_META_SOURCE_ID)
        bodies.append((src if isinstance(src, str) else "", text))
        keys.append(key)
    if not bodies:
        # Pending keys with no readable row (a producer that notified before
        # persisting): nothing to fold, nothing to ack.
        return None
    return NoticeFold(
        content=fold_notice_bodies(bodies, prefix=prefix),
        keys=tuple(keys),
    )


#: How many times ONE turn may ask the model to wait for still-running
#: sub-agents before letting it close anyway. The turn-end fold and the
#: coordinator's post-turn headless drain still deliver the result later, so
#: this only bounds a model that keeps ignoring the reminder.
MAX_UNSETTLED_REMINDERS: int = 2


def unsettled_subagents(bridge: Any, conversation_id: str) -> list[str]:
    """Ids of ``conversation_id``'s sub-agents that are still queued / running.

    ``[]`` when there is no bridge or it cannot answer. Never raises: a
    failed lookup must degrade to "nothing to wait for", not break the turn.
    """
    lookup = getattr(bridge, "unsettled_for", None)
    if lookup is None:
        return []
    try:
        return [sa_id for sa_id, _job in lookup(conversation_id)]
    except Exception as exc:  # noqa: BLE001 -- never break a turn
        _log.warning(
            "chat.unsettled_subagents.lookup_failed",
            conversation_id=conversation_id,
            error=type(exc).__name__,
            error_msg=str(exc),
        )
        return []


#: A ``wait`` shorter than this is a status poll, not "the model gave it a fair
#: chance": a timeout on it does not exempt the sub-agent from the reminder.
_MEANINGFUL_WAIT_S: float = 30.0


def already_waited_subagents(
    tool_results: list[dict[str, Any]], running_ids: list[str],
) -> set[str]:
    """Which of ``running_ids`` this turn already waited on and got ``settled=false``.

    Reads the turn's own ``sub_agent`` results: a ``wait`` (budget >= 30s, the
    default) that ran out of budget names its id in the arguments; a
    ``wait_any`` that ran out lists the ids still running in its text. A stop
    notice is not a timeout. Asking the model to wait AGAIN for these would
    contradict the ``wait`` result it just read ("end your turn instead") and
    only burn another budget, so the reminder skips them.
    """
    waited: set[str] = set()
    for tr in tool_results:
        if tr.get("tool_name") != "sub_agent":
            continue
        args = tr.get("arguments") if isinstance(tr.get("arguments"), dict) else {}
        action = str(args.get("action") or "").strip().lower()
        result = str(tr.get("result") or "")
        if action not in ("wait", "wait_any"):
            continue
        if not result.startswith("settled=false") or "stop was signalled" in result:
            continue
        try:
            budget = float(args.get("timeout_s", 30.0))
        except (TypeError, ValueError):
            budget = 30.0
        if budget < _MEANINGFUL_WAIT_S:
            continue
        if action == "wait":
            sa = args.get("id")
            if isinstance(sa, str) and sa in running_ids:
                waited.add(sa)
        else:
            waited.update(sa for sa in running_ids if sa in result)
    return waited


def render_unsettled_reminder(subagent_ids: list[str]) -> str:
    """The ``role:user`` text that asks the model to wait before it closes.

    Worded as guidance, not a hard stop: a user who explicitly asked for a
    fire-and-forget sub-agent is still free to be answered without waiting.
    """
    ids = ", ".join(subagent_ids)
    first = subagent_ids[0]
    many = len(subagent_ids) > 1
    how = (
        'sub_agent(action="wait_any", timeout_s=120) (repeat until none are '
        f'left) or sub_agent(action="wait", id="{first}", timeout_s=120)'
        if many
        else f'sub_agent(action="wait", id="{first}", timeout_s=120)'
    )
    return (
        f"[System notice] Sub-agent{'s' if many else ''} still running: {ids}. "
        "You were about to finish, but the result is not in yet and may change "
        "your answer (a test or review you asked for usually has findings to "
        "act on). Do NOT write the final summary yet: call "
        f"{how} to get the result, then act on it (fix what it found) and only "
        "then finish. If the wait comes back settled=false (it is still running "
        "after the budget), do not wait again: you may finish, but say plainly "
        "that it is still running and has not been checked yet, and that its "
        "result will be handled when it arrives. If the user explicitly told "
        "you not to wait for it, say so briefly and finish."
    )


#: Words in a task that ask for something only a sub-agent with ``browser`` /
#: ``exec`` can do (open a page, run the program). Lower-case; matched as
#: substrings of the lower-cased task. Deliberately a short, unambiguous list:
#: this only drives a soft hint, so a miss is harmless and a false hit costs
#: one sentence.
_RUNTIME_TASK_WORDS: tuple[str, ...] = (
    "browser",
    "浏览器",
    "headless",
    "playwright",
    "puppeteer",
    "实机",
    "实际运行",
    "实际打开",
    "actually run",
    "actually open",
    "run the page",
    "open the page",
    "end-to-end",
    "e2e test",
)


def explore_needs_runtime_hint(agent_type: str, task: str) -> str | None:
    """A hint when an ``explore`` sub-agent was given a task that needs a runtime.

    ``explore`` is read-only (read/glob/grep/ast_grep/list/web_fetch): it has no
    ``browser`` and no ``exec``. A model that writes "open it in the browser and
    test" but picks ``explore`` gets a sub-agent that can only read the source,
    and burns a full run reporting that it could not do what was asked. Returns
    the sentence to append to the spawn acknowledgement, or ``None`` when the
    type / task pair is fine. It never refuses the spawn: a read-only review of
    a task that merely mentions a browser is a legitimate use.
    """
    if agent_type != "explore":
        return None
    low = (task or "").lower()
    if not any(word in low for word in _RUNTIME_TASK_WORDS):
        return None
    return (
        " NOTE: this sub-agent is type 'explore' (read-only: it has NO browser "
        "and NO exec), but its task asks for something that needs to run the "
        "page/program. It can only review the source. If you need a real run, "
        "stop it (sub_agent action=stop) and start a 'general' sub-agent, "
        "which has browser and exec."
    )
