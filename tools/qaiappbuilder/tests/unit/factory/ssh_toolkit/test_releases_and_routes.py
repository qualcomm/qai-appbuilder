# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Release listing / download, the SSE heartbeat, and the extension in the real host."""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import sys
from pathlib import Path

import httpx
import pytest

from qai_ext_ssh_toolkit.errors import ReleaseError
from qai_ext_ssh_toolkit.releases import Release, ReleaseSource, parse_releases
from qai_ext_ssh_toolkit.routes import with_heartbeat

pytestmark = pytest.mark.unit

_EXT = Path(__file__).resolve().parents[4] / "factory" / "extensions" / "ssh-toolkit"
_PREFIX = "https://github.com/qualcomm/qai-appbuilder/releases/download/"


def _asset(name: str, digest: str | None = "sha256:" + "b" * 64, url: str | None = None) -> dict:
    return {"name": name, "digest": digest, "browser_download_url": url or _PREFIX + name, "size": 5}


def test_only_releases_with_a_verifiable_linux_package_are_offered() -> None:
    linux = "QAIAppBuilder-3.2.1-qairt2.48.40-linux.tar.gz"
    listed = parse_releases(
        [
            {"tag_name": "v3.2.1", "assets": [_asset("x-setup.exe"), _asset(linux)]},
            {"tag_name": "v3.0.0", "assets": [_asset("qaiappbuilder.zip")]},
            {"tag_name": "v3.1.0", "assets": [_asset(linux, digest=None)]},
            {"tag_name": "v3.3.0", "prerelease": True, "assets": [_asset(linux)]},
            {"tag_name": "v3.4.0", "assets": [_asset(linux, url="https://evil.invalid/x")]},
        ]
    )
    assert [r.tag for r in listed] == ["v3.2.1"]


class _Source(ReleaseSource):
    def __init__(self, cache: Path, body: bytes) -> None:
        super().__init__(cache)
        self.body, self.requests = body, 0

    def _client(self) -> httpx.AsyncClient:
        def serve(request: httpx.Request) -> httpx.Response:
            self.requests += 1
            start = int(request.headers.get("range", "bytes=0-")[6:-1])
            return httpx.Response(206 if start else 200, content=self.body[start:])

        return httpx.AsyncClient(transport=httpx.MockTransport(serve))


def _release(body: bytes) -> Release:
    return Release("v3.2.1", "", "p.tar.gz", _PREFIX + "p.tar.gz", len(body), hashlib.sha256(body).hexdigest())


async def test_download_resumes_verifies_and_is_reused(tmp_path: Path) -> None:
    body = b"0123456789" * 100
    source = _Source(tmp_path, body)
    (tmp_path / "p.tar.gz.part").write_bytes(body[:300])
    [_ async for _ in source.download(_release(body))]
    assert (tmp_path / "p.tar.gz").read_bytes() == body
    [_ async for _ in source.download(_release(body))]
    assert source.requests == 1


async def test_download_with_wrong_digest_is_discarded(tmp_path: Path) -> None:
    source = _Source(tmp_path, b"tampered!!")
    with pytest.raises(ReleaseError):
        [_ async for _ in source.download(_release(b"expected!!"))]
    assert list(tmp_path.iterdir()) == []


async def test_a_quiet_stream_gets_heartbeats() -> None:
    async def lines():
        yield "a"
        await asyncio.sleep(0.05)
        yield "b"

    seen = [item async for item in with_heartbeat(lines(), 0.01)]
    assert seen[0] == "a" and seen[-1] == "b" and None in seen


def test_the_builtin_extension_passes_the_package_checks() -> None:
    from qai.platform.user_extensions.manifest import load_manifest
    from qai.platform.user_extensions.package_check import check_package

    manifest = load_manifest(_EXT)
    assert manifest.requires_python == ("paramiko>=5.0,<6.0",)
    check_package(manifest)


