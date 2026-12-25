# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The state of each server's one installation, kept in memory only.

What identifies it (host, install directory, port) is the saved server's; what is
there is asked from the remote host.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

__all__ = ["BUSY_STATES", "DeploymentState", "RemoteInstance", "InstanceRepository"]


class DeploymentState(str, Enum):
    """Lifecycle state of a remote QAI Appbuilder instance.

    ``INSTALLED`` is a resting state: the bundle is unpacked and ``setup.sh``
    succeeded, but nothing is listening yet. It exists so install and start can
    be triggered separately — installing is slow and idempotent, starting is
    quick and needs the operator to have picked a port / SSO mode.
    """

    CONNECTING = "connecting"
    INSTALLING = "installing"
    INSTALLED = "installed"
    STARTING = "starting"
    RUNNING = "running"
    STOPPED = "stopped"
    FAILED = "failed"
    INSTALL_FAILED = "install_failed"
    UNKNOWN = "unknown"
    NOT_INSTALLED = "not_installed"


#: A run is in progress.
BUSY_STATES = (DeploymentState.CONNECTING, DeploymentState.INSTALLING, DeploymentState.STARTING)


@dataclass(slots=True)
class RemoteInstance:
    """A running (or stopped) QAI Appbuilder instance on a remote host."""

    instance_id: str
    host: str
    port: int
    username: str
    state: DeploymentState
    remote_url: str = ""
    error_message: str = ""
    # pid of the remote process (0 = unknown)
    remote_pid: int = 0
    # Local Paramiko SSH tunnel. These fields are runtime-only and are not
    # credentials: the tunnel itself is owned by the local API process.
    local_port: int = 0
    tunnel_state: str = "stopped"
    # what install / start were asked for, so "open tunnel" can restart the service
    install_dir: str = "~/qaiappbuilder"
    enable_sso: bool = True
    # the server card it belongs to
    server_id: str = ""
    # log lines captured during install/start (bounded buffer)
    log_lines: list[str] = field(default_factory=list)

    @property
    def is_running(self) -> bool:
        return self.state == DeploymentState.RUNNING

    def append_log(self, line: str, *, max_lines: int = 500) -> None:
        self.log_lines.append(line)
        if len(self.log_lines) > max_lines:
            self.log_lines = self.log_lines[-max_lines:]


class InstanceRepository:
    def __init__(self) -> None:
        self._items: dict[str, RemoteInstance] = {}
        self._owners: dict[str, str] = {}

    def claim(self, instance_id: str, server_id: str) -> None:
        """The server a record about to be created belongs to."""
        self._owners[instance_id] = server_id

    async def get(self, instance_id: str) -> RemoteInstance | None:
        return self._items.get(instance_id)

    async def save(self, instance: RemoteInstance) -> None:
        if not instance.server_id:
            instance.server_id = self._owners.get(instance.instance_id, "")
        self._items[instance.instance_id] = instance

    async def delete(self, instance_id: str) -> None:
        self._items.pop(instance_id, None)

    async def list_all(self) -> list[RemoteInstance]:
        return list(self._items.values())
