# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The Linux package is fetched by this computer and uploaded; the board never
talks to GitHub. Tag and install directory are spliced into shell commands, so
anything unexpected is refused before a command is sent.
"""

from __future__ import annotations

import pytest

from conftest import FakeReleases
from qai_ext_ssh_toolkit.deploy import InstallRemoteUseCase
from qai_ext_ssh_toolkit.errors import RemoteHostValidationError
from qai_ext_ssh_toolkit.install_dir import parse_probe

pytestmark = pytest.mark.unit

_KWARGS = {
    "instance_id": "i-1",
    "host": "board.local",
    "ssh_port": 22,
    "username": "radxa",
    "auth_method": "password",
    "auth_ref": "pw",
}


async def _drain(gen) -> list[str]:
    return [line async for line in gen]


async def test_package_is_uploaded_verified_and_extracted(fake_executor, repository) -> None:
    executor, releases = fake_executor(), FakeReleases()
    install = InstallRemoteUseCase(executor=executor, repository=repository, releases=releases)

    await _drain(install.stream(**_KWARGS, release_tag="v3.2.0", remote_install_dir="/opt/qai/app/"))

    assert releases.downloaded == ["v3.2.0"]
    ((local, remote),) = executor.uploads
    assert local.endswith("QAIAppBuilder-3.2.0-linux.tar.gz")
    extract = executor.command_matching("tar -xzf")
    assert f"{'a' * 64}  {remote}' | sha256sum -c -" in extract
    assert extract.index("sha256sum") < extract.index("tar -xzf")
    assert 'mv "$_TMP" /opt/qai/app\n' in extract
    # same filesystem as the target: the move cannot stop half way
    assert '_TMP=$(mktemp -d "$(dirname /opt/qai/app)/.qai_ssh_toolkit_XXXXXX")' in extract
    assert "cd /opt/qai/app && bash setup.sh --no-frontend" in executor.command_matching("setup.sh")
    assert not executor.ran("curl") and not executor.ran("github.com")


async def test_installed_board_is_not_downloaded_again(fake_executor, repository) -> None:
    executor, releases = fake_executor(), FakeReleases()
    executor.board_state = "INSTALLED"
    install = InstallRemoteUseCase(executor=executor, repository=repository, releases=releases)

    await _drain(install.stream(**_KWARGS))

    assert releases.downloaded == [] and executor.uploads == []
    assert executor.ran("setup.sh")


@pytest.mark.parametrize(
    "path", ["", "/", "~", "~/", "/opt", "relative/dir", "~/a b", "/a/$(x)", "/a/../b", "/a/b;rm", "/a/b\n"]
)
async def test_unsafe_install_directory_is_refused(fake_executor, repository, path) -> None:
    executor = fake_executor()
    install = InstallRemoteUseCase(executor=executor, repository=repository, releases=FakeReleases())

    with pytest.raises(RemoteHostValidationError):
        await _drain(install.stream(**_KWARGS, remote_install_dir=path))

    assert executor.commands == []


@pytest.mark.parametrize("mode", ["keep_data", "clean"])
async def test_reinstall_replaces_only_when_asked(fake_executor, repository, mode) -> None:
    executor, releases = fake_executor(), FakeReleases()
    executor.board_state = "INSTALLED\nversion=3.2.0\nrunning=1"
    install = InstallRemoteUseCase(executor=executor, repository=repository, releases=releases)

    await _drain(install.stream(**_KWARGS, reinstall=mode))

    script = executor.command_matching("tar -xzf")
    # nothing is stopped or removed before the new package is verified and unpacked
    assert script.index("sha256sum") < script.index("build_info.json") < script.index("kill $_P")
    assert ("rm -rf ~/qaiappbuilder\n" in script) is (mode == "clean")
    assert ("kept $_n" in script) is (mode == "keep_data")


def test_probe_output_is_read() -> None:
    found = parse_probe("INSTALLED\nversion=3.2.1\nrunning=1\n")
    assert (found.state, found.version, found.running) == ("INSTALLED", "3.2.1", True)
    assert parse_probe("EMPTY\n").state == "EMPTY"
    assert parse_probe("").state == "OCCUPIED"
