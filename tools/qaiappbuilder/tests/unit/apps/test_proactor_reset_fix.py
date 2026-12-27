# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""A reset connection must not keep a Proactor server from closing."""

from __future__ import annotations

import asyncio
import socket
import sys
from asyncio import proactor_events

import pytest

from apps.api._proactor_reset_fix import install_proactor_reset_fix

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Proactor is Windows only")


def _close_a_server_after(monkeypatch: pytest.MonkeyPatch, raise_in: str) -> tuple[int, list, bool]:
    """Drop one client; return (connection_lost calls, loop errors, socket closed)."""
    assert install_proactor_reset_fix()

    async def scenario() -> tuple[int, list, bool]:
        lost: list[int] = []
        errors: list[BaseException | None] = []
        transports: list[asyncio.BaseTransport] = []
        asyncio.get_running_loop().set_exception_handler(
            lambda _loop, context: errors.append(context.get("exception"))
        )

        class Protocol(asyncio.Protocol):
            def connection_made(self, transport: asyncio.BaseTransport) -> None:
                transports.append(transport)

            def connection_lost(self, exc: Exception | None) -> None:
                lost.append(1)
                if raise_in == "protocol":
                    raise ConnectionResetError("from the protocol")

        server = await asyncio.get_running_loop().create_server(Protocol, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        shutdown = socket.socket.shutdown

        def reset_on_server_side(sock: socket.socket, how: int) -> None:
            if raise_in == "shutdown" and sock.getsockname()[1] == port:
                raise ConnectionResetError(10054, "reset by peer")
            shutdown(sock, how)

        monkeypatch.setattr(socket.socket, "shutdown", reset_on_server_side)
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0.1)
        raw = transports[0].get_extra_info("socket")
        writer.close()
        await asyncio.sleep(0.2)
        server.close()
        await asyncio.wait_for(server.wait_closed(), 5)  # hangs without the fix
        return len(lost), errors, raw.fileno() == -1

    with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
        return runner.run(scenario())


def test_reset_during_shutdown_still_closes_and_detaches(monkeypatch):
    calls, errors, closed = _close_a_server_after(monkeypatch, "shutdown")
    assert (calls, errors, closed) == (1, [], True)


def test_an_error_of_the_protocol_is_still_reported(monkeypatch):
    calls, errors, closed = _close_a_server_after(monkeypatch, "protocol")
    assert (calls, closed) == (1, True)
    assert [str(e) for e in errors] == ["from the protocol"]


def test_installing_twice_wraps_once():
    assert install_proactor_reset_fix()
    wrapped = proactor_events._ProactorBasePipeTransport._call_connection_lost
    assert install_proactor_reset_fix()
    assert proactor_events._ProactorBasePipeTransport._call_connection_lost is wrapped
