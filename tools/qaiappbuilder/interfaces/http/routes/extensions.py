# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""User-extension management routes (design doc §7).

* ``GET  /api/extensions``                -- every known extension and its status
* ``POST /api/extensions/reload``         -- unload all, scan ``<data>/extensions`` again
* ``POST /api/extensions/{name}/reload``  -- reload one extension
* ``POST /api/extensions/{name}/enable``  -- switch on (persisted) and load
* ``POST /api/extensions/{name}/disable`` -- switch off (persisted) and unload
* ``DELETE /api/extensions/{name}?purge_data=true`` -- uninstall: delete the
  directory; ``purge_data`` also deletes its data directory, secrets, settings
* ``GET  /api/extensions/{name}/settings`` -- the settings card (secret values
  are never returned, only ``is_set``)
* ``GET  /api/extensions/{name}/config`` / ``PUT`` ``{"values": {...}}`` -- MB's
  ``settings_schema`` endpoint, same paths and shapes as ModelBuilder:
  ``{"values": {...}, "secrets_set": {...}}``; a bad value -> ``422
  extension_config_invalid`` (MB's code; ``details.field_errors`` added)
* ``POST /api/extensions/install/upload`` -- multipart ``file`` (a .zip):
  unpack + validate, return the capability summary with a ``token``. Runs
  no extension code.
* ``POST /api/extensions/install/folder`` -- ``{"path": "..."}``: the same
  for a local folder (the backend runs on the user's machine).
* ``POST /api/extensions/install/folder-upload`` -- multipart: parallel
  ``files`` + ``paths`` fields, a folder picked in the browser (works when
  the browser is not on the backend's machine).
* ``POST /api/extensions/install/{token}`` -- ``{"replace": bool}``: install
  the staged extension and load it; ``409 extensions.exists`` when one with
  that name is installed and ``replace`` is false.
* ``DELETE /api/extensions/install/{token}`` -- discard a staged install
* ``GET  /api/extensions/ui`` -- the composer's Extension menu: loaded
  extensions with ``ui``, their action buttons and dialog fields, and their
  slash ``commands`` (only the ones the extension owns and can run)
* ``POST /api/extensions/{name}/actions/{action_id}`` -- ``{"values",
  "conversation_id", "tab_id", "lang", "arg"}``: run a dialog's action (``arg`` = the text
  after a slash command's name); returns
  ``{"ok", "message", "prompt", "open_panel"}``. Bad fields -> ``400
  extensions.invalid_action_values``; an exception in the handler -> 200
  with ``ok: false`` (it is the extension's error, not the request's).
  ``GET .../settings`` also returns ``actions``: the buttons declared with
  ``ui.actions[].in_settings`` (run them through ``POST .../actions/{id}``)
* ``PUT  /api/extensions/{name}/settings`` -- ``{"values": {key: value|null}}``;
  ``400 extensions.invalid_settings`` with ``details.field_errors``

A reload takes effect at once: tools and skills appear / change / disappear
without restarting. A failing extension is reported in its status (HTTP 200);
it never fails the request. Extension code runs synchronously, so the
operations run in a worker thread.

``503 extensions.unavailable`` when the host is not wired (stripped-down
containers); ``404 extensions.not_found`` for an unknown extension name.
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, File, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as StarletteUploadFile

from qai.platform.errors import (
    ConflictError,
    ExternalServiceError,
    NotFoundError,
    ValidationError,
)
from qai.platform.logging import get_logger
from qai.platform.user_extensions import (
    BuiltinExtensionError,
    ConfigValidationError,
    ExtensionStatus,
    InstallError,
    ManifestError,
    UnknownExtensionError,
    run_action,
)
from qai.platform.user_extensions.dependencies import DependencyError, install_requirements
from qai.platform.user_extensions.installer import MAX_FILES

_LOG = get_logger("interfaces.http.extensions")

if TYPE_CHECKING:  # pragma: no cover
    from apps.api._user_extensions_di import UserExtensionManager
    from apps.api.di import Container

__all__ = ["build_router", "status_to_wire"]


class SettingsUpdate(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class SandboxUpdate(BaseModel):
    enabled: bool


class ConfigUpdate(BaseModel):
    """MB ``ExtensionConfigRequest`` (``extra=forbid``)."""

    model_config = {"extra": "forbid"}
    values: dict[str, Any]


class FolderInstall(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class InstallCommit(BaseModel):
    replace: bool = False


class ActionRun(BaseModel):
    conversation_id: str = Field(default="", max_length=128)
    tab_id: str = Field(default="", max_length=128)
    #: The UI language, for a message the handler writes itself (empty = not said).
    lang: str = Field(default="", max_length=16)
    #: The text after a slash command's name (``/name text``); empty for a button.
    arg: str = Field(default="", max_length=2000)


#: Upload cap; the archive is also capped unpacked (installer.MAX_TOTAL_BYTES).
_MAX_UPLOAD_BYTES = 100 * 1024 * 1024


def status_to_wire(status: ExtensionStatus) -> dict[str, Any]:
    """One extension's status as the HTTP API returns it."""
    return {
        "name": status.name,
        "version": status.version,
        "state": status.state,
        "error": status.error,
        "tools": list(status.tools),
        "skills": list(status.skills),
        "warnings": list(status.warnings),
        "prompts": dict(status.prompts),
        "mcp_servers": list(status.mcp_servers),
        "routes": list(status.routes),
        "available": status.available,
        "unavailable_detail": status.unavailable_detail,
        "builtin": status.builtin,
        "missing_python": list(status.missing_python),
        "sandbox": status.sandbox,
    }


def build_router(*, container: Container) -> APIRouter:  # noqa: PLR0915 - one closure per route
    router = APIRouter(prefix="/api/extensions", tags=["extensions"])

    def _manager() -> UserExtensionManager:
        manager: UserExtensionManager | None = getattr(container, "user_extensions", None)
        if manager is None:
            raise ExternalServiceError(
                "extensions.unavailable",
                "user extensions are not available in this build",
                service="extensions",
            )
        return manager

    def _listing(manager: UserExtensionManager) -> dict[str, Any]:
        return {
            "directory": str(manager.host.scan_root),
            "builtin_directory": str(manager.host.builtin_root or ""),
            "extensions": [status_to_wire(s) for s in manager.statuses],
        }

    @router.get("")
    async def list_extensions() -> dict[str, Any]:
        return _listing(_manager())

    @router.post("/reload")
    async def reload_all() -> dict[str, Any]:
        manager = _manager()
        await run_in_threadpool(manager.reload_all)
        await manager.sync_runtime()
        return _listing(manager)

    async def _run(name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Run a (sync) manager operation in a worker thread, then bring the
        async parts of the app (MCP servers) in line with the result."""
        try:
            result = await run_in_threadpool(fn, *args, **kwargs)
        except UnknownExtensionError:
            raise NotFoundError("extensions.not_found", "extension", name) from None
        except BuiltinExtensionError:
            raise ConflictError(
                "extensions.builtin",
                f"{name} ships with the app: it can be disabled, not uninstalled or replaced",
            ) from None
        except ManifestError as exc:
            raise ValidationError("extensions.invalid_manifest", str(exc)) from None
        except ConfigValidationError as exc:
            raise ValidationError(
                "extensions.invalid_settings",
                "some settings are invalid",
                field_errors={k: [v] for k, v in exc.errors.items()},
            ) from None
        except InstallError as exc:
            if exc.code == "extensions.exists":
                raise ConflictError(exc.code, str(exc)) from None
            if exc.code == "extensions.unknown_token":
                raise NotFoundError(exc.code, "staged install", name) from None
            raise ValidationError(exc.code, str(exc)) from None
        await _manager().sync_runtime()
        return result

    # -- UI: modes + action buttons (design doc §3.5 route B) ----------------

    @router.get("/ui")
    async def ui_entries() -> dict[str, Any]:
        return {"extensions": _manager().host.ui_entries()}

    @router.post("/{name}/actions/{action_id}")
    async def run_action_route(name: str, action_id: str, body: ActionRun) -> dict[str, Any]:
        found = _manager().host.action_handler(name, action_id)
        if found is None:
            raise NotFoundError("extensions.action_not_found", "action", f"{name}/{action_id}")
        decl, handler = found
        try:
            result = await run_action(
                decl,
                handler,
                conversation_id=body.conversation_id,
                tab_id=body.tab_id,
                lang=body.lang,
                arg=body.arg,
            )
        except Exception as exc:  # noqa: BLE001 - the extension's error, shown to the user
            _LOG.warning("user_extensions.action_failed", exc_info=True)
            return {
                "ok": False,
                "message": f"{type(exc).__name__}: {exc}",
                "prompt": "",
                "open_panel": "",
            }
        return {
            "ok": result.ok,
            "message": result.message,
            "prompt": result.prompt,
            "open_panel": result.open_panel,
        }

    # -- install ------------------------------------------------------------

    @router.post("/install/upload")
    async def install_upload(file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008 - FastAPI idiom
        manager = _manager()
        data = await file.read(_MAX_UPLOAD_BYTES + 1)
        if len(data) > _MAX_UPLOAD_BYTES:
            raise ValidationError(
                "extensions.too_large", f"the archive is larger than {_MAX_UPLOAD_BYTES} bytes"
            )
        summary: dict[str, Any] = await _run("upload", manager.stage_zip, io.BytesIO(data))
        return summary

    @router.post("/install/folder-upload")
    async def install_folder_upload(request: Request) -> dict[str, Any]:
        manager = _manager()
        # Parallel lists: ``files`` (content) and ``paths`` (path inside the picked folder).
        form = await request.form(max_files=MAX_FILES + 1, max_fields=MAX_FILES + 16)
        # ``request.form()`` yields Starlette's class (FastAPI's UploadFile is a subclass of it).
        uploads = [f for f in form.getlist("files") if isinstance(f, StarletteUploadFile)]
        paths = [str(p) for p in form.getlist("paths")]
        try:
            if not uploads or len(uploads) != len(paths):
                raise ValidationError(
                    "extensions.bad_folder_upload", "the folder upload is empty or inconsistent"
                )
            entries = [(path, up.file) for path, up in zip(paths, uploads, strict=True)]
            summary: dict[str, Any] = await _run("folder", manager.stage_files, entries)
        finally:
            await form.close()
        return summary

    @router.post("/install/folder")
    async def install_folder(body: FolderInstall) -> dict[str, Any]:
        manager = _manager()
        summary: dict[str, Any] = await _run(
            "folder", manager.stage_folder, Path(body.path).expanduser()
        )
        return summary

    @router.post("/install/{token}")
    async def install_commit(token: str, body: InstallCommit) -> dict[str, Any]:
        manager = _manager()
        status = await _run(token, manager.install, token, replace=body.replace)
        return status_to_wire(status)

    @router.delete("/install/{token}", status_code=204)
    async def install_discard(token: str) -> Response:
        manager = _manager()
        if not await _run(token, manager.discard_staged, token):
            raise NotFoundError("extensions.unknown_token", "staged install", token)
        return Response(status_code=204)

    @router.get("/{name}/settings")
    async def get_settings(name: str) -> dict[str, Any]:
        manager = _manager()
        return {
            "settings": await _run(name, manager.settings, name),
            "actions": await _run(name, manager.settings_actions, name),
        }

    @router.get("/{name}/config")
    async def get_config(name: str) -> dict[str, Any]:
        manager = _manager()
        result: dict[str, Any] = await _run(name, manager.config, name)
        return result

    @router.put("/{name}/config", response_model=None)
    async def put_config(name: str, body: ConfigUpdate) -> dict[str, Any] | JSONResponse:
        manager = _manager()
        try:
            result: dict[str, Any] = await _run_raw(name, manager.put_config, name, body.values)
        except ConfigValidationError as exc:
            return JSONResponse(
                status_code=422,
                content={
                    "type": "ExtensionError",
                    "code": "extension_config_invalid",
                    "message": str(exc),
                    "details": {"field_errors": {k: [v] for k, v in exc.errors.items()}},
                },
            )
        await manager.sync_runtime()
        return result

    async def _run_raw(name: str, fn: Any, *args: Any) -> Any:
        """Like ``_run`` but lets :class:`ConfigValidationError` through (MB's 422)."""
        try:
            return await run_in_threadpool(fn, *args)
        except UnknownExtensionError:
            raise NotFoundError("extensions.not_found", "extension", name) from None
        except ManifestError as exc:
            raise ValidationError("extensions.invalid_manifest", str(exc)) from None

    @router.put("/{name}/settings")
    async def put_settings(name: str, body: SettingsUpdate) -> dict[str, Any]:
        manager = _manager()
        return {"settings": await _run(name, manager.update_settings, name, body.values)}

    @router.post("/{name}/reload")
    async def reload_one(name: str) -> dict[str, Any]:
        manager = _manager()
        return status_to_wire(await _run(name, manager.reload, name))

    @router.post("/{name}/install-deps")
    async def install_deps(name: str) -> dict[str, Any]:
        """Install what the manifest's ``requires.python`` lacks, then reload."""
        manager = _manager()
        status = next((s for s in manager.statuses if s.name == name), None)
        if status is None:
            raise NotFoundError("extensions.not_found", "extension", name)
        try:
            await asyncio.to_thread(install_requirements, status.missing_python)
        except DependencyError as exc:
            raise ValidationError("extensions.dependency_install_failed", str(exc)) from None
        return status_to_wire(await _run(name, manager.reload, name))

    @router.post("/{name}/enable")
    async def enable(name: str) -> dict[str, Any]:
        manager = _manager()
        return status_to_wire(await _run(name, manager.set_enabled, name, True))

    @router.post("/{name}/disable")
    async def disable(name: str) -> dict[str, Any]:
        manager = _manager()
        return status_to_wire(await _run(name, manager.set_enabled, name, False))

    @router.put("/{name}/sandbox")
    async def set_sandbox(name: str, body: SandboxUpdate) -> dict[str, Any]:
        manager = _manager()
        return status_to_wire(await _run(name, manager.set_sandbox, name, body.enabled))

    @router.delete("/{name}", status_code=204)
    async def remove(name: str, purge_data: bool = False) -> Response:
        manager = _manager()
        if manager.host.is_builtin(name):  # refuse before stopping anything
            raise ConflictError(
                "extensions.builtin",
                f"{name} ships with the app: it can be disabled, not uninstalled",
            )
        # Stop its MCP server processes BEFORE the directory is deleted (a
        # running process can keep Windows from deleting files it uses).
        await _run(name, manager.unload, name)
        await _run(name, manager.remove, name, purge_data=purge_data)
        return Response(status_code=204)

    return router
