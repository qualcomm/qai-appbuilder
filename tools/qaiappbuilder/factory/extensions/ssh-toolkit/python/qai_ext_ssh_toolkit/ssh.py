# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""SSH connection layer: log in, run / stream commands, upload a file, forward a port.

Nothing here knows about deploying; other SSH features build on it. A new
connection per call (tunnels keep their own). Credentials are used in memory
only and never logged or stored.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import select
import socket
import threading
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import AsyncIterator

import paramiko

from .errors import (
    RemoteCommandFailedError,
    RemotePortInUseError,
    RemoteSshConnectError,
)

_LOG = logging.getLogger(__name__)

_CONNECT_TIMEOUT = 15  # seconds for TCP + banner + auth

#: How many trailing output lines travel with a non-zero-exit error. Enough to
#: carry a Python traceback or a pip resolver failure without bloating the SSE
#: frame the browser has to parse.
_ERROR_TAIL_LINES = 40

#: Queue sentinel marking normal end-of-stream in :meth:`stream_command`.
#: Distinct from an exception instance, which signals failure.
_STREAM_EOF = object()

__all__ = ["AuthMethod", "RemoteHost", "SshClient"]


class AuthMethod(str, Enum):
    """Authentication method for SSH connections."""

    PASSWORD = "password"
    PRIVATE_KEY = "private_key"


@dataclass(frozen=True, slots=True)
class RemoteHost:
    """Immutable connection parameters for a remote target.

    ``auth_ref`` is the password / key passphrase itself; kept in memory only.
    ``key_path`` is the filesystem path to the private key file (only
    meaningful when ``auth_method == AuthMethod.PRIVATE_KEY``).
    """

    host: str
    port: int
    username: str
    auth_method: AuthMethod
    auth_ref: str  # password or key passphrase
    key_path: str = ""  # path to private key file (private_key auth only)

    def __post_init__(self) -> None:
        if not self.host:
            raise ValueError("host must not be empty")
        if not (1 <= self.port <= 65535):
            raise ValueError(f"port must be 1-65535, got {self.port}")
        if not self.username:
            raise ValueError("username must not be empty")
        if self.auth_method == AuthMethod.PRIVATE_KEY and not self.key_path:
            raise ValueError("key_path is required for private_key auth")


def _bash_payload(command: str, *, merge_stderr: bool) -> str:
    """Wrap ``command`` so the remote login shell cannot reinterpret it.

    ``exec_command`` still passes the command through the account's login
    shell before Bash starts. On VM24 that shell is csh/tcsh; even a quoted
    ``bash -lc '... $((...))'`` can be parsed by csh first and fail with
    "Illegal variable name". Base64 carries only alphanumeric data, so the
    login shell cannot interpret the deployer's POSIX/Bash syntax. Bash then
    receives the original command byte-for-byte.

    ``merge_stderr`` folds stderr into stdout — required for the streaming
    path, where stderr would otherwise be dropped on the floor.
    """
    payload = base64.b64encode(command.encode("utf-8")).decode("ascii")
    suffix = " 2>&1" if merge_stderr else ""
    return f"printf '%s' {payload} | base64 -d | bash -s{suffix}"


