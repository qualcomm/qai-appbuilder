# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""``exec`` run to completion by ``tool_exec`` (not the streaming bridge) also records its owner.

When a foreground command is handed to the background-process manager, the record must name the
agent that ran it and sit under the CONVERSATION id (the key ``stop_owner`` and the
``background_process`` tool match on) - not the tab id the soft-steer context carries, and not
"main" for a sub-agent's command.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from qai.ai_coding.infrastructure.tools.handlers.exec import tool_exec
from qai.platform.background_process.manager import SubprocessBackgroundProcessManager
from qai.platform.events import EventBus
from qai.platform.turn_soft_steer_ctx import (
    TurnSoftSteerCtx,
    _CTX_VAR,
    get_tool_caller,
    set_tool_caller,
)

pytestmark = pytest.mark.unit

CONV = "01CONVERSATIONAAAAAAAAAAAA"
TAB = "tab-xyz"


class _AllowAll:
    async def enforce_exec(self, **kw) -> None:
        return None


@pytest.fixture
async def manager(tmp_path: Path):
    mgr = SubprocessBackgroundProcessManager(events=EventBus(), data_root=tmp_path)
    yield mgr
    await mgr.shutdown()


async def _exec_then_background(manager, tmp_path: Path):
    """Run a long command through ``tool_exec`` with a 100 ms auto-background threshold."""
    ctx = TurnSoftSteerCtx(
        soft_steer_event=asyncio.Event(),
        background_process_manager=manager,
        owner_session_id=TAB,
        threshold_ms=100,
    )
    token = _CTX_VAR.set(ctx)
    try:
        script = tmp_path / "sleep30.py"
        script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        cmd = f"{sys.executable} {script}"
        return await asyncio.wait_for(
            tool_exec({"command": cmd, "cwd": str(tmp_path), "shell": "cmd"}, file_guard=_AllowAll()),
            timeout=20,
        )
    finally:
        _CTX_VAR.reset(token)


async def test_a_subagents_exec_is_adopted_under_the_subagent_and_the_conversation(
    manager, tmp_path: Path
) -> None:
    with set_tool_caller("SUBAGENT1", CONV):
        result = await _exec_then_background(manager, tmp_path)
    assert result.get("backgrounded") is True
    (info,) = await manager.list(session_id=CONV)
    assert info.owner_agent_id == "SUBAGENT1"
    assert await manager.list(session_id=TAB) == []  # not filed under the tab id
    stopped = await manager.stop_owner(CONV, "SUBAGENT1")  # so cleanup can find it
    assert [i.id for i in stopped] == [info.id]


async def test_the_main_agents_exec_is_owned_by_main(manager, tmp_path: Path) -> None:
    with set_tool_caller("main", CONV):
        await _exec_then_background(manager, tmp_path)
    (info,) = await manager.list(session_id=CONV)
    assert info.owner_agent_id == "main"
    assert await manager.stop_owner(CONV, "SUBAGENT1") == []


async def test_without_a_caller_the_old_attribution_stands(manager, tmp_path: Path) -> None:
    await _exec_then_background(manager, tmp_path)  # no set_tool_caller: non-chat use
    (info,) = await manager.list(session_id=TAB)
    assert info.owner_agent_id == "main"


def test_the_caller_is_scoped_to_the_call() -> None:
    assert get_tool_caller() is None
    with set_tool_caller("S", "C"):
        assert get_tool_caller() == ("S", "C")
    assert get_tool_caller() is None


async def test_the_backgrounded_receipt_tells_a_subagent_to_wait_if_it_depends_on_the_job(
    manager, tmp_path: Path
) -> None:
    """The one-shot receipt and the streaming one (apps/api/di.py) must say the same thing."""
    from pathlib import Path as _P

    with set_tool_caller("SUBAGENT1", CONV):
        result = await _exec_then_background(manager, tmp_path)
    text = str(result.get("message") or result.get("stdout") or result)
    for must in ("background_process wait", "stopped"):
        assert must in text, text

    # the streaming twin lives in the composition root; keep its wording in step
    di_src = (_P(__file__).resolve().parents[4] / "apps" / "api" / "di.py").read_text(encoding="utf-8")
    assert "wait for it with" in di_src and "background_process wait before" in di_src
    await manager.stop_owner(CONV, "SUBAGENT1")
