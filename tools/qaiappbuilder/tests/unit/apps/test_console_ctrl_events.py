# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Which console events ``ConsoleCtrlInterceptor`` claims.

``apps.api`` only watches for the console closing. If it also claimed Ctrl+Break,
the supervisor's stop signal would be swallowed and every Ctrl+C would end in a
kill after the 35 s graceful timeout, with no lifespan shutdown at all.
"""

from __future__ import annotations

import sys

import pytest

from apps.cli._console_ctrl import ConsoleCtrlInterceptor

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Win32 console handler")

CTRL_C, CTRL_BREAK, CTRL_CLOSE = 0, 1, 2


@pytest.mark.parametrize("event", [CTRL_C, CTRL_BREAK])
def test_without_ctrl_c_callback_the_event_is_passed_on(event: int) -> None:
    closed: list[bool] = []
    interceptor = ConsoleCtrlInterceptor(None, on_close=lambda: closed.append(True))
    assert interceptor.install()
    try:
        assert not interceptor._handler_ref(event)
        assert interceptor._handler_ref(CTRL_CLOSE)
        assert closed == [True]
    finally:
        interceptor.uninstall()


@pytest.mark.parametrize("event", [CTRL_C, CTRL_BREAK])
def test_with_ctrl_c_callback_the_event_is_claimed(event: int) -> None:
    pressed: list[bool] = []
    interceptor = ConsoleCtrlInterceptor(lambda: pressed.append(True))
    assert interceptor.install()
    try:
        assert interceptor._handler_ref(event)
        assert pressed == [True]
    finally:
        interceptor.uninstall()