class SshClient:
    """One paramiko connection per call; tunnels keep theirs until stopped.
    """

    def __init__(self) -> None:
        self._tunnels: dict[
            str, tuple[list[socket.socket], threading.Event, threading.Thread]
        ] = {}
        self._tunnels_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Commands, files and tunnels
    # ------------------------------------------------------------------

    async def test_connection(self, host: RemoteHost) -> bool:
        """Return True iff SSH handshake succeeds; raise on failure."""
        client = await asyncio.get_running_loop().run_in_executor(
            None, self._connect_sync, host
        )
        client.close()
        return True

    async def run_command(
        self,
        host: RemoteHost,
        command: str,
        *,
        timeout: int = 300,
    ) -> tuple[int, str, str]:
        return await asyncio.get_running_loop().run_in_executor(
            None, self._run_command_sync, host, command, timeout
        )

    async def stream_command(
        self,
        host: RemoteHost,
        command: str,
        *,
        timeout: int = 600,
    ) -> AsyncIterator[str]:
        """True streaming: yields lines as they arrive from the remote process.

        A ``asyncio.Queue`` bridges the blocking paramiko I/O (running in a
        thread-pool executor) and the async caller.  The sync thread pushes
        each decoded line into the queue; ``_STREAM_EOF`` signals a clean end
        and an exception instance signals failure, which this generator
        re-raises on the caller's task.

        Failures are NOT swallowed: a connection error, or a non-zero exit
        status, raises out of the ``async for``.  Otherwise a broken
        ``setup.sh`` would be indistinguishable from a successful one and the
        pipeline would march on to start a service that cannot come up.
        """
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str | BaseException | object] = asyncio.Queue()

        def _stream_sync() -> None:
            failure: BaseException | None = None
            try:
                client = self._connect_sync(host)
                try:
                    # Same encoded-Bash path as ``run_command`` — otherwise
                    # streamed commands (download / setup) get interpreted by
                    # the remote login shell while one-shot commands do not.
                    # stderr is merged in so an install failure carries the
                    # actual remote diagnostic instead of only "not ready".
                    _, stdout_f, _ = client.exec_command(
                        _bash_payload(command, merge_stderr=True), timeout=timeout
                    )
                    tail: deque[str] = deque(maxlen=_ERROR_TAIL_LINES)
                    for raw in stdout_f:
                        line = raw.rstrip("\n")
                        tail.append(line)
                        loop.call_soon_threadsafe(queue.put_nowait, line)
                    exit_code = stdout_f.channel.recv_exit_status()
                    if exit_code != 0:
                        failure = RemoteCommandFailedError(
                            host.host, command, exit_code, "\n".join(tail)
                        )
                finally:
                    client.close()
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("stream_command failed on %s: %s", host.host, exc)
                failure = exc
            finally:
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    failure if failure is not None else _STREAM_EOF,
                )

        loop.run_in_executor(None, _stream_sync)

        while True:
            item = await queue.get()
            if item is _STREAM_EOF:
                break
            if isinstance(item, BaseException):
                raise item
            yield item  # type: ignore[misc]

    async def upload(
        self, host: RemoteHost, local_path: str, remote_path: str
    ) -> AsyncIterator[int]:
        """SFTP ``local_path`` to ``remote_path``; yields the percentage sent."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[int] = asyncio.Queue()
        last = -5

        def progress(sent: int, total: int) -> None:
            nonlocal last
            percent = int(sent * 100 / total) if total else 100
            if percent >= last + 5 or (sent == total and percent != last):
                last = percent
                loop.call_soon_threadsafe(queue.put_nowait, percent)

        task = loop.run_in_executor(
            None, self._put_file_sync, host, local_path, remote_path, progress
        )
        while not task.done() or not queue.empty():
            try:
                yield await asyncio.wait_for(queue.get(), 0.5)
            except asyncio.TimeoutError:
                pass
        await task  # re-raise a failed transfer
        # A transfer that finished at once leaves its last reports still scheduled.
        await asyncio.sleep(0)
        while not queue.empty():
            yield queue.get_nowait()

    async def close(self) -> None:
        """Stop every tunnel (extension unload / app exit)."""
        for instance_id in list(self._tunnels):
            await self.stop_tunnel(instance_id)

    async def start_tunnel(
        self,
        instance_id: str,
        host: RemoteHost,
        *,
        local_port: int,
        remote_port: int,
    ) -> int:
        return await asyncio.get_running_loop().run_in_executor(
            None,
            self._start_tunnel_sync,
            instance_id,
            host,
            local_port,
            remote_port,
        )

    async def stop_tunnel(self, instance_id: str) -> None:
        await asyncio.get_running_loop().run_in_executor(
            None, self._stop_tunnel_sync, instance_id
        )

    async def tunnel_state(self, instance_id: str) -> str:
        return await asyncio.get_running_loop().run_in_executor(
            None, self._tunnel_state_sync, instance_id
        )

    # ------------------------------------------------------------------
    # Local Paramiko TCP tunnel
    # ------------------------------------------------------------------

    @staticmethod
    def _bind_loopback_listeners(local_port: int) -> list[socket.socket]:
        """Bind ``local_port`` on both loopback families.

        The OIDC callback arrives at ``http://localhost:<port>/callback`` —
        Okta rejects a ``127.0.0.1`` redirect_uri (see
        ``platform.config.settings.LOOPBACK_HOST_NAME``) — and on Windows
        ``localhost`` can resolve to ``::1`` ahead of ``127.0.0.1``. Binding
        only ``AF_INET`` would make that callback fail with a connection
        refused that reads like an SSH fault.

        IPv4 is required; IPv6 is best-effort so a host with IPv6 disabled
        still works. A taken port raises :class:`RemotePortInUseError` — the
        expected outcome when the operator picks the port the local QAI
        instance already serves on.
        """
        listeners: list[socket.socket] = []
        for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                listener = socket.socket(family, socket.SOCK_STREAM)
            except OSError:
                continue  # address family unavailable on this host
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                # Keep the two listeners independent: without V6ONLY a
                # dual-stack ``::1`` bind can also claim the IPv4 port, making
                # the sibling bind fail for no real reason.
                try:
                    listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                except OSError:
                    pass
            try:
                listener.bind((address, local_port))
                listener.listen(16)
                listener.settimeout(0.5)
            except OSError:
                listener.close()
                if family == socket.AF_INET:
                    for opened in listeners:
                        opened.close()
                    raise RemotePortInUseError("127.0.0.1", local_port) from None
                continue  # IPv6 unavailable — the IPv4 listener is enough
            listeners.append(listener)
        return listeners

    def _start_tunnel_sync(
        self,
        instance_id: str,
        host: RemoteHost,
        local_port: int,
        remote_port: int,
    ) -> int:
        self._stop_tunnel_sync(instance_id)
        listeners = self._bind_loopback_listeners(local_port)
        stop_event = threading.Event()

        def serve() -> None:
            try:
                while not stop_event.is_set():
                    try:
                        readable, _, _ = select.select(listeners, [], [], 0.5)
                    except OSError:
                        break
                    for listener in readable:
                        try:
                            client, address = listener.accept()
                        except (socket.timeout, TimeoutError):
                            continue
                        except OSError:
                            stop_event.set()
                            break
                        threading.Thread(
                            target=self._forward_connection,
                            args=(client, address, host, remote_port, stop_event),
                            daemon=True,
                        ).start()
            finally:
                for listener in listeners:
                    try:
                        listener.close()
                    except OSError:
                        pass

        thread = threading.Thread(
            target=serve, name=f"qai-ssh-tunnel-{instance_id}", daemon=True
        )
        with self._tunnels_lock:
            self._tunnels[instance_id] = (listeners, stop_event, thread)
        thread.start()
        return local_port

    def _stop_tunnel_sync(self, instance_id: str) -> None:
        with self._tunnels_lock:
            record = self._tunnels.pop(instance_id, None)
        if record is None:
            return
        listeners, stop_event, _thread = record
        stop_event.set()
        for listener in listeners:
            try:
                listener.close()
            except OSError:
                pass

    def _tunnel_state_sync(self, instance_id: str) -> str:
        with self._tunnels_lock:
            record = self._tunnels.get(instance_id)
        if record is None:
            return "stopped"
        return "running" if record[2].is_alive() else "stopped"

    def _forward_connection(
        self,
        client: socket.socket,
        address: tuple[str, int],
        host: RemoteHost,
        remote_port: int,
        stop_event: threading.Event,
    ) -> None:
        ssh_client: paramiko.SSHClient | None = None
        channel = None
        try:
            ssh_client = self._connect_sync(host)
            transport = ssh_client.get_transport()
            if transport is None or not transport.is_active():
                return
            channel = transport.open_channel(
                "direct-tcpip",
                ("127.0.0.1", remote_port),
                address,
            )
            channel.settimeout(0.5)
            client.settimeout(0.5)
            sockets = [client, channel]
            while not stop_event.is_set():
                readable, _, _ = select.select(sockets, [], [], 0.5)
                if not readable:
                    if getattr(channel, "closed", False):
                        break
                    continue
                for source in readable:
                    try:
                        data = source.recv(65536)
                    except (socket.timeout, TimeoutError):
                        continue
                    except (OSError, EOFError):
                        return
                    if not data:
                        return
                    target = channel if source is client else client
                    target.sendall(data)
        except Exception as exc:  # tunnel connection is isolated per browser socket
            _LOG.debug("SSH tunnel connection failed for %s: %s", address, exc)
        finally:
            for resource in (channel, client, ssh_client):
                try:
                    if resource is not None:
                        resource.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Sync helpers (run inside ThreadPoolExecutor)
    # ------------------------------------------------------------------

    def _connect_sync(self, host: RemoteHost) -> paramiko.SSHClient:
        credential = host.auth_ref
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            connect_kwargs: dict = dict(
                hostname=host.host,
                port=host.port,
                username=host.username,
                timeout=_CONNECT_TIMEOUT,
            )
            if host.auth_method == AuthMethod.PRIVATE_KEY:
                # Auto-detect key type (RSA, Ed25519, ECDSA, DSS) via PKey.
                # paramiko.RSAKey.from_private_key_file only handles RSA keys;
                # modern systems default to Ed25519 (~/.ssh/id_ed25519).
                connect_kwargs["allow_agent"] = False
                connect_kwargs["look_for_keys"] = False
                pkey = paramiko.PKey.from_private_key_file(
                    host.key_path,
                    password=credential if credential else None,
                )
                connect_kwargs["pkey"] = pkey
            elif credential:
                # Password provided explicitly
                connect_kwargs["allow_agent"] = False
                connect_kwargs["look_for_keys"] = False
                connect_kwargs["password"] = credential
            else:
                # No credential supplied — let paramiko try SSH agent
                # and default key files (~/.ssh/id_rsa, id_ed25519, etc.)
                connect_kwargs["allow_agent"] = True
                connect_kwargs["look_for_keys"] = True
            client.connect(**connect_kwargs)
        except (
            paramiko.AuthenticationException,
            paramiko.SSHException,
            OSError,
        ) as exc:
            client.close()
            _LOG.warning("SSH connect failed to %s: %s", host.host, exc)
            raise RemoteSshConnectError(host.host, str(exc)) from exc
        finally:
            # credential is a local variable; it goes out of scope here.
            # Explicit del ensures the reference is dropped immediately.
            del credential
        return client

    def _run_command_sync(
        self, host: RemoteHost, command: str, timeout: int
    ) -> tuple[int, str, str]:
        client = self._connect_sync(host)
        try:
            # Encoded so the account's login shell cannot reinterpret the
            # command — see :func:`_bash_payload`. stderr is kept separate
            # here because callers receive it as its own return value.
            _, stdout_f, stderr_f = client.exec_command(
                _bash_payload(command, merge_stderr=False), timeout=timeout
            )
            stdout = stdout_f.read().decode("utf-8", errors="replace")
            stderr = stderr_f.read().decode("utf-8", errors="replace")
            exit_code = stdout_f.channel.recv_exit_status()
            return exit_code, stdout, stderr
        finally:
            client.close()

    def _put_file_sync(
        self, host: RemoteHost, local_path: str, remote_path: str, progress=None
    ) -> None:
        client = self._connect_sync(host)
        try:
            sftp = client.open_sftp()
            sftp.get_channel().settimeout(120)
            sftp.put(local_path, remote_path, callback=progress)
            sftp.close()
        finally:
            client.close()
