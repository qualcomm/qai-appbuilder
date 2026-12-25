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
        # nothing was looked at on the host, so there is nothing to record
        assert client.get(base + "/instances").json() == {"instances": []}
        assert client.put(base + "/servers/s", json={"host": "h", "username": "u"}).status_code == 200
        one = base + "/instances/s"

        async def dead(self, remote, command, *, timeout=0):
            return 0, "DEAD", ""

        monkeypatch.setattr(ssh.SshClient, "run_command", dead)
        assert client.delete(one).json()["stopped"] is True
        errors = sys.modules["qai_ext_ssh_toolkit.errors"]

        async def unreachable(self, remote, command, *, timeout=0):
            assert remote.auth_ref == "pw"  # taken from the request
            raise errors.RemoteSshConnectError(remote.host, "no")

        monkeypatch.setattr(ssh.SshClient, "run_command", unreachable)
        with pytest.raises(errors.RemoteSshConnectError):
            client.post(one + "/tunnel/start", json=body)

        # refresh records what the remote host answers
        answers = {"health": "HEALTHY", "probe": "INSTALLED", "find": ""}

        async def answer(self, remote, command, *, timeout=0):
            key = "probe" if "echo INSTALLED" in command else "find" if "qai_all" in command else "health"
            return 0, answers[key], ""

        monkeypatch.setattr(ssh.SshClient, "run_command", answer)
        assert client.post(one + "/refresh", json=body).json()["state"] == "running"
        answers["health"] = ""
        assert client.post(one + "/refresh", json=body).json()["state"] == "stopped"
        answers["probe"] = "EMPTY"
        assert client.post(one + "/refresh", json=body).json()["state"] == "not_installed"
        assert client.delete(base + "/servers/s").status_code == 200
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


class FakeHost:
    """An SSH client for one host: what runs on it and what is installed."""

    def __init__(self) -> None:
        self.passwords: list[str] = []
        self.processes = ""
        self.installed = True
        self.stoppable = True
        self.commands: list[str] = []

    async def test_connection(self, remote):
        self.passwords.append(remote.auth_ref)
        return True

    async def run_command(self, remote, command, *, timeout=0):
        self.passwords.append(remote.auth_ref)
        self.commands.append(command)
        if "STILL_ALIVE" in command:
            if not self.stoppable:
                return 0, "STILL_ALIVE", ""
            self.processes = ""
            return 0, "DEAD", ""
        if "qai_all" in command:
            return 0, self.processes, ""
        if "echo INSTALLED" in command:
            return 0, "INSTALLED" if self.installed else "EMPTY", ""
        return 0, "", ""

    async def stop_tunnel(self, instance_id):
        pass

    async def start_tunnel(self, instance_id, remote, *, local_port, remote_port):
        return local_port

    def _bind_loopback_listeners(self, port):
        return []


def _client(tmp_path: Path, host: FakeHost):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from qai_ext_ssh_toolkit.instances import InstanceRepository
    from qai_ext_ssh_toolkit.routes import Services, build_router
    from qai_ext_ssh_toolkit.servers import ServerRepository

    services = Services(
        ssh=host,
        repository=InstanceRepository(),
        releases=None,
        servers=ServerRepository(tmp_path / "servers.json", Secrets()),
    )
    app = FastAPI()
    app.include_router(build_router(services))
    return TestClient(app, raise_server_exceptions=False)


def test_a_saved_server_has_one_instance_whose_state_comes_from_the_host(tmp_path: Path) -> None:
    host = FakeHost()
    client = _client(tmp_path, host)
    saved = client.put("/servers/s", json={"host": "127.0.0.1", "username": "u", "password": "pw"}).json()
    assert saved["has_password"] is True and "pw" not in str(saved) and saved["address"] == "127.0.0.1"
    body = {"server_id": "s", "host": "127.0.0.1", "username": "u"}
    client.post("/connect", json=body)
    client.post("/connect", json={**body, "host": "elsewhere"})
    assert host.passwords == ["pw", ""]  # never sent to another host

    (instance,) = client.get("/instances").json()["instances"]
    assert (instance["instance_id"], instance["state"]) == ("s", "unknown")
    assert client.post("/instances/s/refresh").json()["state"] == "stopped"

    # something started from another directory and port is found, and shown as it is
    host.processes = "PROC 42 8989 /home/u/other"
    running = client.post("/instances/s/refresh").json()
    assert (running["state"], running["port"], running["install_dir"]) == ("running", 8989, "/home/u/other")

    # nothing is installed or started next to it
    for route in ("/install", "/start", "/deploy"):
        stream = client.post(route, json=body).text
        assert "remote_deploy.service_running" in stream and "/home/u/other" in stream
    # opening reaches what runs instead of starting a second one
    host.commands.clear()
    assert client.post("/instances/s/tunnel/start").json()["local_port"] == 8989
    assert not any("setsid" in c for c in host.commands)

    host.stoppable = False
    failed = client.delete("/instances/s").json()
    assert failed["stopped"] is False and failed["processes"][0]["pid"] == 42
    host.stoppable = True
    assert client.delete("/instances/s").json()["stopped"] is True
    after = client.post("/instances/s/refresh").json()
    assert (after["state"], after["port"], after["install_dir"]) == ("stopped", 28688, "~/qaiappbuilder")

    assert client.delete("/servers/s").json() == {"removed": True}
    assert client.get("/instances").json() == {"instances": []}


def test_a_machine_is_added_only_once(tmp_path: Path, monkeypatch) -> None:
    from qai_ext_ssh_toolkit import routes

    addresses = {"board": "10.0.0.5", "10.0.0.5": "10.0.0.5", "other": "10.0.0.6", "gone": ""}
    monkeypatch.setattr(routes, "resolve_address", lambda host: addresses[host.lower()])
    # a card saved before addresses were recorded
    (tmp_path / "servers.json").write_text('[{"id": "old", "host": "10.0.0.7"}]', encoding="utf-8")
    addresses.update({"10.0.0.7": "10.0.0.7", "old-name": "10.0.0.7"})
    client = _client(tmp_path, FakeHost())

    def put(server_id: str, host: str):
        return client.put(f"/servers/{server_id}", json={"host": host, "username": "u"})

    assert put("f", "old-name").status_code != 200
    assert put("a", "10.0.0.5").status_code == 200
    assert put("a", "10.0.0.5").status_code == 200  # saving itself again
    assert put("b", "board").status_code != 200  # the same address under its name
    assert put("c", "other").status_code == 200
    assert put("d", "gone").status_code == 200
    assert put("e", "GONE").status_code != 200  # unresolvable: compared as typed
    assert sorted(s["id"] for s in client.get("/servers").json()["servers"]) == ["a", "c", "d", "old"]


def test_processes_are_read_from_the_find_script_output() -> None:
    from qai_ext_ssh_toolkit.install_dir import parse_processes

    out = "PROC 7 28688 /home/a b/qai\nPROC 8 0 \nnoise\nPROC x 1 /p\n"
    assert [(p.pid, p.port, p.directory) for p in parse_processes(out)] == [
        (7, 28688, "/home/a b/qai"),
        (8, 0, ""),
    ]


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
