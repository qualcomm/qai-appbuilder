# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Letting go of a browser we only attached to never quits it.

The idle timer used to send CDP ``Browser.close``: five minutes after the agent
closed its own tab, the browser it had attached to disappeared with every tab.
"""

from __future__ import annotations

# The test sets up the attached state by hand, without a real browser.
import asyncio
from typing import Any

import pytest

from qai.platform.web_automation.session import BrowserSessionManager

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _Page:
    async def close(self) -> None:
        return None


class _Browser:
    """A CDP-attached browser: ``close`` disconnects, only a CDP command quits it."""

    def __init__(self) -> None:
        self.disconnected = 0
        self.cdp_sessions = 0

    async def close(self) -> None:
        self.disconnected += 1

    async def new_browser_cdp_session(self) -> Any:
        self.cdp_sessions += 1
        raise AssertionError("a browser-level CDP session is only needed to quit the browser")


class _Handle:
    page = _Page()


def _attached(idle_close_seconds: int) -> tuple[BrowserSessionManager, _Browser]:
    manager = BrowserSessionManager(idle_close_seconds=idle_close_seconds, ssl_verify=True)
    browser = _Browser()
    manager._browser = browser  # the state ``open(kind="connected")`` leaves behind
    manager._context = object()
    manager._owns_context = False
    manager._kind = "connected"
    manager._tabs["main"] = type("_Record", (), {"handle": _Handle()})()
    return manager, browser


def _assert_only_disconnected(manager: BrowserSessionManager, browser: _Browser) -> None:
    assert (browser.disconnected, browser.cdp_sessions) == (1, 0)
    assert manager.kind is None


async def test_idle_timeout_only_disconnects() -> None:
    manager, browser = _attached(idle_close_seconds=0)
    await manager.close(name="main")
    await asyncio.sleep(0.05)
    _assert_only_disconnected(manager, browser)


async def test_close_with_kill_only_disconnects() -> None:
    manager, browser = _attached(idle_close_seconds=300)
    await manager.close(all=True, kill=True)
    _assert_only_disconnected(manager, browser)


async def test_session_end_only_disconnects() -> None:
    manager, browser = _attached(idle_close_seconds=300)
    await manager.aclose()
    _assert_only_disconnected(manager, browser)