def test_the_extension_serves_its_routes_in_the_real_host(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from apps.api._user_extensions_http import AppRouterHost
    from qai.platform.user_extensions import UserExtensionHost

    builtin = tmp_path / "builtin"
    shutil.copytree(_EXT, builtin / "ssh-toolkit", ignore=shutil.ignore_patterns("__pycache__"))
    sink = SimpleNamespace(tool_names=lambda: frozenset())  # it registers no tools
    app = FastAPI()
    host = UserExtensionHost(
        tmp_path / "user", sink, data_root=tmp_path, builtin_root=builtin,
        ssl_verify=lambda: True, proxy_url=lambda: None,
    )
    # the module is already imported from the source tree by the other tests
    for name in [m for m in sys.modules if m.startswith("qai_ext_ssh_toolkit")]:
        monkeypatch.delitem(sys.modules, name)
    host.bind_router_host(AppRouterHost(app, is_available=lambda _n: True))
    host.load_all()
    try:
        status = host.status("ssh-toolkit")
        assert status.state == "loaded" and status.error == ""
        ssh = sys.modules["qai_ext_ssh_toolkit.ssh"]

        async def refuse(self, remote):
            raise sys.modules["qai_ext_ssh_toolkit.errors"].RemoteSshConnectError(remote.host, "no")

        monkeypatch.setattr(ssh.SshClient, "test_connection", refuse)
        client = TestClient(app)
        base = "/api/ext/ssh-toolkit"
        assert client.get(base + "/instances").json() == {"instances": []}
        body = {"host": "h", "username": "u", "auth_ref": "pw"}
        stream = client.post(base + "/install", json=body)
        assert "event: error" in stream.text and "remote_deploy.ssh_connect_failed" in stream.text
        assert "event: done" not in stream.text
        assert client.post(base + "/install", json={**body, "release_tag": "v3;x"}).status_code == 422
        (failed,) = client.get(base + "/instances").json()["instances"]
        record = f"{base}/instances/{failed['instance_id']}/record"

        # stopping forgets the credentials; opening again takes them from the request
        async def dead(self, remote, command, *, timeout=0):
            return 0, "DEAD", ""

        monkeypatch.setattr(ssh.SshClient, "run_command", dead)
        one = f"{base}/instances/{failed['instance_id']}"
        assert client.delete(one).json()["stopped"] is True
        errors = sys.modules["qai_ext_ssh_toolkit.errors"]
        with pytest.raises(errors.RemoteCommandFailedError, match="credentials"):
            client.post(one + "/tunnel/start")

        async def unreachable(self, remote, command, *, timeout=0):
            assert remote.auth_ref == "pw"  # taken from the request
            raise errors.RemoteSshConnectError(remote.host, "no")

        monkeypatch.setattr(ssh.SshClient, "run_command", unreachable)
        with pytest.raises(errors.RemoteSshConnectError):
            client.post(one + "/tunnel/start", json=body)

        # refresh records what the remote host answers
        answers = {"health": "HEALTHY", "probe": "INSTALLED"}

        async def answer(self, remote, command, *, timeout=0):
            return 0, answers["probe" if "echo INSTALLED" in command else "health"], ""

        monkeypatch.setattr(ssh.SshClient, "run_command", answer)
        assert client.post(one + "/refresh", json=body).json()["state"] == "running"
        answers["health"] = ""
        assert client.post(one + "/refresh", json=body).json()["state"] == "stopped"
        answers["probe"] = "EMPTY"
        assert client.post(one + "/refresh", json=body).json()["state"] == "install_failed"
        assert client.delete(record).json()["removed"] is True
        assert client.get(base + "/instances").json() == {"instances": []}
    finally:
        host.unload_all()
    assert TestClient(app).get("/api/ext/ssh-toolkit/instances").status_code == 404


async def test_a_rate_limited_api_falls_back_to_saved_then_built_in(tmp_path: Path) -> None:
    class Api(ReleaseSource):
        status = 403

        def _client(self) -> httpx.AsyncClient:
            linux = "QAIAppBuilder-3.9.0-linux.tar.gz"
            body = [{"tag_name": "v3.9.0", "assets": [_asset(linux)]}]
            return httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(self.status, json=body))
            )

    assert [r.tag for r in await Api(tmp_path).list()] == ["v3.2.1", "v3.2.0"]
    online = Api(tmp_path)
    online.status = 200
    await online.list()
    assert [r.tag for r in await Api(tmp_path).list()] == ["v3.9.0"]


async def test_a_restart_keeps_the_instances_but_not_their_state(tmp_path: Path) -> None:
    from qai_ext_ssh_toolkit.instances import DeploymentState, InstanceRepository, RemoteInstance

    path = tmp_path / "instances.json"
    first = InstanceRepository(path)
    first.claim("a", "srv")
    await first.save(RemoteInstance("a", "h", 28688, "u", DeploymentState.RUNNING, local_port=28688, tunnel_state="running"))
    await first.save(RemoteInstance("b", "h", 8989, "u", DeploymentState.INSTALLING))
    await first.save(RemoteInstance("c", "i", 8989, "u", DeploymentState.STOPPED))
    await first.delete("c")

    again = {i.instance_id: i for i in await InstanceRepository(path).list_all()}
    assert sorted(again) == ["a", "b"]
    assert {i.state for i in again.values()} == {DeploymentState.UNKNOWN}
    assert again["a"].server_id == "srv" and again["a"].tunnel_state == "stopped"
    saved = path.read_text(encoding="utf-8")
    assert "auth" not in saved and "running" not in saved and "installing" not in saved

    path.write_text("not json", encoding="utf-8")
    assert await InstanceRepository(path).list_all() == []


