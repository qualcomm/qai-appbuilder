# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""HTTP routes under ``/api/ext/ssh-toolkit`` (login and CSRF are app-wide).

GET    /servers                          Saved servers (never their passwords).
PUT    /servers/{id}                     Save one, and its password if asked to.
DELETE /servers/{id}                     Forget it; the remote host is not touched.
GET    /local-ports/{port}               Whether this computer's port is taken.
POST   /connect                          Test SSH connectivity.
POST   /installation                     What is in the install directory.
GET    /releases                         Releases that have a Linux package.
POST   /install | /start | /deploy       SSE: ``progress`` / ``done`` / ``error``.
POST   /instances/{id}/tunnel/start      Start the service if needed, then tunnel.
POST   /instances/{id}/tunnel/stop
POST   /instances/{id}/refresh           Ask the remote host what is really there.
GET    /instances
DELETE /instances/{id}                   Stop every AppBuilder on that host.
DELETE /instances/{id}/record            Forget a stopped instance.

A saved server has exactly one instance, with the server's id. Install and start are
refused while an AppBuilder runs anywhere on the host.

Field names and frames follow ModelBuilder's ``/api/remote-deploy``; ``server_id`` is an
addition that ties a request to a saved server (and its remembered password). A quiet
stream sends ``: ping`` every 15 s so the browser keeps it open.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Path
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .deploy import (
    _validate_install_dir,
    ConnectRemoteUseCase,
    DeployRemoteUseCase,
    InstallRemoteUseCase,
    ListInstancesUseCase,
    StartRemoteUseCase,
    StopInstanceUseCase,
)
from .errors import (
    RemoteCommandFailedError,
    RemoteInstanceNotFoundError,
    RemotePortInUseError,
    RemoteServerExistsError,
)
from .install_dir import (
    Process,
    find_command,
    health_command,
    parse_probe,
    parse_processes,
    probe_command,
)
from .instances import BUSY_STATES, DeploymentState, InstanceRepository, RemoteInstance
from .releases import ReleaseSource
from .servers import ServerRecord, ServerRepository, resolve_address
from .ssh import AuthMethod, RemoteHost, SshClient

HEARTBEAT_SECONDS = 15.0


@dataclass
class Services:
    ssh: SshClient
    repository: InstanceRepository
    releases: ReleaseSource
    servers: ServerRepository

    @classmethod
    def build(cls, ctx: Any) -> Services:
        data_dir = getattr(ctx, "data_dir", None) or ctx.data_root / "ext_data" / ctx.name
        return cls(
            ssh=SshClient(),
            repository=InstanceRepository(),
            releases=ReleaseSource(
                data_dir / "releases",
                ssl_verify=lambda: ctx.ssl_verify,
                proxy=ctx.proxy_url,
            ),
            servers=ServerRepository(data_dir / "servers.json", ctx.secret_store()),
        )


class ConnectRequest(BaseModel):
    host: str
    ssh_port: int = Field(default=22, ge=1, le=65535)
    username: str
    auth_method: str = Field(default="password", pattern="^(password|private_key)$")
    auth_ref: str = Field(default="", description="Password or key passphrase; kept in memory")
    key_path: str = ""
    server_id: str = ""


class ServerRequest(BaseModel):
    name: str = Field(default="", max_length=200)
    host: str = Field(default="", max_length=253)
    ssh_port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="", max_length=200)
    auth_method: str = Field(default="password", pattern="^(password|private_key)$")
    key_path: str = ""
    remote_port: int = Field(default=28688, ge=1, le=65535)
    release_tag: str = ""
    install_dir: str = Field(default="~/qaiappbuilder", max_length=512)
    remember_password: bool = True
    password: str = Field(default="", description="Stored in the secret store, never returned")


class InstallationRequest(ConnectRequest):
    remote_install_dir: str = Field(default="~/qaiappbuilder", max_length=512)


class DeployRequest(InstallationRequest):
    # An Okta-registered loopback port other than the local app's own 8989, so
    # the tunnel can use the same number here as on the remote host.
    remote_port: int = Field(default=28688, ge=1, le=65535)
    release_tag: str = Field(default="", pattern=r"^(v3\.[0-9]+\.[0-9]+)?$")
    reinstall: str = Field(default="", pattern="^(|keep_data|clean)$")


