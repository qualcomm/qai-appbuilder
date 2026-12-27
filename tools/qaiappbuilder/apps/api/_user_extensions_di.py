# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Composition-root wiring for user extensions (MB-compatible host).

Extensions are a side channel: they contribute tools to the SAME chat tool
registry every built-in tool lives in, skills to the SAME skill scan, routers
to the SAME FastAPI app and MCP servers to the SAME MCP registry. Nothing in
``qai.chat`` knows extensions exist.

Layout: code in ``<data>/extensions/<name>/`` (and built-in
``<repo>/factory/extensions/<name>/``); ``settings_schema`` values in
``<data>/config/extensions/<name>.json`` + secrets ``ext.<name>`` (MB's
storage); the on/off switch in ``<data>/config/extensions.json``; extension
data in ``ctx.data_dir`` (``<data>/extension/data/<name>/``).

Lifecycle (design doc §4.1): ``wire_user_extensions_into_chat`` (end of
``Container.build`` phase 2, after every built-in tool) imports each extension
and runs BUILD + WIRE; ``bind_user_extension_routes`` (``create_app``) mounts
their routers; ``start_user_extensions`` (lifespan) runs ``on_startup``.

Tools -- ``contributes.tools[].group`` makes the tool join that persona
permission group. MCP tools always contain ``__``, which an extension tool
name cannot, so the two never collide.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

from qai.chat.adapters import RegistryBackedToolInvocation
from qai.chat.application.ports import PromptAddenda
from qai.chat.application.use_cases.tool_advertise import TOOL_ORDER
from qai.chat.domain.mcp_server import McpServerConfig, McpTransport
from qai.chat.domain.tool_groups import add_group_members, remove_group_members
from qai.platform.logging import get_logger
from qai.platform.skills import (
    ContributedSkillRoot,
    SkillDiscovery,
    set_contributed_default_modes,
)
from qai.platform.user_extensions import (
    INSTALLED_DIRNAME,
    STATE_PATH,
    BuiltinExtensionError,
    ExtensionInstaller,
    ExtensionStateStore,
    ExtensionStatus,
    UnknownExtensionError,
    UserExtensionHost,
    config_get,
    config_put,
    discover_extension_dirs,
    settings_view,
    update_settings,
)

from ._global_proxy import build_global_proxy_provider, build_ssl_verify_provider
from ._workspace_resolver import resolve_workspace_root

__all__ = [
    "BUILTIN_EXTENSIONS_DIR",
    "RESERVED_TOOL_NAMES",
    "RegistryToolSink",
    "UserExtensionManager",
    "bind_user_extension_routes",
    "build_user_extension_host",
    "builtin_extensions_root",
    "extension_skill_roots",
    "prompt_addenda_for",
    "start_user_extensions",
    "sync_extension_mcp",
    "wire_user_extensions_into_chat",
]

_LOG = get_logger("apps.api.user_extensions")
_T = TypeVar("_T")

BUILTIN_EXTENSIONS_DIR = Path("factory") / "extensions"
SKILL_SOURCE_PREFIX = "extension:"
MCP_SOURCE_PREFIX = "extension:"
#: Built-in tool names an extension may never take, even when not registered now.
RESERVED_TOOL_NAMES: frozenset[str] = frozenset(TOOL_ORDER)


class RegistryToolSink:
    """Adapts ``RegistryBackedToolInvocation`` to the host's ``ToolSink``.

    The registry calls ``await handler(request)`` with its ``ToolInvocationRequest``
    (``arguments`` / ``conversation_id`` / ``tab_id`` / ``tool_name``) -- exactly
    MB's handler contract -- so the extension's handler is wrapped only to turn
    MB's ``{"ok": False, ...}`` failure envelope into a failed result.
    """

    def __init__(self, tools: Any) -> None:
        self._tools = tools

    def tool_names(self) -> frozenset[str]:
        return frozenset(self._tools.registered_tools)

    def register(
        self,
        name: str,
        handler: Callable[[Any], Awaitable[Any]],
        *,
        schema: Mapping[str, Any] | None,
    ) -> Any:
        wrapped = _mb_result_adapter(name, handler)
        self._tools.register(name, wrapped, schema=schema)
        return wrapped

    def unregister(self, name: str) -> None:
        self._tools.unregister(name)

    def handler_for(self, name: str) -> Any:
        return self._tools.handler_for(name)