class Secrets:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def exists(self, key: str) -> bool:
        return key in self.data

    def get(self, key: str) -> str:
        return self.data[key]

    def set(self, key: str, value: str) -> None:
        self.data[key] = value

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


def test_a_password_is_remembered_only_on_request_and_only_for_its_login(tmp_path: Path) -> None:
    from qai_ext_ssh_toolkit.servers import ServerRecord, ServerRepository

    path, secrets = tmp_path / "servers.json", Secrets()
    repo = ServerRepository(path, secrets)
    repo.save(ServerRecord("s", host="h", username="u"), "pw")
    assert repo.password("s") == "pw" and "pw" not in path.read_text(encoding="utf-8")
    repo.save(ServerRecord("s", host="h", username="u", name="renamed"))  # nothing typed
    assert repo.password("s") == "pw"
    assert ServerRepository(path, secrets).get("s").name == "renamed"

    repo.save(ServerRecord("s", host="other", username="u"))  # never sent to another host
    assert repo.password("s") == ""
    repo.save(ServerRecord("s", host="h", username="u"), "pw")
    repo.save(ServerRecord("s", host="h", username="u", remember_password=False), "pw")
    assert secrets.data == {}
    repo.save(ServerRecord("s", host="h", username="u"), "pw")
    repo.delete("s")
    assert secrets.data == {} and repo.list_all() == []


def test_saved_servers_supply_the_password_and_own_their_instances(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from qai_ext_ssh_toolkit.instances import InstanceRepository
    from qai_ext_ssh_toolkit.routes import Services, build_router
    from qai_ext_ssh_toolkit.servers import ServerRepository

    seen: list[str] = []

    class Ssh:
        async def test_connection(self, remote):
            seen.append(remote.auth_ref)
            return True

        async def run_command(self, remote, command, *, timeout=0):
            seen.append(remote.auth_ref)
            return 0, "HEALTHY", ""

        async def stop_tunnel(self, instance_id):
            pass

        def _bind_loopback_listeners(self, port):
            return []

    (tmp_path / "instances.json").write_text(
        '[{"instance_id": "i", "server_id": "s", "host": "h", "port": 28688, "username": "u"}]',
        encoding="utf-8",
    )
    services = Services(
        ssh=Ssh(),
        repository=InstanceRepository(tmp_path / "instances.json"),
        releases=None,
        servers=ServerRepository(tmp_path / "servers.json", Secrets()),
    )
    app = FastAPI()
    app.include_router(build_router(services))
    client = TestClient(app)

    saved = client.put("/servers/s", json={"host": "h", "username": "u", "password": "pw"}).json()
    assert saved["has_password"] is True and "pw" not in str(saved)
    body = {"server_id": "s", "host": "h", "username": "u"}
    client.post("/connect", json=body)
    client.post("/connect", json={**body, "host": "elsewhere"})
    assert seen == ["pw", ""]

    (instance,) = client.get("/instances").json()["instances"]
    assert instance["state"] == "unknown" and instance["server_id"] == "s"
    # no body: the saved server is enough
    assert client.post("/instances/i/refresh").json()["state"] == "running"
    assert seen[-1] == "pw"
    assert client.get("/local-ports/28688").json() == {"in_use": False, "by_instance": ""}

    assert client.delete("/servers/s").json() == {"removed": True, "instances": 1}
    assert client.get("/instances").json() == {"instances": []}
    assert client.get("/servers").json() == {"servers": []}


async def test_upload_reports_progress_and_raises_a_failed_transfer(monkeypatch) -> None:
    from qai_ext_ssh_toolkit.ssh import SshClient

    def put(self, host, local, remote, progress=None) -> None:
        for sent in (10, 11, 60, 100):
            progress(sent, 100)
        if remote == "/fail":
            raise OSError("disk full")

    monkeypatch.setattr(SshClient, "_put_file_sync", put)
    assert [p async for p in SshClient().upload(None, "a", "/ok")] == [10, 60, 100]
    with pytest.raises(OSError):
        [p async for p in SshClient().upload(None, "a", "/fail")]