def _frame(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


def _error_frame(exc: BaseException) -> bytes:
    return _frame(
        "error",
        {
            "type": type(exc).__name__,
            "code": getattr(exc, "code", None) or "remote_deploy.unknown_error",
            "message": str(exc),
        },
    )


def _failed_frame(code: str, message: str) -> bytes:
    return _frame("error", {"type": "InfrastructureError", "code": code, "message": message})


async def with_heartbeat(
    source: AsyncIterator[str], interval: float = HEARTBEAT_SECONDS
) -> AsyncIterator[str | None]:
    """Items of ``source``; ``None`` each time it stayed silent for ``interval``."""
    iterator = source.__aiter__()
    pending: asyncio.Future[str] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(iterator.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield None
                continue
            task, pending = pending, None
            try:
                item = task.result()
            except StopAsyncIteration:
                return
            yield item
    finally:
        if pending is not None:
            pending.cancel()


async def _progress(lines: AsyncIterator[str], steps: list[str]) -> AsyncIterator[bytes]:
    """``progress`` frames; the percentage is a presentation-only estimate."""
    step = 0
    async for line in with_heartbeat(lines):
        if line is None:
            yield b": ping\n\n"
            continue
        for index, keyword in enumerate(steps):
            if keyword in line.lower():
                step = max(step, index)
        yield _frame("progress", {"line": line, "percent": min(95, step * 100 // len(steps))})


def _info(instance: RemoteInstance) -> dict[str, Any]:
    # ``localhost``, not 127.0.0.1: the SSO callback is registered on that origin.
    local = f"http://localhost:{instance.local_port}/chat" if instance.local_port > 0 else ""
    return {
        "instance_id": instance.instance_id,
        "server_id": instance.server_id,
        "host": instance.host,
        "port": instance.port,
        "username": instance.username,
        "state": instance.state.value,
        "install_dir": instance.install_dir,
        "remote_url": instance.remote_url,
        "error_message": instance.error_message,
        "local_port": instance.local_port,
        "local_url": local,
        "tunnel_state": instance.tunnel_state,
    }


def build_router(services: Services) -> APIRouter:
    router = APIRouter(tags=["ssh-toolkit"])
    ssh, repository, servers = services.ssh, services.repository, services.servers
    # SSH credentials of this run's instances; never written to disk.
    hosts: dict[str, RemoteHost] = {}
    deps = {"executor": ssh, "repository": repository}
    install_case = InstallRemoteUseCase(releases=services.releases, **deps)
    start_case = StartRemoteUseCase(**deps)
    deploy_case = DeployRemoteUseCase(releases=services.releases, **deps)

    def with_password(req: ConnectRequest) -> str:
        """What was typed, else the remembered one -- only for the login it was saved with."""
        record = servers.get(req.server_id)
        if req.auth_ref or record is None:
            return req.auth_ref
        saved = (record.host, record.ssh_port, record.username, record.auth_method)
        if (req.host, req.ssh_port, req.username, req.auth_method) != saved:
            return ""
        return servers.password(record.id)

    def remote_of(req: ConnectRequest) -> RemoteHost:
        # An empty password lets SSH try the agent and the default key files.
        return RemoteHost(
            host=req.host,
            port=req.ssh_port,
            username=req.username,
            auth_method=AuthMethod(req.auth_method),
            auth_ref=with_password(req),
            key_path=req.key_path,
        )

    async def prepare(req: DeployRequest) -> tuple[str, dict[str, Any]]:
        """A saved server's instance has its id; without one, host and port identify it."""
        instance_id = req.server_id
        if not instance_id:
            existing = next(
                (
                    i
                    for i in await repository.list_all()
                    if i.host == req.host and i.port == req.remote_port
                ),
                None,
            )
            instance_id = existing.instance_id if existing else str(uuid.uuid4())
        repository.claim(instance_id, req.server_id)
        hosts[instance_id] = remote_of(req)
        kwargs = req.model_dump(exclude={"server_id"})
        kwargs["auth_ref"] = hosts[instance_id].auth_ref
        return instance_id, {"instance_id": instance_id, **kwargs}

    def blank(record: ServerRecord) -> RemoteInstance:
        return RemoteInstance(
            instance_id=record.id,
            server_id=record.id,
            host=record.host,
            port=record.remote_port,
            username=record.username,
            install_dir=record.install_dir,
            state=DeploymentState.UNKNOWN,
        )

    async def processes(remote: RemoteHost) -> list[Process]:
        _code, out, _err = await ssh.run_command(remote, find_command(), timeout=30)
        return parse_processes(out)

    async def adopt(instance: RemoteInstance, found: list[Process]) -> None:
        """What actually runs there wins over what the card says."""
        instance.state = DeploymentState.RUNNING
        instance.error_message = ""
        instance.port = next((p.port for p in found if p.port), instance.port)
        instance.install_dir = next((p.directory for p in found if p.directory), instance.install_dir)
        await repository.save(instance)

    async def refuse_if_running(instance_id: str, req: DeployRequest) -> bytes | None:
        """One AppBuilder per host: nothing is installed or started next to another."""
        found = await processes(hosts[instance_id])
        if not found:
            return None
        instance = await repository.get(instance_id) or RemoteInstance(
            instance_id=instance_id,
            server_id=req.server_id,
            host=req.host,
            port=req.remote_port,
            username=req.username,
            install_dir=req.remote_install_dir,
            state=DeploymentState.UNKNOWN,
        )
        await adopt(instance, found)
        return _failed_frame(
            "remote_deploy.service_running",
            f"QAI Appbuilder is already running on {req.host} (port {instance.port}, "
            f"{instance.install_dir}). Stop it first.",
        )

    async def settle(instance_id: str) -> None:
        """A run that ended without a verdict (lost connection, closed page) is not busy."""
        instance = await repository.get(instance_id)
        if instance is None or instance.state not in BUSY_STATES:
            return
        instance.state = (
            DeploymentState.FAILED
            if instance.state is DeploymentState.STARTING
            else DeploymentState.INSTALL_FAILED
        )
        instance.error_message = instance.error_message or "Interrupted."
        await repository.save(instance)

    async def open_tunnel(instance: RemoteInstance) -> None:
        # The local port MUST equal the remote one: the remote service derives
        # its SSO redirect_uri from the port it bound.
        if instance.tunnel_state == "running" and instance.local_port != instance.port:
            await ssh.stop_tunnel(instance.instance_id)
        instance.local_port = instance.port
        await ssh.start_tunnel(
            instance.instance_id,
            hosts[instance.instance_id],
            local_port=instance.local_port,
            remote_port=instance.port,
        )
        instance.tunnel_state = "running"
        await repository.save(instance)

    async def running_frame(instance_id: str) -> bytes:
        instance = await repository.get(instance_id)
        if instance is None or not instance.is_running:
            return _failed_frame(
                "remote_deploy.deploy_failed",
                (instance.error_message if instance else "") or "Deploy failed.",
            )
        await open_tunnel(instance)
        info = _info(instance)
        return _frame("done", info)

    def sse(instance_id: str, frames: AsyncIterator[bytes]) -> StreamingResponse:
        async def guarded() -> AsyncIterator[bytes]:
            try:
                async for frame in frames:
                    yield frame
            except Exception as exc:  # noqa: BLE001 - reported to the panel
                yield _error_frame(exc)
            finally:
                await settle(instance_id)

        return StreamingResponse(
            guarded(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def server_info(record: ServerRecord) -> dict[str, Any]:
        return {**asdict(record), "has_password": bool(servers.password(record.id))}

    @router.get("/servers")
    async def list_servers() -> dict[str, Any]:
        return {"servers": [server_info(r) for r in servers.list_all()]}

    @router.put("/servers/{server_id}")
    async def save_server(
        req: ServerRequest, server_id: str = Path(pattern="^[A-Za-z0-9_-]{1,64}$")
    ) -> dict[str, Any]:
        record = ServerRecord(id=server_id, **req.model_dump(exclude={"password"}))
        record.address = await asyncio.to_thread(resolve_address, record.host)
        for saved in servers.list_all():
            if not saved.address:  # saved by an older version, or did not resolve then
                saved.address = await asyncio.to_thread(resolve_address, saved.host)
        other = servers.duplicate_of(record)
        if other is not None:
            raise RemoteServerExistsError(record.host, other.name or other.host)
        old = servers.get(server_id)
        where = ("host", "ssh_port", "username", "install_dir")
        instance = await repository.get(server_id)
        if (
            old is not None
            and instance is not None
            and instance.state not in BUSY_STATES
            and any(getattr(old, k) != getattr(record, k) for k in where)
        ):  # what was known is about somewhere else
            await ssh.stop_tunnel(server_id)
            await repository.delete(server_id)
            hosts.pop(server_id, None)
        servers.save(record, req.password)
        return server_info(record)

    @router.delete("/servers/{server_id}")
    async def delete_server(server_id: str) -> dict[str, Any]:
        """Local records only: what runs on the remote host keeps running."""
        instance = await repository.get(server_id)
        if instance is not None and instance.state in BUSY_STATES:
            raise HTTPException(409, "Wait for the running task before removing the server.")
        await ssh.stop_tunnel(server_id)
        await repository.delete(server_id)
        hosts.pop(server_id, None)
        servers.delete(server_id)
        return {"removed": True}

    @router.get("/local-ports/{port}")
    async def local_port(port: int = Path(ge=1, le=65535)) -> dict[str, Any]:
        """``by_instance``: one of our own tunnels holds it."""
        for instance in await repository.list_all():
            if instance.tunnel_state == "running" and instance.local_port == port:
                return {"in_use": True, "by_instance": instance.instance_id}
        try:
            for listener in ssh._bind_loopback_listeners(port):
                listener.close()
        except RemotePortInUseError:
            return {"in_use": True, "by_instance": ""}
        return {"in_use": False, "by_instance": ""}

    @router.post("/connect")
    async def connect(req: ConnectRequest) -> dict[str, Any]:
        kwargs = req.model_dump(exclude={"server_id"})
        kwargs["auth_ref"] = with_password(req)
        result = await ConnectRemoteUseCase(executor=ssh).execute(**kwargs)
        return {"success": result.success, "host": result.host, "message": result.message}

    @router.post("/installation")
    async def installation(req: InstallationRequest) -> dict[str, Any]:
        install_dir = _validate_install_dir(req.remote_install_dir)
        _code, out, _err = await ssh.run_command(
            remote_of(req), probe_command(install_dir), timeout=30
        )
        found = parse_probe(out)
        return {
            "state": found.state.lower(),
            "version": found.version,
            "running": found.running,
            "processes": [asdict(p) for p in await processes(remote_of(req))],
        }

    @router.get("/releases")
    async def releases() -> dict[str, Any]:
        return {
            "releases": [
                {"tag": r.tag, "published_at": r.published_at, "size": r.size}
                for r in await services.releases.list()
            ]
        }

    @router.post("/install")
    async def install(req: DeployRequest) -> StreamingResponse:
        instance_id, kwargs = await prepare(req)

        async def frames() -> AsyncIterator[bytes]:
            steps = ["connecting", "download", "upload", "install", "setup", "done"]
            refusal = await refuse_if_running(instance_id, req)
            if refusal is not None:
                yield refusal
                return
            async for frame in _progress(install_case.stream(**kwargs), steps):
                yield frame
            instance = await repository.get(instance_id)
            if instance is None or instance.state is not DeploymentState.INSTALLED:
                yield _failed_frame(
                    "remote_deploy.install_failed",
                    (instance.error_message if instance else "") or "Install failed.",
                )
                return
            yield _frame("done", {"instance_id": instance_id, "state": instance.state.value})

        return sse(instance_id, frames())

    @router.post("/start")
    async def start(req: DeployRequest) -> StreamingResponse:
        instance_id, kwargs = await prepare(req)

        async def frames() -> AsyncIterator[bytes]:
            steps = ["checking port", "starting", "waiting", "done"]
            refusal = await refuse_if_running(instance_id, req)
            if refusal is not None:
                yield refusal
                return
            async for frame in _progress(start_case.stream(**kwargs), steps):
                yield frame
            yield await running_frame(instance_id)

        return sse(instance_id, frames())

    @router.post("/deploy")
    async def deploy(req: DeployRequest) -> StreamingResponse:
        instance_id, kwargs = await prepare(req)

        async def frames() -> AsyncIterator[bytes]:
            steps = ["connecting", "download", "upload", "setup", "starting", "waiting", "done"]
            refusal = await refuse_if_running(instance_id, req)
            if refusal is not None:
                yield refusal
                return
            async for frame in _progress(deploy_case.stream(**kwargs), steps):
                yield frame
            yield await running_frame(instance_id)

        return sse(instance_id, frames())

    async def known(instance_id: str) -> RemoteInstance:
        instance = await repository.get(instance_id)
        if instance is not None:
            return instance
        record = servers.get(instance_id)
        if record is None:
            raise RemoteInstanceNotFoundError(instance_id)
        instance = blank(record)
        await repository.save(instance)
        return instance

    def remember(instance: RemoteInstance, req: ConnectRequest | None) -> None:
        """Credentials for an existing instance: from the request, else from its server."""
        if req is None:
            record = servers.get(instance.server_id)
            if instance.instance_id in hosts or record is None:
                return
            if record.auth_method == "private_key" and not record.key_path:
                return
            req = ConnectRequest(
                host=record.host,
                ssh_port=record.ssh_port,
                username=record.username,
                auth_method=record.auth_method,
                key_path=record.key_path,
                server_id=record.id,
            )
        if req.host != instance.host or not req.username:
            return
        remote = remote_of(req)
        # an empty password does not replace one this run still remembers
        if remote.auth_ref or req.auth_method != "password" or instance.instance_id not in hosts:
            hosts[instance.instance_id] = remote

    @router.post("/instances/{instance_id}/tunnel/start")
    async def start_tunnel(
        instance_id: str, req: ConnectRequest | None = None
    ) -> dict[str, Any]:
        instance = await known(instance_id)
        remember(instance, req)
        remote = hosts.get(instance_id)
        if remote is None:
            raise RemoteCommandFailedError(
                instance.host, "tunnel", 1, "SSH credentials are no longer available; start it again."
            )
        found = await processes(remote)
        if found:
            await adopt(instance, found)
        else:  # bring the service up first (a no-op when it already answers)
            try:
                async for _line in start_case.stream(
                    instance_id=instance_id,
                    host=remote.host,
                    ssh_port=remote.port,
                    username=remote.username,
                    auth_method=remote.auth_method.value,
                    auth_ref=remote.auth_ref,
                    key_path=remote.key_path,
                    remote_port=instance.port,
                    remote_install_dir=instance.install_dir,
                ):
                    pass
            finally:
                await settle(instance_id)
            instance = await known(instance_id)
            if not instance.is_running:
                raise RemoteCommandFailedError(
                    instance.host, "start.sh", 1, instance.error_message
                )
        await open_tunnel(instance)
        return _info(instance)

    @router.post("/instances/{instance_id}/refresh")
    async def refresh_instance(
        instance_id: str, req: ConnectRequest | None = None
    ) -> dict[str, Any]:
        instance = await known(instance_id)
        remember(instance, req)
        remote = hosts.get(instance_id)
        if remote is None:
            raise RemoteCommandFailedError(
                instance.host, "refresh", 1, "SSH credentials are needed to check the instance."
            )
        if instance.state in BUSY_STATES:  # the run in progress owns the record
            return _info(instance)
        found = await processes(remote)
        record = servers.get(instance.server_id)
        if found:
            await adopt(instance, found)
            return _info(instance)
        if record is not None:  # nothing runs: back to what the card says
            instance.port, instance.install_dir = record.remote_port, record.install_dir
        _code, out, _err = await ssh.run_command(remote, health_command(instance.port), timeout=30)
        if "HEALTHY" in out:  # answering, though no process of ours is visible
            instance.state = DeploymentState.RUNNING
            instance.error_message = ""
        else:
            _code, out, _err = await ssh.run_command(
                remote, probe_command(instance.install_dir), timeout=30
            )
            if parse_probe(out).state != "INSTALLED":
                if instance.state is not DeploymentState.INSTALL_FAILED:
                    instance.state = DeploymentState.NOT_INSTALLED
                    instance.error_message = ""
            elif instance.state not in (
                DeploymentState.INSTALLED,
                DeploymentState.INSTALL_FAILED,
                DeploymentState.FAILED,
            ):
                instance.state = DeploymentState.STOPPED
                instance.error_message = ""
            instance.remote_pid = 0
            await ssh.stop_tunnel(instance_id)
            instance.tunnel_state = "stopped"
        await repository.save(instance)
        return _info(instance)

    @router.post("/instances/{instance_id}/tunnel/stop")
    async def stop_tunnel(instance_id: str) -> dict[str, Any]:
        instance = await known(instance_id)
        await ssh.stop_tunnel(instance_id)
        instance.tunnel_state = "stopped"
        await repository.save(instance)
        return _info(instance)

    @router.get("/instances")
    async def list_instances() -> dict[str, Any]:
        result = await ListInstancesUseCase(repository=repository).execute()
        known_ids = {i.instance_id for i in result.instances}
        unseen = [blank(r) for r in servers.list_all() if r.id not in known_ids]
        return {"instances": [_info(i) for i in [*result.instances, *unseen]]}

    @router.delete("/instances/{instance_id}")
    async def stop_instance(
        instance_id: str, req: ConnectRequest | None = None
    ) -> dict[str, Any]:
        instance = await known(instance_id)
        remember(instance, req)
        # Without credentials the remote service cannot be stopped: say so instead
        # of marking it stopped.
        if instance_id not in hosts:
            raise RemoteCommandFailedError(
                instance.host, "stop", 1, "SSH credentials are needed to stop the service."
            )
        await ssh.stop_tunnel(instance_id)
        instance.tunnel_state = "stopped"
        await repository.save(instance)
        result = await StopInstanceUseCase(**deps).execute(
            instance_id=instance_id, remote=hosts[instance_id]
        )
        left: list[Process] = []
        if not result.stopped:
            left = await processes(hosts[instance_id])
        return {
            "instance_id": result.instance_id,
            "stopped": result.stopped,
            "processes": [asdict(p) for p in left],
        }

    return router
