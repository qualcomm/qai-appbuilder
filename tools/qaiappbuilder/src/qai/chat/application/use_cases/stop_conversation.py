# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Stop EVERYTHING that is running for one conversation - and nothing else.

One press of Stop means: every turn of this conversation (whichever tab id it
runs under, including headless follow-ups the page does not show), its
sub-agents and its background processes. Other conversations are not touched.

Automatic follow-up turns for the conversation are held back first, so that the
things being stopped cannot start a new turn by reporting that they ended. The
hold lasts until the user sends the next message.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from qai.chat.domain.ids import ConversationId, SubAgentSessionId, TabId
from qai.platform.background_process.ports import TERMINAL_STATUSES
from qai.platform.logging import get_logger

from .streaming import StopChatInput

__all__ = ["StopConversationResult", "StopConversationUseCase"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class StopConversationResult:
    """What was actually stopped."""

    tab_ids: tuple[str, ...] = field(default_factory=tuple)
    subagent_ids: tuple[str, ...] = field(default_factory=tuple)
    process_ids: tuple[str, ...] = field(default_factory=tuple)


class StopConversationUseCase:
    """Stop every run and background process of one conversation."""

    def __init__(
        self,
        *,
        stop_chat: Any,
        abort_registry: Any,
        broadcaster: Any,
        tabs: Any,
        coordinator: Any = None,
        subagent_abort_registry: Any = None,
        subagent_sessions: Any = None,
        sub_agent_bridge: Any = None,
        process_manager: Any = None,
        dispatcher: Any = None,
    ) -> None:
        self._stop_chat = stop_chat
        self._abort_registry = abort_registry
        self._broadcaster = broadcaster
        self._tabs = tabs
        self._coordinator = coordinator
        self._subagent_abort_registry = subagent_abort_registry
        self._subagent_sessions = subagent_sessions
        self._sub_agent_bridge = sub_agent_bridge
        self._process_manager = process_manager
        self._dispatcher = dispatcher

    async def execute(
        self, conversation_id: ConversationId, *, reason: str = "user_requested"
    ) -> StopConversationResult:
        if self._coordinator is not None:
            self._coordinator.stop_conversation(conversation_id)

        tab_ids = await self._running_tabs(conversation_id)
        for tab_id in tab_ids:
            result = await self._stop_chat.execute(
                StopChatInput(tab_id=TabId.of(tab_id), reason=reason)
            )
            if result.aborted:
                self._broadcaster.mark_aborted(TabId.of(tab_id), reason=reason)

        subagent_ids = await self._stop_subagents(conversation_id)
        process_ids = await self._stop_processes(conversation_id)
        _log.info(
            "chat.stop_conversation",
            conversation_id=conversation_id.value,
            tabs=list(tab_ids),
            subagents=list(subagent_ids),
            processes=list(process_ids),
        )
        return StopConversationResult(
            tab_ids=tab_ids,
            subagent_ids=subagent_ids,
            process_ids=process_ids,
        )

    async def _running_tabs(self, conversation_id: ConversationId) -> tuple[str, ...]:
        found: dict[str, None] = {}
        for run in self._broadcaster.list_active():
            if run.conversation_id == conversation_id:
                found[run.tab_id.value] = None
        # A turn without a broadcaster entry: resolve its tab's conversation.
        for snap in self._abort_registry.list_active():
            if snap.tab_id.value in found:
                continue
            tab = await self._tabs.find(snap.tab_id)
            if tab is not None and tab.conversation_id == conversation_id:
                found[snap.tab_id.value] = None
        return tuple(found)

    async def _stop_subagents(
        self, conversation_id: ConversationId
    ) -> tuple[str, ...]:
        if (
            self._subagent_abort_registry is None
            or self._subagent_sessions is None
            or self._sub_agent_bridge is None
        ):
            return ()
        stopped: list[str] = []
        for snap in self._subagent_abort_registry.list_active():
            session = await self._subagent_sessions.find(
                SubAgentSessionId.of(snap.subagent_id)
            )
            if session is None or session.root_conversation_id != conversation_id:
                continue
            if await self._sub_agent_bridge.cancel(snap.subagent_id):
                stopped.append(snap.subagent_id)
        return tuple(stopped)

    async def _stop_processes(
        self, conversation_id: ConversationId
    ) -> tuple[str, ...]:
        if self._process_manager is None:
            return ()
        stopped: list[str] = []
        for info in await self._process_manager.list(session_id=conversation_id.value):
            if info.status in TERMINAL_STATUSES:
                continue
            if self._dispatcher is not None:
                self._dispatcher.mark_user_stopped(info.id)
            try:
                await self._process_manager.stop(info.id)
            except Exception:  # noqa: BLE001 - stop the others regardless
                _log.warning(
                    "chat.stop_conversation.process_failed",
                    process_id=info.id,
                    exc_info=True,
                )
                continue
            stopped.append(info.id)
        return tuple(stopped)
