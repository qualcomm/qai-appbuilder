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
#: Closed agents remembered (oldest forgotten first). A run that ended long ago is not
#: resumed with a stale notice in flight, so forgetting it costs nothing; without a cap
#: every sub-agent id ever run would stay here for the life of the server.
_CLOSED_MAX = 4096


class AgentNoticeInbox:
    """Per-agent FIFO of ``(dedup_key, source_id, text)`` notices."""

    __slots__ = ("_boxes", "_closed", "_seen")

    def __init__(self) -> None:
        self._boxes: dict[str, deque[tuple[str, str, str]]] = {}
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        #: Agents whose run has ended: they accept nothing (see :meth:`close`).
        #: Insertion-ordered and capped at :data:`_CLOSED_MAX`.
        self._closed: OrderedDict[str, None] = OrderedDict()

    def post(
        self, agent_id: str, *, dedup_key: str, source_id: str, text: str
    ) -> bool:
        """Queue a notice. ``False`` when the same key was already posted."""
        if not agent_id or not text or agent_id in self._closed:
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

    def retract(self, dedup_key: str) -> int:
        """Remove a queued notice (any agent) whose key is ``dedup_key``.

        For a result the agent already collected another way (``background_process
        wait``): if the completion event beat that call into the mailbox, the same
        result would reach the agent a second time on its next round. The key stays
        in the dedup memory, so it cannot be queued again either.

        Known limit: a notice the agent's loop has ALREADY drained (it is on the wire
        of the round being sent) cannot be taken back, so a ``wait`` issued in that
        window can still return a result the agent has just been told. The window is
        one round boundary wide and the duplicate is harmless (same text), so it is
        accepted rather than tracked.
        """
        removed = 0
        for agent_id, box in list(self._boxes.items()):
            keep = deque((k, s, t) for k, s, t in box if k != dedup_key)
            removed += len(box) - len(keep)
            if keep:
                self._boxes[agent_id] = deque(keep, maxlen=_MAX_PER_AGENT)
            else:
                self._boxes.pop(agent_id, None)
        return removed

    def has_pending(self, agent_id: str) -> bool:
        return bool(self._boxes.get(agent_id))

    def discard(self, agent_id: str) -> int:
        """Drop everything queued for ``agent_id`` (without closing it)."""
        box = self._boxes.pop(agent_id, None)
        return len(box) if box else 0

    def close(self, agent_id: str) -> int:
        """The agent's run ended: drop what is queued and refuse anything later.

        A notice can still be published after the run's last read - a process
        that exits on its own just before the run settles, or the event of a
        process the run itself stopped. With nobody left to read it, it would sit
        here for good (a leak) and, worse, be injected into the first round if the
        agent is later resumed. Returns how many queued notices were dropped.
        """
        if not agent_id:
            return 0
        self._closed[agent_id] = None
        self._closed.move_to_end(agent_id)
        while len(self._closed) > _CLOSED_MAX:
            self._closed.popitem(last=False)
        return self.discard(agent_id)

    def open(self, agent_id: str) -> None:
        """A resumed agent starts a new run: accept notices for it again.

        Forgets the keys it was sent before, so a NEW process that happens to
        reuse an id is never mistaken for an old delivery.
        """
        self._closed.pop(agent_id, None)
        for marker in [m for m in self._seen if m[0] == agent_id]:
            self._seen.pop(marker, None)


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
