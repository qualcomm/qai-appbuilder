# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Finish the Proactor transport cleanup that a connection reset interrupts.

On Windows ``_ProactorBasePipeTransport._call_connection_lost`` calls
``socket.shutdown`` before it closes the socket and detaches from the server.
When the peer has already reset the connection, ``shutdown`` raises
``ConnectionResetError`` and the rest is skipped: the server keeps counting the
connection, so a graceful stop waits for the whole shutdown timeout.

CPython fixed this in gh-160429. Where the fix is present nothing is raised,
and the wrapper below does nothing.
"""

from __future__ import annotations

import inspect
import sys
from asyncio import proactor_events
from typing import Any

from qai.platform.logging import get_logger

__all__ = ["install_proactor_reset_fix"]

_log = get_logger(__name__)

_MARKER = "_qai_reset_fix"


def install_proactor_reset_fix() -> bool:
    """Wrap the stdlib method once; return whether the wrapper is in place."""
    if sys.platform != "win32":
        return False
    transport_class = getattr(proactor_events, "_ProactorBasePipeTransport", None)
    original = getattr(transport_class, "_call_connection_lost", None)
    if original is None:  # a private API: tolerate a Python that renamed it
        _log.warning("proactor.reset_fix_unavailable")
        return False
    if getattr(original, _MARKER, False):
        return True

    def _call_connection_lost(self: Any, exc: BaseException | None) -> None:
        try:
            original(self, exc)
        except ConnectionResetError:
            # Raised by the protocol, with the cleanup complete: not ours.
            if getattr(self, "_called_connection_lost", True):
                raise
            _finish_cleanup(self)
            _log.info("proactor.reset_cleanup_finished")

    setattr(_call_connection_lost, _MARKER, True)
    transport_class._call_connection_lost = _call_connection_lost  # type: ignore[union-attr]
    return True


def _finish_cleanup(transport: Any) -> None:
    """The statements that follow ``shutdown()`` in the stdlib method."""
    sock, transport._sock = transport._sock, None
    if sock is not None:
        sock.close()
    server, transport._server = transport._server, None
    if server is not None:
        # Python 3.13 takes the transport, 3.12 takes nothing.
        takes_transport = bool(inspect.signature(server._detach).parameters)
        server._detach(*((transport,) if takes_transport else ()))
    transport._called_connection_lost = True