def _mb_result_adapter(
    name: str, handler: Callable[[Any], Awaitable[Any]]
) -> Callable[[Any], Awaitable[Any]]:
    from qai.chat.application.ports import ToolInvocationResult  # noqa: PLC0415

    async def call(request: Any) -> Any:
        result = await handler(request)
        if isinstance(result, dict) and result.get("ok") is False:
            code = result.get("error_code")
            message = result.get("error_message") or result.get("message")
            return ToolInvocationResult(
                tool_name=name,
                ok=False,
                result=result.get("result"),
                error_code=str(code) if code is not None else None,
                error_message=str(message) if message is not None else None,
            )
        return result

    return call


def build_user_extension_host(
    *,
    tools: Any,
    data_root: Path,
    builtin_root: Path | None = None,
    app_skill_dirs: list[Path] | None = None,
    state: ExtensionStateStore | None = None,
    secret_store: Any = None,
    proxy_url: Callable[[], str | None] | None = None,
    ssl_verify: Callable[[], bool] | None = None,
    edition: str = "internal",
    model_workspace: Callable[[], str] | None = None,
) -> UserExtensionHost:
    """``app_skill_dirs``: the app's own skill roots; their ids are taken."""
    dirs = list(app_skill_dirs or [])

    def _taken_skill_ids() -> frozenset[str]:
        if not dirs:
            return frozenset()
        return frozenset(s.skill_id for s in SkillDiscovery(dirs).scan())

    return UserExtensionHost(
        data_root.joinpath(*INSTALLED_DIRNAME),
        RegistryToolSink(tools),
        data_root=data_root,
        builtin_root=builtin_root,
        taken_skill_ids=_taken_skill_ids,
        reserved_tool_names=RESERVED_TOOL_NAMES,
        on_tool_added=_join_group,
        on_tool_removed=_leave_groups,
        is_disabled=state.is_disabled if state is not None else None,
        sandbox_choice=state.sandbox if state is not None else None,
        secret_store=secret_store,
        proxy_url=proxy_url,
        ssl_verify=ssl_verify,
        edition=edition,
        model_workspace=model_workspace,
    )


def _join_group(name: str, group: str | None) -> None:
    if group is not None:
        add_group_members(group, frozenset({name}))


def _leave_groups(name: str) -> None:
    remove_group_members(frozenset({name}))


