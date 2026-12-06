# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""In-memory mailbox for notices addressed to a SUB-agent.

A background process started by a sub-agent reports back to THAT sub-agent, not
to the main agent. The main agent's channel (a persisted ``system_notice`` row +
the per-tab coordinator) cannot carry it: the tab is shared by the main agent and
every sub-agent, so a notice put there is read - and acted on - by the wrong
agent, and wakes an idle tab for work that is not the main agent's.

So a sub-agent's notices live here, keyed by agent id, and the sub-agent's own
loop drains them at its round boundary. They are NOT persisted on arrival: once a
round folds one into its wire it becomes an ordinary ``user`` turn of the
sub-agent's transcript and is stored with the rest of it. A notice nobody read
before the run ended is dropped - the run's processes are stopped at that point,
so there is nothing left to report.

Single event loop, no locking (same contract as the rest of the chat adapters).
"""

from __future__ import annotations

from collections import OrderedDict, deque

__all__ = ["AgentNoticeInbox", "format_notice_batch"]

#: Notices kept per agent. A flood is bounded: the oldest are dropped.
_MAX_PER_AGENT = 64
#: Dedup keys remembered across all agents (oldest evicted first).
_SEEN_MAX = 2048


class AgentNoticeInbox:
    """Per-agent FIFO of ``(dedup_key, source_id, text)`` notices."""

    __slots__ = ("_boxes", "_seen")

    def __init__(self) -> None:
        self._boxes: dict[str, deque[tuple[str, str, str]]] = {}
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()

    def post(
        self, agent_id: str, *, dedup_key: str, source_id: str, text: str
    ) -> bool:
        """Queue a notice. ``False`` when the same key was already posted."""
        if not agent_id or not text:
            return False
        marker = (agent_id, dedup_key)
        if marker in self._seen:
            return False
        self._seen[marker] = None
        if len(self._seen) > _SEEN_MAX:
            self._seen.popitem(last=False)
        box = self._boxes.setdefault(agent_id, deque(maxlen=_MAX_PER_AGENT))
        box.append((dedup_key, source_id, text))
        return True

    def drain(self, agent_id: str) -> list[tuple[str, str]]:
        """Remove and return ``(source_id, text)`` for every queued notice."""
        box = self._boxes.pop(agent_id, None)
        return [(src, text) for _key, src, text in box] if box else []

    def has_pending(self, agent_id: str) -> bool:
        return bool(self._boxes.get(agent_id))

    def discard(self, agent_id: str) -> int:
        """Drop everything queued for ``agent_id`` (its run ended)."""
        box = self._boxes.pop(agent_id, None)
        return len(box) if box else 0


def format_notice_batch(items: list[tuple[str, str]], *, prefix: str) -> str:
    """One wire message for a batch of ``(source_id, text)`` notices.

    Same shape the main agent folds its own notices into: a single message, and
    - when several arrive together - a header per source so a result cannot be
    credited to the wrong job. Bodies are inserted verbatim.
    """
    if len(items) == 1:
        return f"{prefix}{items[0][1]}"
    parts = [
        f"{len(items)} background tasks have completed."
        " Resume your work using the results below."
    ]
    for src, body in items:
        parts.append(f"\u2500\u2500 {src} \u2500\u2500\n{body}" if src else body)
    return prefix + "\n".join(parts)
