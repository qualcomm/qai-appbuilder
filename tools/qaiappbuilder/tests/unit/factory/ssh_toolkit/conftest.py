# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Shared doubles for the ``remote_deploy`` unit tests.

``SshExecutorPort`` and ``RemoteInstanceRepositoryPort`` are ``Protocol``s
(``qai/remote_deploy/application/ports.py``), so the whole deploy pipeline can
be exercised without paramiko, an SSH server, or a board.
"""

from __future__ import annotations

from typing import AsyncIterator

import pytest

import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[4] / "factory" / "extensions" / "ssh-toolkit" / "python")
)

from qai_ext_ssh_toolkit.deploy import DeployRemoteUseCase  # noqa: E402
from qai_ext_ssh_toolkit.errors import RemoteCommandFailedError  # noqa: E402
from qai_ext_ssh_toolkit.instances import InstanceRepository, RemoteInstance  # noqa: E402
from qai_ext_ssh_toolkit.releases import Release  # noqa: E402
from qai_ext_ssh_toolkit.ssh import RemoteHost  # noqa: E402

#: Minimal kwargs accepted by ``DeployRemoteUseCase.stream``.
_BASE_KWARGS = dict(
    instance_id="i-1",
    host="board.local",
    ssh_port=22,
    username="radxa",
    auth_method="password",
    auth_ref="pw",
)


class FakeSshExecutor:
    """Scriptable ``SshClient`` double.

    ``stream_failures`` maps a substring of a streamed command to the exit code
    it should fail with; commands not listed stream two lines and succeed.
    ``commands`` records every command in call order, so a test can assert both
    what a step looked like and that a later step was never reached.
    """

    def __init__(self, stream_failures: dict[str, int] | None = None) -> None:
        self.stream_failures = stream_failures or {}
        self.commands: list[str] = []
        self.uploads: list[tuple[str, str]] = []
        self.board_state = "EMPTY"
        self.tunnels: dict[str, tuple[int, int]] = {}

    def command_matching(self, needle: str) -> str:
        """Return the single recorded command containing ``needle``."""
        matches = [c for c in self.commands if needle in c]
        assert len(matches) == 1, (
            f"expected exactly 1 command matching {needle!r}, got {matches}"
        )
        return matches[0]

    def ran(self, needle: str) -> bool:
        return any(needle in c for c in self.commands)

    async def test_connection(self, host: RemoteHost) -> bool:
        return True

    async def run_command(
        self, host: RemoteHost, command: str, *, timeout: int = 300
    ) -> tuple[int, str, str]:
        self.commands.append(command)
        if "echo INSTALLED" in command:
            return 0, self.board_state, ""
        if "ss -tlnp" in command:
            return 0, "", ""  # port free
        if "setsid nohup" in command:
            return 0, "PID:4242", ""
        if "STILL_ALIVE" in command:
            # Stop's kill/pkill-and-verify probe — default to "the process
            # died", i.e. the happy path. Tests exercising the "still alive
            # after kill" path override this via a dedicated executor.
            return 0, "DEAD", ""
        if "curl -sf" in command:
            return 0, "READY", ""
        return 0, "", ""

    async def stream_command(
        self, host: RemoteHost, command: str, *, timeout: int = 600
    ) -> AsyncIterator[str]:
        self.commands.append(command)
        yield "line one"
        yield "line two"
        for needle, exit_code in self.stream_failures.items():
            if needle in command:
                raise RemoteCommandFailedError(
                    host.host, command, exit_code, "remote said: boom"
                )

    async def upload(
        self, host: RemoteHost, local_path: str, remote_path: str
    ) -> AsyncIterator[int]:
        self.uploads.append((local_path, remote_path))
        yield 100

    async def start_tunnel(
        self,
        instance_id: str,
        host: RemoteHost,
        *,
        local_port: int,
        remote_port: int,
    ) -> int:
        self.tunnels[instance_id] = (local_port, remote_port)
        return local_port

    async def stop_tunnel(self, instance_id: str) -> None:
        self.tunnels.pop(instance_id, None)

    async def tunnel_state(self, instance_id: str) -> str:
        return "running" if instance_id in self.tunnels else "stopped"


class OccupiedPortExecutor(FakeSshExecutor):
    """Reports the application port as already listening.

    ``healthy`` decides whether ``/api/system/health`` answers, i.e. whether the
    listener is our service or an unrelated process.
    """

    def __init__(self, *, healthy: bool) -> None:
        super().__init__()
        self.healthy = healthy

    async def run_command(
        self, host: RemoteHost, command: str, *, timeout: int = 300
    ) -> tuple[int, str, str]:
        self.commands.append(command)
        if "ss -tlnp" in command:
            return 0, "LISTEN 0 128 127.0.0.1:28688 users:(('other',pid=99))", ""
        if "echo HEALTHY" in command:
            return (0, "HEALTHY", "") if self.healthy else (1, "", "")
        return 0, "", ""


class StillAliveExecutor(FakeSshExecutor):
    """Stop's kill/pkill-and-verify probe reports the process is still alive.

    Reproduces a process that ignores both the initial signal and the -9
    escalation (or a pkill pattern that never matched), so Stop must report
    failure rather than assuming the fire-and-forget kill worked.
    """

    async def run_command(
        self, host: RemoteHost, command: str, *, timeout: int = 300
    ) -> tuple[int, str, str]:
        self.commands.append(command)
        if "STILL_ALIVE" in command:
            return 0, "STILL_ALIVE", ""
        return 0, "", ""


class HangingLaunchExecutor(FakeSshExecutor):
    """The launch command never returns an exit status.

    Reproduces the real board behaviour: the detached service keeps an fd
    inherited from the SSH channel, so sshd never closes the session and the
    executor's read times out. The service is nevertheless up, so the health
    probe answers READY and the pid is readable from the file the launcher
    wrote. Start must survive this rather than reporting a failed deploy.
    """

    async def run_command(
        self, host: RemoteHost, command: str, *, timeout: int = 300
    ) -> tuple[int, str, str]:
        self.commands.append(command)
        if "ss -tlnp" in command:
            return 0, "", ""  # port free
        if "setsid nohup" in command:
            raise TimeoutError("timed out reading from the SSH channel")
        if "cat /tmp/qai_ssh_toolkit" in command:
            return 0, "4242\n", ""
        if "curl -sf" in command:
            return 0, "READY", ""
        return 0, "", ""


class FakeReleases:
    """``ReleaseSource`` double: two releases, nothing is really downloaded."""

    def __init__(self) -> None:
        self.downloaded: list[str] = []

    async def resolve(self, tag: str) -> Release:
        tag = tag or "v3.2.1"
        name = f"QAIAppBuilder-{tag[1:]}-linux.tar.gz"
        return Release(tag, "", name, "https://example.invalid/" + name, 10, "a" * 64)

    async def download(self, release: Release) -> AsyncIterator[str]:
        self.downloaded.append(release.tag)
        yield "Downloaded and sha256 verified."

    def path_of(self, release: Release) -> Path:
        return Path("cache") / release.asset_name


class DeployHarness:
    """Bundles the use case with its doubles and a drain helper."""

    def __init__(self, stream_failures: dict[str, int] | None = None) -> None:
        self.executor = FakeSshExecutor(stream_failures)
        self.repository = InstanceRepository()
        self.use_case = DeployRemoteUseCase(
            executor=self.executor, repository=self.repository, releases=FakeReleases()
        )

    async def drain(self, **overrides) -> list[str]:
        """Run the deploy generator to completion, returning all yielded lines."""
        lines: list[str] = []
        async for line in self.use_case.stream(**{**_BASE_KWARGS, **overrides}):
            lines.append(line)
        return lines

    async def instance(self, instance_id: str = "i-1") -> RemoteInstance:
        found = await self.repository.get(instance_id)
        assert found is not None, f"instance {instance_id!r} was never saved"
        return found


@pytest.fixture
def harness():
    """Factory: ``harness()`` or ``harness({"setup.sh": 1})``."""
    return DeployHarness


@pytest.fixture
def fake_executor():
    """The ``FakeSshExecutor`` class itself (tests instantiate it).

    Exposed as a fixture because the test directory is not a package, so test
    modules cannot import from ``conftest`` directly.
    """
    return FakeSshExecutor


@pytest.fixture
def occupied_port_executor():
    """The ``OccupiedPortExecutor`` class itself."""
    return OccupiedPortExecutor


@pytest.fixture
def hanging_launch_executor():
    """The ``HangingLaunchExecutor`` class itself."""
    return HangingLaunchExecutor


@pytest.fixture
def still_alive_executor():
    """The ``StillAliveExecutor`` class itself."""
    return StillAliveExecutor


@pytest.fixture
def repository():
    """A fresh in-memory instance repository."""
    return InstanceRepository()


@pytest.fixture
def releases() -> FakeReleases:
    return FakeReleases()