class UserExtensionManager:
    """Runtime management of the loaded extensions (list / reload / install / settings).

    Owns the one lock that serialises every host mutation. Operations are
    synchronous (extension hooks are plain Python); HTTP handlers and shutdown
    run them in a worker thread, then await :meth:`sync_runtime` on the loop.
    """

    def __init__(self, host: UserExtensionHost, state: ExtensionStateStore | None = None) -> None:
        self._host = host
        self._state = state
        self._lock = threading.RLock()
        #: Async follow-up after a change (MCP servers live on the event loop).
        self.on_runtime_sync: Callable[[], Awaitable[None]] | None = None
        self._sync_lock: asyncio.Lock | None = None

    async def sync_runtime(self) -> None:
        """Apply the current extension state to the async subsystems (MCP). Never raises."""
        if self.on_runtime_sync is None:
            return
        if self._sync_lock is None:
            self._sync_lock = asyncio.Lock()
        try:
            async with self._sync_lock:
                await self.on_runtime_sync()
        except Exception:  # noqa: BLE001 - never fail the management call
            _LOG.warning("user_extensions.runtime_sync_failed", exc_info=True)

    @property
    def host(self) -> UserExtensionHost:
        return self._host

    @property
    def state(self) -> ExtensionStateStore | None:
        return self._state

    @property
    def statuses(self) -> tuple[ExtensionStatus, ...]:
        return self._host.statuses

    def load_all(self) -> tuple[ExtensionStatus, ...]:
        return self._change(self._host.load_all)

    def reload_all(self) -> tuple[ExtensionStatus, ...]:
        return self._change(self._host.reload_all)

    def reload(self, name: str) -> ExtensionStatus:
        return self._change(lambda: self._host.reload(name))

    def bind_routes(self, router_host: Any) -> None:
        self._change(lambda: self._host.bind_router_host(router_host))

    def start(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._change(lambda: self._host.start(loop))

    def set_enabled(self, name: str, enabled: bool) -> ExtensionStatus:
        def op() -> ExtensionStatus:
            self._host.reload(name)  # validates the name before anything is written
            self._require_state().set_disabled(name, not enabled)
            return self._host.reload(name)

        return self._change(op)

    def set_sandbox(self, name: str, enabled: bool) -> ExtensionStatus:
        with self._lock:
            self._host.refresh_sandbox(name)  # validates the name before anything is written
            self._require_state().set_sandbox(name, enabled)
            return self._host.refresh_sandbox(name)

    # -- install ----------------------------------------------------------------

    @property
    def installer(self) -> ExtensionInstaller:
        return ExtensionInstaller(self._host.scan_root)

    def stage_zip(self, archive: Any) -> dict[str, Any]:
        return self.installer.stage_zip(archive).summary()

    def stage_files(self, entries: Any) -> dict[str, Any]:
        return self.installer.stage_files(entries).summary()

    def stage_folder(self, folder: Path) -> dict[str, Any]:
        return self.installer.stage_folder(folder).summary()

    def discard_staged(self, token: str) -> bool:
        return self.installer.discard(token)

    def install(self, token: str, *, replace: bool = False) -> ExtensionStatus:
        """Move a staged extension into place and load it; an update keeps data,
        secrets, settings and the on/off switch."""

        def op() -> ExtensionStatus:
            installer = self.installer
            name = installer.staged(token).manifest.name
            if self._host.is_builtin(name):
                raise BuiltinExtensionError(name)
            if replace:
                self._host.unload(name)
            installer.commit(token, replace=replace)
            return self._host.reload(name)

        return self._change(op)

    def unload(self, name: str) -> None:
        def op() -> None:
            if not self._host.unload(name) and name not in {
                p.name for p in discover_extension_dirs(self._host.scan_root)
            }:
                raise UnknownExtensionError(name)

        self._change(op)

    def remove(self, name: str, *, purge_data: bool = False) -> None:
        def op() -> None:
            self._host.remove(name, purge_data=purge_data)
            if purge_data and self._state is not None:
                self._state.forget(name)

        self._change(op)

    # -- settings_schema values ---------------------------------------------------

    def config(self, name: str) -> dict[str, Any]:
        """MB ``GET /api/extensions/{name}/config``: ``{"values", "secrets_set"}``."""
        manifest = self._host.manifest(name)
        return config_get(manifest, self._host.config_values, self._host.secrets_of(name))

    def put_config(self, name: str, values: Mapping[str, Any]) -> dict[str, Any]:
        """MB ``PUT .../config``; MCP configs embedding settings are re-resolved."""
        with self._lock:
            manifest = self._host.manifest(name)
            out = config_put(
                manifest, self._host.config_values, self._host.secrets_of(name), values
            )
            self._host.refresh_mcp(name)
            return out

    def settings(self, name: str) -> list[dict[str, Any]]:
        """appbuilder's settings form: declared fields with values (works when disabled)."""
        manifest = self._host.manifest(name)
        return settings_view(manifest, self._host.config_values, self._host.secrets_of(name))

    def settings_actions(self, name: str) -> list[dict[str, Any]]:
        return self._host.settings_actions(name)

    def update_settings(self, name: str, values: Mapping[str, Any]) -> list[dict[str, Any]]:
        with self._lock:
            manifest = self._host.manifest(name)
            store, secrets = self._host.config_values, self._host.secrets_of(name)
            update_settings(manifest, store, secrets, values)
            self._host.refresh_mcp(name)
            return settings_view(manifest, store, secrets)

    def _require_state(self) -> ExtensionStateStore:
        if self._state is None:
            raise RuntimeError("extension switches are not persisted in this host")
        return self._state

    def unload_all(self, *, timeout: float | None = None) -> bool:
        """Unload everything. With ``timeout``, give up waiting for a running
        operation after that many seconds and return ``False`` (shutdown)."""
        if not self._lock.acquire(timeout=-1 if timeout is None else timeout):
            return False
        try:
            self._host.unload_all()
        finally:
            self._after_change()
            self._lock.release()
        return True

    def _change(self, op: Callable[[], _T]) -> _T:
        with self._lock:
            try:
                return op()
            finally:
                self._after_change()

    def _after_change(self) -> None:
        set_contributed_default_modes(self._host.skill_default_modes)


def wire_user_extensions_into_chat(*, chat: Any, container: Any) -> UserExtensionManager | None:
    """Load the extensions (BUILD + WIRE) into the chat tool registry + skill scan.

    Best-effort: never raises. Returns the manager (also ``container.user_extensions``)
    or ``None`` when the chat registry is not the registry-backed adapter.
    """
    tools = getattr(chat, "tools", None)
    if not isinstance(tools, RegistryBackedToolInvocation):
        return None
    try:
        data_root = container.data_paths.root
        state = ExtensionStateStore(data_root.joinpath(*STATE_PATH))
        host = build_user_extension_host(
            tools=tools,
            data_root=data_root,
            builtin_root=builtin_extensions_root(container),
            app_skill_dirs=_app_skill_dirs(container),
            state=state,
            secret_store=getattr(container, "secret_store", None),
            proxy_url=_live_provider(container, build_global_proxy_provider),
            ssl_verify=_live_provider(container, build_ssl_verify_provider),
            model_workspace=_live_provider(container, _model_workspace_provider),
            edition=str(
                getattr(getattr(container, "settings", None), "edition", "internal") or "internal"
            ),
        )
        manager = UserExtensionManager(host, state)
    except Exception:  # noqa: BLE001 - extensions must never break startup
        _LOG.warning("user_extensions.wire_failed", exc_info=True)
        return None
    try:
        manager.load_all()
    except Exception:  # noqa: BLE001 - extensions must never break startup
        _LOG.warning("user_extensions.wire_failed", exc_info=True)
        with contextlib.suppress(Exception):
            manager.unload_all()
        return None
    manager.on_runtime_sync = lambda: sync_extension_mcp(container)
    host.mcp_apply = manager.sync_runtime
    with contextlib.suppress(Exception):
        container.user_extensions = manager
    return manager


def bind_user_extension_routes(app: Any, container: Any) -> None:
    """``create_app``: mount the routers the loaded extensions registered. Never raises."""
    manager = getattr(container, "user_extensions", None)
    if manager is None:
        return
    from ._user_extensions_http import AppRouterHost  # noqa: PLC0415 - FastAPI only here

    try:
        manager.bind_routes(AppRouterHost(app, is_available=manager.host.is_available))
    except Exception:  # noqa: BLE001 - extensions must never break startup
        _LOG.warning("user_extensions.bind_routes_failed", exc_info=True)


async def start_user_extensions(container: Any) -> None:
    """Lifespan: run every loaded extension's ``on_startup`` (worker thread). Never raises."""
    manager = getattr(container, "user_extensions", None)
    if manager is None:
        return
    try:
        await asyncio.to_thread(manager.start, asyncio.get_running_loop())
    except Exception:  # noqa: BLE001 - extensions must never break startup
        _LOG.warning("user_extensions.start_failed", exc_info=True)


def builtin_extensions_root(container: Any) -> Path | None:
    repo_root = getattr(container, "repo_root", None)
    if repo_root is None:
        return None
    return Path(repo_root) / BUILTIN_EXTENSIONS_DIR


async def sync_extension_mcp(container: Any) -> None:
    """Make the MCP registry's contributed servers match the loaded extensions.

    Desired-state: unchanged servers keep their session; removed / changed ones
    are disconnected (their processes end) before this returns. A config the
    registry refuses becomes a warning on its extension. Never raises.
    """
    manager = getattr(container, "user_extensions", None)
    host = getattr(manager, "host", None)
    registry = getattr(getattr(container, "chat", None), "mcp_server_registry", None)
    sync = getattr(registry, "set_contributed_servers", None)
    if host is None or sync is None:
        return
    by_source: dict[str, list[McpServerConfig]] = {}
    invalid: dict[str, str] = {}
    for server in host.mcp_servers():
        try:
            cfg = McpServerConfig(
                name=server.name,
                transport=McpTransport(server.transport),
                command=server.command,
                args=server.args,
                env=dict(server.env),
                cwd=server.cwd,
                url=server.url,
                headers=dict(server.headers),
                timeout_s=server.timeout_s,
                secret_env_keys=server.secret_env_keys,
            )
        except ValueError as exc:
            invalid[server.name] = str(exc)
            continue
        by_source.setdefault(MCP_SOURCE_PREFIX + server.extension, []).append(cfg)
    try:
        refused = await sync(by_source)
    except Exception:  # noqa: BLE001 - MCP must never break extension management
        _LOG.warning("user_extensions.mcp_sync_failed", exc_info=True)
        return
    for name, reason in {**invalid, **refused}.items():
        for status in host.statuses:
            if name in status.mcp_servers:
                note = f"mcp server {name!r} not started: {reason}"
                if note not in status.warnings:
                    status.warnings.append(note)


def prompt_addenda_for(container: Any, selected: frozenset[str]) -> PromptAddenda:
    """The loaded extensions' ``x_appbuilder.prompts`` for one turn."""
    manager = getattr(container, "user_extensions", None)
    host = getattr(manager, "host", None)
    if host is None:
        return PromptAddenda()
    sandboxed = host.sandboxed_names()
    always = host.prompt_fragments("always")
    # A sandboxed extension's fixed text depends on the selection, so it goes with the
    # per-turn context and the system prompt stays byte-stable.
    context = [f for f in always if f.extension in sandboxed and f.extension in selected]
    if selected:
        context += host.prompt_fragments("active", extensions=selected)
    return PromptAddenda(
        system_suffix=_render_fragments([f for f in always if f.extension not in sandboxed]),
        context=_render_fragments(context),
    )


def sandbox_blocked_for(container: Any, tools: Any, selected: frozenset[str]) -> frozenset[str]:
    """Names a turn must not use: tool names (MCP ones included) and ``skill:<id>``."""
    manager = getattr(container, "user_extensions", None)
    host = getattr(manager, "host", None)
    if host is None:
        return frozenset()
    names, skills, servers = host.sandbox_hidden(selected)
    blocked = set(names) | {f"skill:{s}" for s in skills}
    prefixes = tuple(p for s in servers for p in (f"{s}__", f"mcp__{s}__"))
    schemas = getattr(tools, "schemas", None)
    if prefixes and callable(schemas):
        for schema in schemas():
            name = (schema.get("function") or schema).get("name")
            if isinstance(name, str) and name.startswith(prefixes):
                blocked.add(name)
    return frozenset(blocked)


def _render_fragments(fragments: Any) -> str:
    by_ext: dict[str, list[str]] = {}
    for f in fragments:
        by_ext.setdefault(f.extension, []).append(f.text)
    return "\n\n".join(
        f'<extension_instructions extension="{name}">\n'
        + "\n\n".join(texts)
        + "\n</extension_instructions>"
        for name, texts in by_ext.items()
    )


def extension_skill_roots(container: Any) -> list[ContributedSkillRoot]:
    manager = getattr(container, "user_extensions", None)
    host = getattr(manager, "host", None)
    if host is None:
        return []
    return [
        ContributedSkillRoot(
            path=root.path,
            source=SKILL_SOURCE_PREFIX + root.extension,
            excluded=root.excluded,
            only=frozenset(root.skill_ids),
        )
        for root in host.skill_roots()
    ]


def _live_provider(
    container: Any, factory: Callable[[Any], Callable[[], Any]]
) -> Callable[[], Any] | None:
    if getattr(container, "settings", None) is None:
        return None
    return factory(container)


def _model_workspace_provider(container: Any) -> Callable[[], str]:
    return lambda: resolve_workspace_root(container)


def _app_skill_dirs(container: Any) -> list[Path]:
    user_prefs = getattr(container, "user_prefs", None)
    discovery = getattr(user_prefs, "skill_discovery", None)
    dirs = getattr(discovery, "skills_dirs", None)
    return list(dirs) if isinstance(dirs, list) else []
