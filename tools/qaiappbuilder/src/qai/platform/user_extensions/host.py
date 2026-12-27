# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Discover, import and run user extensions with MB's backend contract.

appbuilder implements a SUBSET of ModelBuilder's (MB) extension backend
(see ``docs/extensions/extension-api-reference.md``),
with MB's phase rules, so an extension that loads here does not fail on MB for
a phase / contract reason.

Lifecycle, per extension directory:

1. :func:`~.manifest.load_manifest` + :func:`~.package_check.check_package`;
2. ``<ext>/python`` goes on ``sys.path`` and ``python_package`` is imported;
3. BUILD: ``services = build_services(ctx)`` (synchronous);
4. WIRE: ``wire_into_chat(ctx, services)`` (synchronous) -- the only phase
   ``ctx.register_chat_tool`` is allowed in;
5. tools / actions / skills / prompts / MCP servers are committed; routers
   recorded by ``ctx.register_router`` are mounted (``factory(services, ctx)``)
   once the app is bound (:meth:`UserExtensionHost.bind_router_host`);
6. STARTUP: ``on_startup(ctx, is_primary=True)`` once the host is started
   (:meth:`UserExtensionHost.start`, from the API lifespan); then RUNTIME.

Unload (reload / disable / uninstall / shutdown): routers are drained and
removed, tools unregistered, ``on_shutdown(ctx)`` runs (if STARTUP ran), then
the modules and the ``sys.path`` entry are dropped. A failure anywhere rolls
everything back and is reported in the extension's status; it never raises.

Stdlib only; knows nothing about FastAPI or the chat context. The composition
root adapts the chat tool registry (:class:`ToolSink`) and the app's router
table (:class:`RouterHost`).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import enum
import functools
import importlib
import importlib.abc
import importlib.machinery
import inspect
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import tomllib
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, Final, Literal, Protocol, TypeVar

from .config_values import ConfigValuesLike, JsonConfigValues, resolved_values
from .layout import CONFIG_DIRNAME, DATA_DIRNAME
from .manifest import (
    MCP_TRANSPORTS,
    PROMPT_MAX_CHARS,
    ExtensionManifest,
    ManifestError,
    ToolDeclaration,
    load_manifest,
)
from .package_check import PYTHON_DIRNAME, PackageError, check_package

__all__ = [
    "CONFIG_FILENAME",
    "HOST_NAME",
    "ActionCall",
    "ActionResult",
    "BuiltinExtensionError",
    "ExtensionContext",
    "ExtensionError",
    "ExtensionPhase",
    "ExtensionPhaseError",
    "ExtensionSkillRoot",
    "ExtensionStatus",
    "PromptFragment",
    "RegisteredTool",
    "ResolvedMcpServer",
    "RouterHost",
    "ScopedSecrets",
    "SecretStoreLike",
    "ToolSink",
    "UnknownExtensionError",
    "UnsupportedMemberError",
    "UserExtensionHost",
    "call_handler",
    "discover_extension_dirs",
    "run_action",
]

logger = logging.getLogger("qai.platform.user_extensions")

#: ``ctx.host_name`` / front-end ``api.host_name`` on appbuilder (absent on MB).
HOST_NAME: Final[str] = "x_appbuilder"
#: ``<ext>/config.toml``: the extension's own read-only defaults (MB ``ctx.config``).
CONFIG_FILENAME: Final[str] = "config.toml"
_MCP_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
_MCP_NAME_MAX: Final[int] = 64
_MCP_TIMEOUT_MAX: Final[float] = 600.0
_LOST_COMMAND: Final[str] = "slash command "
#: Max seconds an unload waits for in-flight requests of the extension's routes (MB: 5).
ROUTE_DRAIN_TIMEOUT_S: Final[float] = 5.0
_STARTUP_TIMEOUT_S: Final[float] = 30.0
_ROUTER_PREFIX: Final[str] = "/api/ext/"

#: ``disabled``: the user switched the extension off; nothing of it is loaded.
State = Literal["loaded", "failed", "disabled"]
_T = TypeVar("_T")


# -- errors ----------------------------------------------------------------------


class ExtensionError(RuntimeError):
    """Raised by the extension API when it is misused or cannot do what was asked."""


class ExtensionPhaseError(ExtensionError):
    """A ``ctx`` method was called in a phase where it is not allowed (MB wording)."""

    def __init__(
        self, method: str, phase: ExtensionPhase, allowed: frozenset[ExtensionPhase]
    ) -> None:
        self.method = method
        self.phase = phase
        self.allowed = frozenset(allowed)
        names = ", ".join(p.value for p in ExtensionPhase if p in self.allowed)
        super().__init__(
            f"ctx.{method}() is not callable in phase {phase.value!r} (allowed: {names or 'none'})"
        )


class UnsupportedMemberError(ExtensionError, AttributeError):
    """An MB ``ctx`` member appbuilder does not implement.

    Also an :class:`AttributeError`, so ``getattr(ctx, "database", None)`` is
    ``None`` (feature detection) while a direct access explains itself.
    """

    def __init__(self, member: str) -> None:
        super().__init__(
            f"appbuilder 不支持 ctx.{member} (appbuilder does not support ctx.{member})"
        )


class UnknownExtensionError(LookupError):
    """No extension directory (and no loaded extension) has this name."""


class BuiltinExtensionError(PermissionError):
    """The extension ships with the app: it can be disabled, not uninstalled or replaced."""


class ExtensionPhase(enum.Enum):
    """MB ``qai.platform.extensions.sdk.ExtensionPhase`` (same values)."""

    BUILD = "build"
    WIRE = "wire"
    STARTUP = "startup"
    RUNTIME = "runtime"
    SHUTDOWN = "shutdown"


_ANY_PHASE: Final[frozenset[ExtensionPhase]] = frozenset(ExtensionPhase)


def _phases(*allowed: ExtensionPhase) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Gate an :class:`ExtensionContext` method to ``allowed`` phases (checked first)."""
    allowed_set = frozenset(allowed)

    def decorate(fn: Callable[..., _T]) -> Callable[..., _T]:
        @functools.wraps(fn)
        def wrapper(self: ExtensionContext, *args: Any, **kwargs: Any) -> _T:
            if self._phase not in allowed_set:
                raise ExtensionPhaseError(fn.__name__, self._phase, allowed_set)
            return fn(self, *args, **kwargs)

        return wrapper

    return decorate


# -- ports -------------------------------------------------------------------------


class ToolSink(Protocol):
    """What the host needs from the chat tool registry."""

    def tool_names(self) -> frozenset[str]: ...

    def register(
        self,
        name: str,
        handler: Callable[[Any], Awaitable[Any]],
        *,
        schema: Mapping[str, Any] | None,
    ) -> Any:
        """Register; returns the object now held by the registry (for ``handler_for``)."""
        ...

    def unregister(self, name: str) -> None: ...

    def handler_for(self, name: str) -> Any: ...


class RouterHost(Protocol):
    """What the host needs from the web app to serve ``ctx.register_router`` routers."""

    def mount(self, extension: str, routers: Sequence[tuple[Any, str]]) -> None:
        """Mount ``(router, prefix)`` pairs of ``extension`` (all or nothing)."""
        ...

    def unmount(self, extension: str, *, drain_timeout: float) -> None:
        """Refuse new requests (503), wait up to ``drain_timeout`` for running ones, remove."""
        ...


class SecretStoreLike(Protocol):
    """The subset of ``qai.platform.persistence.secrets.SecretStore`` used here."""

    def get(self, service: str, key: str) -> str: ...
    def set(self, service: str, key: str, value: str) -> None: ...
    def delete(self, service: str, key: str) -> None: ...
    def list_keys(self, service: str) -> list[str]: ...
    def exists(self, service: str, key: str) -> bool: ...


# -- value types ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionCall:
    """What an ``x_appbuilder.ui.actions`` handler receives (appbuilder only).

    ``lang``: the UI language for a message the handler writes itself. ``arg``:
    for a slash command, the text after the command name (empty for a button).
    """

    action_id: str
    conversation_id: str
    tab_id: str
    lang: str = ""
    arg: str = ""


@dataclass(frozen=True, slots=True)
class ActionResult:
    """What an action handler may return (or a plain ``str`` = message).

    ``prompt``: sent as the user's next chat message. ``open_panel``: id of one
    of the extension's front-end panels to open. ``ok=False`` shows ``message``
    as an error.
    """

    message: str = ""
    prompt: str = ""
    ok: bool = True
    open_panel: str = ""


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    name: str
    extension: str
    declaration: ToolDeclaration
    #: What the sink holds: unregistering checks it is still ours.
    handler: Any = None


@dataclass(frozen=True, slots=True)
class ExtensionSkillRoot:
    """One loaded extension's skills directory, as the skill scanner needs it."""

    extension: str
    path: Path
    excluded: tuple[Path, ...]
    skill_ids: tuple[str, ...]
    default_modes: Mapping[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class ExtensionStatus:
    """Operator-facing outcome of loading one extension directory."""

    name: str
    root: Path
    state: State
    version: str = ""
    error: str = ""
    tools: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    warnings: list[str] = field(default_factory=list)
    prompts: dict[str, int] = field(default_factory=dict)
    mcp_servers: tuple[str, ...] = ()
    builtin: bool = False
    #: ``ctx.report_availability``: ``False`` -> its routes answer 503.
    available: bool = True
    unavailable_detail: str = ""
    #: Route prefixes currently mounted.
    routes: tuple[str, ...] = ()
    #: ``requires.python`` entries that are not installed (the load then fails).
    missing_python: tuple[str, ...] = ()
    #: Usable only in turns where the user selected this extension.
    sandbox: bool = False


@dataclass(frozen=True, slots=True)
class ResolvedMcpServer:
    """A loaded extension's MCP server (``name`` = ``<extension>-<server>``)."""

    name: str
    extension: str
    transport: str
    command: str | None
    args: tuple[str, ...]
    env: Mapping[str, str]
    cwd: str | None
    url: str | None
    headers: Mapping[str, str]
    timeout_s: float
    secret_env_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PromptFragment:
    extension: str
    when: str
    text: str


@dataclass(frozen=True, slots=True)
class _PendingTool:
    name: str
    handler: Callable[[Any], Awaitable[Any]]
    schema: Mapping[str, Any] | None
    declaration: ToolDeclaration


# -- secrets -----------------------------------------------------------------------


class ScopedSecrets:
    """``ctx.secret_store()``: the extension's ``ext.<name>`` secret space (MB ``ScopedSecrets``).

    ``get`` raises the store's not-found error for a missing key (as on MB): call
    ``exists`` first. Keys must be non-empty, without ``/``, ``\\`` or ``..``.
    """

    def __init__(self, store: SecretStoreLike | None, extension: str) -> None:
        self._store = store
        self._service = f"ext.{extension}"

    def _require(self, key: str | None = None) -> SecretStoreLike:
        if self._store is None:
            raise ExtensionError("no secret store is available in this host")
        if key is not None and (
            not isinstance(key, str) or not key or any(c in key for c in "/\\\x00") or ".." in key
        ):
            raise ExtensionError(f"secret key {key!r} is not allowed (no '/', '\\', '..')")
        return self._store

    def get(self, key: str) -> str:
        return self._require(key).get(self._service, key)

    def set(self, key: str, value: str) -> None:
        if not isinstance(value, str):
            raise ExtensionError("secret values must be strings")
        self._require(key).set(self._service, key, value)

    def delete(self, key: str) -> None:
        store = self._require(key)
        if store.exists(self._service, key):
            store.delete(self._service, key)

    def list_keys(self) -> list[str]:
        return sorted(self._require().list_keys(self._service))

    def exists(self, key: str) -> bool:
        return self._require(key).exists(self._service, key)


# -- the context ---------------------------------------------------------------------

#: MB ``ctx`` members appbuilder deliberately does not implement.
_UNSUPPORTED_MEMBERS: Final[frozenset[str]] = frozenset(
    {
        "data_paths",
        "edition",
        "ids",
        "clock",
        "register_search_provider",
        "register_search_tool",
        "register_curated_mcp_entry",
        "register_mcp_registry_source",
        "register_skill_market_source",
        "register_login_claims",
        "register_query_mapper",
        "register_query_transport",
        "register_workspace_provider",
        "register_cli_result_renderer",
        "register_cli_retired_config_key",
        "register_mode",
        "register_prompt_fragment",
        "on_rollback",
        "static_dir",
        "provide_service",
        "get_service",
        "is_extension_available",
        "usage",
        "events",
        "auth",
        "startup_complete",
        "wait_for_startup",
        "task_registry",
        "spawn_background",
        "settings",
        "forge_prefs",
        "http_client_verify",
        "conversation_meta",
        "install_root",
        "models_root",
        "qairt_env_file",
        "package_mutation_lock",
        "progress_broadcaster",
        "file_guard",
        "protected_paths",
        "database",
        "process_runner",
        "background_process",
        "edition_config",
        "subprocess_env",
        "trace_skipped",
        "workspace_root",
        "qairt_switch_in_progress",
        "qairt_env",
        "provide_chat_port",
        "register_qairt_participant",
        "register_read_only_root",
        "register_cli_command",
        "image_upload_store",
        "document_upload_store",
        "user_confirmation",
    }
)


class ExtensionContext:
    """The ``ctx`` passed to the extension's hooks: a subset of MB's ``ExtensionContext``.

    MB members: ``name``, ``extension_root``, ``data_root``, ``logger``,
    ``config``, ``load_config()``, ``secret_store()``, ``proxy_url()``,
    ``ssl_verify``, ``register_chat_tool()`` (WIRE), ``register_router()``
    (BUILD / WIRE), ``report_availability()`` (WIRE / STARTUP).

    appbuilder-only (check ``getattr(ctx, "host_name", None) == "x_appbuilder"``):
    ``host_name``, ``host_settings()``, ``register_action()`` (WIRE),
    ``set_mcp_servers()``, ``apply_mcp()``.

    Any other MB member raises :class:`UnsupportedMemberError`.
    """

    def __init__(
        self,
        manifest: ExtensionManifest,
        *,
        data_root: Path,
        secret_store: SecretStoreLike | None = None,
        proxy_url: Callable[[], str | None] | None = None,
        ssl_verify: Callable[[], bool] | None = None,
        config_values: ConfigValuesLike | None = None,
        mcp_apply: Callable[[], Awaitable[None]] | None = None,
        on_mcp_changed: Callable[[str], None] | None = None,
        on_availability: Callable[[str, bool, str], None] | None = None,
        model_workspace: Callable[[], str] | None = None,
    ) -> None:
        self._manifest = manifest
        self._model_workspace = model_workspace
        self._data_root = data_root
        self._secret_store = secret_store
        self._proxy_url = proxy_url or (lambda: None)
        self._ssl_verify = ssl_verify or (lambda: True)
        self._config_values = config_values or JsonConfigValues(data_root.joinpath(*CONFIG_DIRNAME))
        self._mcp_apply = mcp_apply
        self._on_mcp_changed = on_mcp_changed or (lambda _n: None)
        self._on_availability = on_availability or (lambda _n, _a, _d: None)
        self._phase = ExtensionPhase.BUILD
        self._pending: dict[str, _PendingTool] = {}
        self._actions: dict[str, Callable[[ActionCall], Any]] = {}
        self._routers: list[tuple[Callable[[Any, Any], Any], str]] = []
        self._dynamic_mcp: dict[str, ResolvedMcpServer] = {}
        self._config: Mapping[str, Any] | None = None
        self._warnings: list[str] = []
        self.logger = logging.getLogger(f"qai.ext.{manifest.name}")
        self._log_filter = _attach_prefix_filter(self.logger, manifest.name)

    def __getattr__(self, name: str) -> Any:
        # Only reached for attributes not defined on the class.
        if name in _UNSUPPORTED_MEMBERS:
            raise UnsupportedMemberError(name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    # -- read-only attributes (any phase) ---------------------------------------

    @property
    def name(self) -> str:
        return self._manifest.name

    @property
    def extension_root(self) -> Path:
        """The extension's own directory (treat as read-only)."""
        return self._manifest.root

    @property
    def data_root(self) -> Path:
        """The application's ``data/`` root (NOT per extension); keep files in ``data_dir``."""
        return self._data_root

    @property
    def data_dir(self) -> Path:
        """This extension's own data directory (create it yourself). appbuilder only: code
        shared with MB uses ``getattr(ctx, "data_dir", None) or
        ctx.data_root / "ext_data" / ctx.name``."""
        return self._data_root.joinpath(*DATA_DIRNAME, self.name)

    @property
    def host_name(self) -> str:
        """``"x_appbuilder"`` (appbuilder only; MB has no such member)."""
        return HOST_NAME

    @property
    def config(self) -> Mapping[str, Any]:
        """``<ext>/config.toml`` parsed, recursively read-only; ``{}`` when absent."""
        if self._config is None:
            path = self._manifest.root / CONFIG_FILENAME
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                raise ExtensionError(f"{CONFIG_FILENAME} is invalid: {exc}") from exc
            self._config = _freeze(data)
        return self._config

    def load_config(self, model: Any, *, section: str | None = None) -> Any:
        """``config.toml`` (or one top-level ``section``) validated by a pydantic ``model``."""
        data = _thaw(self.config)
        if section is not None:
            if not isinstance(section, str) or not section:
                raise ExtensionError("load_config: section must be a non-empty string")
            data = data.get(section, {})
        validate = getattr(model, "model_validate", None)
        if not callable(validate):
            raise ExtensionError("load_config: model must be a pydantic model class")
        return validate(data)

    def secret_store(self, namespace: str | None = None) -> ScopedSecrets:
        """The extension's own ``ext.<name>`` secret space (``namespace`` must be ``None``)."""
        if namespace is not None:
            raise UnsupportedMemberError("secret_store(namespace=...)")
        return ScopedSecrets(self._secret_store, self._manifest.name)

    def proxy_url(self) -> str | None:
        """The app's current proxy URL (may embed credentials -- never log it)."""
        return self._proxy_url()

    @property
    def ssl_verify(self) -> bool:
        """The app's current TLS-verification setting; read it per request."""
        return self._ssl_verify()

    def model_workspace(self) -> Path | None:
        """appbuilder only: the model workspace folder chosen in the app's settings, read
        live (not a chat session's own working directory); ``None`` when unknown."""
        value = self._model_workspace() if self._model_workspace is not None else ""
        return Path(value) if value else None

    def host_settings(self) -> dict[str, Any]:
        """appbuilder only: the non-secret ``settings_schema`` values (stored, else default,
        else ``None``), read live. Secrets: ``ctx.secret_store().get(key)``."""
        return resolved_values(self._manifest, self._config_values.read(self._manifest.name))

    # -- registrations -------------------------------------------------------------

    @_phases(ExtensionPhase.WIRE)
    def register_chat_tool(
        self,
        name: str,
        handler: Callable[[Any], Awaitable[Any]],
        *,
        schema: Mapping[str, Any] | None = None,
        descriptor: Any = None,
        validate_arguments: bool = True,
    ) -> None:
        """Register the chat tool ``name`` declared in ``contributes.tools`` (MB contract).

        ``handler`` must be ``async def handler(request)``; ``request`` has
        ``arguments`` (dict), ``conversation_id``, ``tab_id``, ``tool_name``. A
        plain return value is a success; ``{"ok": False, "error_code",
        "error_message"}`` is a failure; raising is ``handler_failed``. ``schema``
        is the OpenAI function schema; without it the tool is not advertised.
        """
        del validate_arguments  # appbuilder always validates the same way
        where = f"register_chat_tool({name!r})"
        if descriptor is not None:
            raise UnsupportedMemberError("register_chat_tool(descriptor=...)")
        decl = self._manifest.tool(name) if isinstance(name, str) else None
        if decl is None:
            raise ExtensionError(f"{where}: not declared in the manifest's contributes.tools")
        if name in self._pending:
            raise ExtensionError(f"{where}: registered twice")
        if not _is_async_callable(handler):
            raise ExtensionError(
                f"{where}: handler must be an async function (async def handler(request))"
            )
        if schema is not None:
            schema = _check_tool_schema(name, schema)
        self._pending[name] = _PendingTool(
            name=name, handler=handler, schema=schema, declaration=decl
        )

    @_phases(ExtensionPhase.BUILD, ExtensionPhase.WIRE)
    def register_router(
        self,
        router_factory: Callable[[Any, Any], Any],
        *,
        prefix: str,
        public_prefixes: tuple[str, ...] = (),
        csrf_exempt_prefixes: tuple[str, ...] = (),
    ) -> None:
        """Serve ``router_factory(services, ctx)`` (a FastAPI ``APIRouter``) under ``prefix``.

        ``prefix`` must be ``/api/ext/<name>`` or below it. The routes are behind the
        app's login and CSRF protection and are removed (after in-flight requests
        finish, at most 5 s) when the extension is unloaded.
        """
        if public_prefixes:
            raise UnsupportedMemberError("register_router(public_prefixes=...)")
        if csrf_exempt_prefixes:
            raise UnsupportedMemberError("register_router(csrf_exempt_prefixes=...)")
        if not callable(router_factory):
            raise ExtensionError("register_router: router_factory is not callable")
        own = _ROUTER_PREFIX + self._manifest.name
        if (
            not isinstance(prefix, str)
            or prefix.endswith("/")
            or not (prefix == own or prefix.startswith(own + "/"))
            or "//" in prefix
            or any(s in (".", "..") for s in prefix.split("/"))
        ):
            raise ExtensionError(f"register_router: prefix {prefix!r} must be {own!r} or below it")
        if any(p == prefix for _f, p in self._routers):
            raise ExtensionError(f"register_router: prefix {prefix!r} registered twice")
        self._routers.append((router_factory, prefix))

    @_phases(ExtensionPhase.WIRE, ExtensionPhase.STARTUP)
    def report_availability(self, available: bool, detail: str | None = None) -> None:
        """Report runtime availability (``False``: its routes answer 503 until reported back)."""
        self._on_availability(self._manifest.name, bool(available), str(detail or ""))

    @_phases(ExtensionPhase.WIRE)
    def register_action(self, action_id: str, handler: Callable[[ActionCall], Any]) -> None:
        """appbuilder only: handle ``x_appbuilder.ui.actions[].id`` ``action_id``.

        ``handler(call: ActionCall)`` may be sync (worker thread) or async; it
        returns an :class:`ActionResult`, a ``str`` (a message) or ``None``.
        """
        ui = self._manifest.ui
        if ui is None or ui.action(action_id) is None:
            raise ExtensionError(
                f"register_action({action_id!r}): not declared in x_appbuilder.ui.actions"
            )
        if action_id in self._actions:
            raise ExtensionError(f"register_action({action_id!r}): registered twice")
        if not callable(handler):
            raise ExtensionError(f"register_action({action_id!r}): handler is not callable")
        self._actions[action_id] = handler

    @_phases(*_ANY_PHASE)
    def set_mcp_servers(self, specs: Iterable[Mapping[str, Any]]) -> None:
        """appbuilder only: the COMPLETE set of MCP servers the code wants now (desired state).

        Needs ``x_appbuilder.dynamic_mcp_servers: true``. Each spec: ``name``
        (kebab-case; the app-wide name is ``<extension>-<name>``), ``transport``
        (``stdio`` default / ``http`` / ``sse``), ``command`` + ``args`` + ``env`` +
        ``cwd`` (stdio) or ``url`` + ``headers``, ``timeout_s``, ``secret_env``
        (env keys holding credentials). Takes effect after ``await ctx.apply_mcp()``
        (or the next extension change); servers whose config did not change keep
        their session.
        """
        if not self._manifest.dynamic_mcp_servers:
            raise ExtensionError(
                "set_mcp_servers: the manifest must declare "
                '"x_appbuilder.dynamic_mcp_servers": true'
            )
        resolved: dict[str, ResolvedMcpServer] = {}
        static = {d.name for d in self._manifest.mcp_servers}
        for index, spec in enumerate(specs):
            server = _resolve_dynamic_mcp(
                self._manifest.name, spec, where=f"set_mcp_servers[{index}]"
            )
            short = server.name[len(self._manifest.name) + 1 :]
            if short in resolved or short in static:
                raise ExtensionError(
                    f"set_mcp_servers[{index}]: {short!r} is given twice "
                    "(or declared in x_appbuilder.mcp_servers)"
                )
            resolved[short] = server
        self._dynamic_mcp = resolved
        if self._phase in (ExtensionPhase.STARTUP, ExtensionPhase.RUNTIME):
            self._on_mcp_changed(self._manifest.name)

    async def apply_mcp(self) -> None:
        """appbuilder only: wait until the MCP registry matches the current servers (removed
        ones disconnected and their processes ended). Call it from a route handler."""
        if self._phase not in (ExtensionPhase.STARTUP, ExtensionPhase.RUNTIME):
            raise ExtensionPhaseError(
                "apply_mcp",
                self._phase,
                frozenset({ExtensionPhase.STARTUP, ExtensionPhase.RUNTIME}),
            )
        self._on_mcp_changed(self._manifest.name)
        if self._mcp_apply is not None:
            await self._mcp_apply()

    # -- host side ---------------------------------------------------------------------

    def _enter(self, phase: ExtensionPhase) -> None:
        self._phase = phase

    def _close(self) -> None:
        self._phase = ExtensionPhase.SHUTDOWN
        self.logger.removeFilter(self._log_filter)
        self._pending.clear()
        self._actions.clear()
        self._routers.clear()
        self._dynamic_mcp.clear()


class _PrefixFilter(logging.Filter):
    """Start every record's message with ``[<extension name>] `` (once)."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self._tag = f"[{name}] "

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.msg if isinstance(record.msg, str) else str(record.msg)
        if not msg.startswith(self._tag):
            record.msg = self._tag + msg
        return True


def _attach_prefix_filter(log: logging.Logger, name: str) -> _PrefixFilter:
    for old in [f for f in log.filters if isinstance(f, _PrefixFilter)]:
        log.removeFilter(old)
    new = _PrefixFilter(name)
    log.addFilter(new)
    return new


# -- the host ------------------------------------------------------------------------

ToolAddedHook = Callable[[str, "str | None"], None]
ToolRemovedHook = Callable[[str], None]


@dataclass(slots=True)
class _Loaded:
    """Runtime state of one loaded extension."""

    manifest: ExtensionManifest
    ctx: ExtensionContext | None = None
    module: ModuleType | None = None
    services: Any = None
    sys_path_entry: str | None = None
    started: bool = False
    routers_mounted: bool = False


class UserExtensionHost:
    """Loads the extensions under ``scan_root`` (and ``builtin_root``).

    Mutations (load / reload / unload / start) are not thread-safe: the
    composition root serialises them with one lock and runs them in a worker
    thread. Read accessors work on snapshots and may run concurrently.
    """

    def __init__(
        self,
        scan_root: Path,
        sink: ToolSink,
        *,
        data_root: Path,
        builtin_root: Path | None = None,
        taken_skill_ids: Callable[[], frozenset[str]] | None = None,
        reserved_tool_names: frozenset[str] = frozenset(),
        on_tool_added: ToolAddedHook | None = None,
        on_tool_removed: ToolRemovedHook | None = None,
        is_disabled: Callable[[str], bool] | None = None,
        sandbox_choice: Callable[[str], bool | None] | None = None,
        secret_store: SecretStoreLike | None = None,
        proxy_url: Callable[[], str | None] | None = None,
        ssl_verify: Callable[[], bool] | None = None,
        config_values: ConfigValuesLike | None = None,
        edition: str = "internal",
        requirement_checker: Callable[[str], str | None] | None = None,
        model_workspace: Callable[[], str] | None = None,
    ) -> None:
        """``requirement_checker(req)``: ``None`` when the PEP 508 requirement is
        satisfied, else the reason (default: :func:`check_requirement`)."""
        self._scan_root = scan_root
        self._builtin_root = builtin_root
        self._sink = sink
        self._data_root = data_root
        self._taken_skill_ids = taken_skill_ids or frozenset
        self._reserved = frozenset(reserved_tool_names)
        self._on_tool_added = on_tool_added or (lambda _n, _g: None)
        self._on_tool_removed = on_tool_removed or (lambda _n: None)
        self._is_disabled = is_disabled or (lambda _n: False)
        self._sandbox_choice = sandbox_choice or (lambda _n: None)
        self._sandbox_defaults: dict[str, bool] = {}
        self._secret_store = secret_store
        self._proxy_url = proxy_url
        self._ssl_verify = ssl_verify
        self._model_workspace = model_workspace
        self._config_values: ConfigValuesLike = config_values or JsonConfigValues(
            data_root.joinpath(*CONFIG_DIRNAME)
        )
        self._edition = edition
        self._check_requirement = requirement_checker or check_requirement
        self._statuses: dict[str, ExtensionStatus] = {}
        self._loaded: dict[str, _Loaded] = {}
        self._tools: dict[str, RegisteredTool] = {}
        self._skill_roots: dict[str, ExtensionSkillRoot] = {}
        self._prompts: dict[str, tuple[PromptFragment, ...]] = {}
        self._load_tokens: dict[str, int] = {}
        self._mcp: dict[str, tuple[ResolvedMcpServer, ...]] = {}
        self._router_host: RouterHost | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._started = False
        #: ``report_availability`` calls made during WIRE (before the status is recorded).
        self._pending_availability: dict[str, tuple[bool, str]] = {}
        #: Bound by the composition root: bring the MCP registry in line (async).
        self.mcp_apply: Callable[[], Awaitable[None]] | None = None

    # -- read accessors --------------------------------------------------------------

    @property
    def scan_root(self) -> Path:
        return self._scan_root

    @property
    def builtin_root(self) -> Path | None:
        return self._builtin_root

    @property
    def data_root(self) -> Path:
        return self._data_root

    @property
    def config_values(self) -> ConfigValuesLike:
        return self._config_values

    def builtin_names(self) -> frozenset[str]:
        if self._builtin_root is None:
            return frozenset()
        return frozenset(p.name for p in discover_extension_dirs(self._builtin_root))

    def is_builtin(self, name: str) -> bool:
        return name in self.builtin_names()

    def _all_dirs(self) -> list[Path]:
        builtin = discover_extension_dirs(self._builtin_root) if self._builtin_root else []
        return builtin + discover_extension_dirs(self._scan_root)

    @property
    def statuses(self) -> tuple[ExtensionStatus, ...]:
        snap = dict(self._statuses)
        return tuple(snap[k] for k in sorted(snap))

    def status(self, name: str) -> ExtensionStatus | None:
        return self._statuses.get(name)

    @property
    def tools(self) -> Mapping[str, RegisteredTool]:
        return dict(self._tools)

    def tools_of_group(self, group: str) -> frozenset[str]:
        return frozenset(
            t.name for t in list(dict(self._tools).values()) if t.declaration.group == group
        )

    def skill_roots(self) -> tuple[ExtensionSkillRoot, ...]:
        snap = dict(self._skill_roots)
        return tuple(snap[k] for k in sorted(snap))

    def skill_default_modes(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for root in self.skill_roots():
            for skill_id, mode in root.default_modes.items():
                if skill_id in root.skill_ids:
                    out.setdefault(skill_id, mode)
        return out

    def manifest(self, name: str) -> ExtensionManifest:
        """``name``'s manifest from disk (works for a disabled / failed extension too)."""
        for ext_dir in self._all_dirs():
            if ext_dir.name == name:
                return load_manifest(ext_dir)
        raise UnknownExtensionError(name)

    def secrets_of(self, name: str) -> ScopedSecrets:
        return ScopedSecrets(self._secret_store, name)

    def data_dir_of(self, name: str) -> Path:
        return self._data_root.joinpath(*DATA_DIRNAME, name)

    # -- sandbox ----------------------------------------------------------------------

    def _sandboxed(self, name: str) -> bool:
        choice = self._sandbox_choice(name)
        return self._sandbox_defaults.get(name, False) if choice is None else choice

    def refresh_sandbox(self, name: str) -> ExtensionStatus:
        """The user changed the switch; nothing needs reloading."""
        status = self._statuses.get(name)
        if status is None:
            raise UnknownExtensionError(name)
        status.sandbox = self._sandboxed(name)
        return status

    def sandboxed_names(self) -> frozenset[str]:
        return frozenset(s.name for s in self.statuses if s.sandbox)

    def sandbox_hidden(
        self, selected: frozenset[str]
    ) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
        """``(tool names, skill ids, MCP server names)`` a turn must not use: those of
        sandboxed extensions that are not ``selected``."""
        tools: set[str] = set()
        skills: set[str] = set()
        servers: set[str] = set()
        for status in self.statuses:
            if status.sandbox and status.name not in selected:
                tools.update(status.tools)
                skills.update(status.skills)
                servers.update(status.mcp_servers)
        return frozenset(tools), frozenset(skills), frozenset(servers)

    def prompt_fragments(
        self, when: str, *, extensions: frozenset[str] | None = None
    ) -> tuple[PromptFragment, ...]:
        snap = dict(self._prompts)
        return tuple(
            f
            for name in sorted(snap)
            if extensions is None or name in extensions
            for f in snap[name]
            if f.when == when
        )

    # -- app binding ----------------------------------------------------------------

    def bind_router_host(self, router_host: RouterHost) -> None:
        """The web app exists: mount the routers of every loaded extension (a failure
        fails that extension)."""
        self._router_host = router_host
        for name in sorted(self._loaded):
            self._mount_or_fail(name)

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """The API lifespan started: run ``on_startup`` of every loaded extension.

        ``loop``: the app's event loop; coroutine hooks run on it (call this from
        a worker thread, never on the loop itself). Extensions loaded later start
        at once.
        """
        self._loop = loop
        self._started = True
        for name in sorted(self._loaded):
            self._start_or_fail(name)

    # -- load / unload -----------------------------------------------------------------

    def load_all(self) -> tuple[ExtensionStatus, ...]:
        builtin = self.builtin_names()
        for ext_dir in self._all_dirs():
            if self._loaded_from(ext_dir):
                continue
            if ext_dir.parent == self._scan_root and ext_dir.name in builtin:
                logger.warning("user_extensions.name_taken_by_builtin dir=%s (ignored)", ext_dir)
                continue
            self._statuses.pop(ext_dir.name, None)
            self._record(self.load(ext_dir))
        return self.statuses

    def reload_all(self) -> tuple[ExtensionStatus, ...]:
        self.unload_all()
        return self.load_all()

    def reload(self, name: str) -> ExtensionStatus:
        ext_dir = self._ext_dir(name)
        self.unload(name)
        status = self.load(ext_dir)
        self._record(status)
        return status

    def remove(self, name: str, *, purge_data: bool = False) -> None:
        """Uninstall: unload and delete the directory; ``purge_data`` also deletes
        ``<data>/ext_data/<name>``, the stored settings and every ``ext.<name>`` secret."""
        if self.is_builtin(name):
            raise BuiltinExtensionError(name)
        ext_dir = self._scan_root / name
        if name in {"", ".", ".."} or "/" in name or "\\" in name:
            raise UnknownExtensionError(name)
        if not ext_dir.exists() and not ext_dir.is_symlink() and name not in self._statuses:
            raise UnknownExtensionError(name)
        self.unload(name)
        _remove_tree(ext_dir)
        if purge_data:
            _remove_tree(self.data_dir_of(name))
            # Code shared with MB may spell out its convention instead of using ``data_dir``.
            _remove_tree(self._data_root / "ext_data" / name)
            try:
                self._config_values.forget(name)
            except (OSError, ValueError):
                logger.warning(
                    "user_extensions.config_forget_failed extension=%s", name, exc_info=True
                )
            secrets = self.secrets_of(name)
            try:
                for key in secrets.list_keys():
                    secrets.delete(key)
            except ExtensionError:
                pass  # no secret store in this host

    def unload(self, name: str) -> bool:
        """Unload one extension. ``False`` when nothing was known under ``name``."""
        known = name in self._statuses
        loaded = self._loaded.pop(name, None)
        if loaded is not None:
            self._teardown(name, loaded)
        self._statuses.pop(name, None)
        return known or loaded is not None

    def unload_all(self) -> None:
        for name in sorted(set(self._statuses) | set(self._loaded), reverse=True):
            self.unload(name)

    def load(self, ext_dir: Path) -> ExtensionStatus:
        """Load one extension directory. Never raises."""
        builtin = self._builtin_root is not None and ext_dir.parent == self._builtin_root
        try:
            status = self._load(ext_dir)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            logger.warning("user_extensions.load_failed dir=%s", ext_dir, exc_info=True)
            loaded = self._loaded.pop(ext_dir.name, None)
            if loaded is not None:
                self._teardown(ext_dir.name, loaded)
            status = ExtensionStatus(
                name=ext_dir.name,
                root=ext_dir,
                state="failed",
                error=f"host error: {type(exc).__name__}: {exc}",
            )
        status.builtin = builtin
        return status

    def _load(self, ext_dir: Path) -> ExtensionStatus:  # noqa: PLR0911 - one exit per outcome
        def failed(error: str, **kw: Any) -> ExtensionStatus:
            return ExtensionStatus(
                name=ext_dir.name, root=ext_dir, state="failed", error=error, **kw
            )

        if not ext_dir.is_dir():
            return failed("the extension directory no longer exists")
        try:
            manifest = load_manifest(ext_dir)
        except ManifestError as exc:
            return failed(str(exc))
        status = ExtensionStatus(
            name=manifest.name, root=ext_dir, state="failed", version=manifest.version
        )
        if manifest.name in self._loaded:
            status.error = "an extension with this name is already loaded"
            return status
        self._sandbox_defaults[manifest.name] = manifest.sandbox
        status.sandbox = self._sandboxed(manifest.name)
        if self._is_disabled(manifest.name):
            status.state = "disabled"
            return status
        try:
            check_package(manifest)
            missing = [
                r for r in manifest.requires_python if self._check_requirement(r) is not None
            ]
            if missing:
                status.missing_python = tuple(missing)
                reasons = "; ".join(f"{r}: {self._check_requirement(r)}" for r in missing)
                raise ExtensionError(f"requires.python not satisfied ({reasons})")  # noqa: TRY301
            fragments = _read_prompts(manifest)
        except (PackageError, ExtensionError) as exc:
            status.error = str(exc)
            return status

        loaded = _Loaded(manifest=manifest)
        self._loaded[manifest.name] = loaded
        if manifest.python_package is not None:
            error = self._run_code(loaded, status)
            if error:
                self._loaded.pop(manifest.name, None)
                self._teardown(manifest.name, loaded)
                status.error = error
                return status
        status.state = "loaded"
        status.tools = tuple(t for t, r in self._tools.items() if r.extension == manifest.name)
        self._commit_skills(manifest, status)
        self._commit_prompts(manifest.name, fragments, status)
        self._commit_mcp(manifest, status)
        self._load_tokens[manifest.name] = self._load_tokens.get(manifest.name, 0) + 1
        available, detail = self._pending_availability.pop(manifest.name, (True, ""))
        status.available, status.unavailable_detail = available, ("" if available else detail)
        self._statuses[manifest.name] = status
        if self._router_host is not None:
            error = self._mount(manifest.name)
            if error:
                return self._fail_loaded(manifest.name, status, error)
        if self._started:
            error = self._start(manifest.name)
            if error:
                return self._fail_loaded(manifest.name, status, error)
        return status

    def _fail_loaded(self, name: str, status: ExtensionStatus, error: str) -> ExtensionStatus:
        loaded = self._loaded.pop(name, None)
        if loaded is not None:
            self._teardown(name, loaded)
        status.state = "failed"
        status.error = error
        status.tools = ()
        status.skills = ()
        status.mcp_servers = ()
        status.prompts = {}
        status.routes = ()
        return status

    def _run_code(self, loaded: _Loaded, status: ExtensionStatus) -> str:
        """Import + BUILD + WIRE + commit tools. ``""`` on success, else the error."""
        manifest = loaded.manifest
        ctx = ExtensionContext(
            manifest,
            data_root=self._data_root,
            secret_store=self._secret_store,
            proxy_url=self._proxy_url,
            ssl_verify=self._ssl_verify,
            config_values=self._config_values,
            mcp_apply=self._apply_mcp,
            on_mcp_changed=self._mcp_changed,
            on_availability=self._set_availability,
            model_workspace=self._model_workspace,
        )
        loaded.ctx = ctx
        try:
            loaded.module, loaded.sys_path_entry = _import_package(manifest)
            build = _hook(loaded.module, "build_services")
            if build is not None:
                loaded.services = _require_sync("build_services", build(ctx))
            ctx._enter(ExtensionPhase.WIRE)
            wire = _hook(loaded.module, "wire_into_chat")
            if wire is not None:
                _check_tool_names(
                    _require_sync("wire_into_chat", wire(ctx, loaded.services))
                )
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - untrusted code; incl. SystemExit
            status.warnings.extend(ctx._warnings)
            return f"{type(exc).__name__}: {exc}"
        # WIRE is over: registrations are closed; STARTUP is entered by _start.
        ctx._enter(ExtensionPhase.RUNTIME)
        registered = set(ctx._pending)
        undeclared_missing = sorted(manifest.tool_names - registered)
        if undeclared_missing:
            return (
                "declared in contributes.tools but never registered with ctx.register_chat_tool: "
                + ", ".join(undeclared_missing)
            )
        taken = self._sink.tool_names() | self._reserved | set(self._tools)
        clash = sorted(registered & taken)
        if clash:
            return f"tool name(s) already used by another tool: {', '.join(clash)}"
        for pending in ctx._pending.values():
            self._on_tool_added(pending.name, pending.declaration.group)
            held = self._sink.register(pending.name, pending.handler, schema=pending.schema)
            self._tools[pending.name] = RegisteredTool(
                name=pending.name,
                extension=manifest.name,
                declaration=pending.declaration,
                handler=held if held is not None else self._sink.handler_for(pending.name),
            )
        ctx._pending.clear()
        for action in manifest.ui.actions if manifest.ui is not None else ():
            if action.id not in ctx._actions:
                status.warnings.append(
                    f"action {action.id!r} is declared but has no handler (its button is hidden)"
                )
        status.warnings.extend(ctx._warnings)
        return ""

    def _mount_or_fail(self, name: str) -> None:
        status = self._statuses.get(name)
        error = self._mount(name)
        if error and status is not None:
            self._record(self._fail_loaded(name, status, error))

    def _start_or_fail(self, name: str) -> None:
        status = self._statuses.get(name)
        error = self._start(name)
        if error and status is not None:
            self._record(self._fail_loaded(name, status, error))

    def _mount(self, name: str) -> str:
        loaded = self._loaded.get(name)
        if (
            loaded is None
            or loaded.ctx is None
            or loaded.routers_mounted
            or not loaded.ctx._routers
        ):
            return ""
        assert self._router_host is not None
        routers: list[tuple[Any, str]] = []
        try:
            for factory, prefix in loaded.ctx._routers:
                router = factory(loaded.services, loaded.ctx)
                if inspect.isawaitable(router):
                    if inspect.iscoroutine(router):
                        router.close()
                    raise ExtensionError(  # noqa: TRY301
                        f"router factory for {prefix!r} must be synchronous"
                    )
                routers.append((router, prefix))
            self._router_host.mount(name, routers)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            logger.warning("user_extensions.router_mount_failed extension=%s", name, exc_info=True)
            return f"router: {type(exc).__name__}: {exc}"
        loaded.routers_mounted = True
        status = self._statuses.get(name)
        if status is not None:
            status.routes = tuple(p for _r, p in routers)
        return ""

    def _start(self, name: str) -> str:
        loaded = self._loaded.get(name)
        if loaded is None or loaded.started:
            return ""
        ctx = loaded.ctx
        if ctx is None:
            loaded.started = True
            return ""
        ctx._enter(ExtensionPhase.STARTUP)
        hook = _hook(loaded.module, "on_startup")
        loaded.started = True
        try:
            if hook is not None:
                self._call_hook(hook, ctx, is_primary=True, timeout=_STARTUP_TIMEOUT_S)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            logger.warning("user_extensions.startup_failed extension=%s", name, exc_info=True)
            return f"on_startup: {type(exc).__name__}: {exc}"
        finally:
            ctx._enter(ExtensionPhase.RUNTIME)
        # Servers set during STARTUP are picked up by the caller's MCP sync.
        status = self._statuses.get(name)
        if status is not None:
            self._commit_mcp(loaded.manifest, status)
        return ""

    def _teardown(self, name: str, loaded: _Loaded) -> None:
        """Routers, tools, ``on_shutdown``, registrations, modules -- each step isolated."""
        if loaded.routers_mounted and self._router_host is not None:
            try:
                self._router_host.unmount(name, drain_timeout=ROUTE_DRAIN_TIMEOUT_S)
            except Exception:
                logger.warning(
                    "user_extensions.router_unmount_failed extension=%s", name, exc_info=True
                )
            loaded.routers_mounted = False
        for tool in [t for t in list(self._tools.values()) if t.extension == name]:
            self._unregister_tool(tool)
        ctx = loaded.ctx
        if ctx is not None:
            hook = _hook(loaded.module, "on_shutdown")
            if loaded.started and hook is not None:
                ctx._enter(ExtensionPhase.SHUTDOWN)
                try:
                    self._call_hook(hook, ctx, timeout=loaded.manifest.shutdown_timeout_s)
                except KeyboardInterrupt:
                    raise
                except BaseException:
                    logger.warning(
                        "user_extensions.shutdown_failed extension=%s", name, exc_info=True
                    )
            ctx._close()
        self._skill_roots.pop(name, None)
        self._prompts.pop(name, None)
        self._mcp.pop(name, None)
        self._pending_availability.pop(name, None)
        if loaded.manifest.python_package is not None and loaded.sys_path_entry is not None:
            _forget_package(loaded.manifest.python_package, loaded.sys_path_entry)

    def _unregister_tool(self, tool: RegisteredTool) -> None:
        self._tools.pop(tool.name, None)
        if tool.handler is None or self._sink.handler_for(tool.name) is tool.handler:
            self._sink.unregister(tool.name)
            self._on_tool_removed(tool.name)
        else:
            logger.warning(
                "user_extensions.tool_replaced extension=%s tool=%s (left in place)",
                tool.extension,
                tool.name,
            )

    def _call_hook(
        self, fn: Callable[..., Any], *args: Any, timeout: float | None, **kwargs: Any
    ) -> None:
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result):
            _await_blocking(result, self._loop, timeout)

    def _record(self, status: ExtensionStatus) -> None:
        self._statuses[status.name] = status
        _log_status(status)

    def _loaded_from(self, ext_dir: Path) -> bool:
        return any(s.root == ext_dir and s.state != "failed" for s in list(self._statuses.values()))

    def _ext_dir(self, name: str) -> Path:
        for ext_dir in self._all_dirs():
            if ext_dir.name == name:
                return ext_dir
        known = self._statuses.get(name)
        if known is not None:
            return known.root
        raise UnknownExtensionError(name)

    # -- conversation hook ----------------------------------------------------------------

    async def close_conversation(self, conversation_id: str, *, reason: str = "deleted") -> None:
        """Call ``on_conversation_close(ctx, conversation_id, reason=...)`` of every loaded
        extension (on the event loop; a failure is logged, never raised)."""
        for name, loaded in sorted(dict(self._loaded).items()):
            hook = _hook(loaded.module, "on_conversation_close")
            if hook is None or loaded.ctx is None or not loaded.started:
                continue
            try:
                result = hook(loaded.ctx, conversation_id, reason=reason)
                if inspect.isawaitable(result):
                    await asyncio.wait_for(
                        _as_coroutine(result), timeout=loaded.manifest.shutdown_timeout_s
                    )
            except Exception:
                logger.warning(
                    "user_extensions.conversation_close_failed extension=%s", name, exc_info=True
                )

    # -- availability / MCP ---------------------------------------------------------------

    def _set_availability(self, name: str, available: bool, detail: str) -> None:
        status = self._statuses.get(name)
        if status is not None:
            status.available = available
            status.unavailable_detail = "" if available else detail
        else:  # during WIRE the status is not recorded yet: remember on the side
            self._pending_availability[name] = (available, detail)

    def is_available(self, name: str) -> bool:
        status = self._statuses.get(name)
        return status is not None and status.state == "loaded" and status.available

    def mcp_servers(self) -> tuple[ResolvedMcpServer, ...]:
        snap = dict(self._mcp)
        return tuple(sorted((s for v in snap.values() for s in v), key=lambda s: s.name))

    def refresh_mcp(self, name: str) -> None:
        """Re-resolve a loaded extension's servers (its settings or dynamic set changed)."""
        loaded = self._loaded.get(name)
        status = self._statuses.get(name)
        if loaded is None or status is None or status.state != "loaded":
            return
        status.warnings = [w for w in status.warnings if not w.startswith("mcp server ")]
        self._commit_mcp(loaded.manifest, status)

    def _mcp_changed(self, name: str) -> None:
        self.refresh_mcp(name)

    async def _apply_mcp(self) -> None:
        if self.mcp_apply is not None:
            await self.mcp_apply()

    def _commit_mcp(self, manifest: ExtensionManifest, status: ExtensionStatus) -> None:
        resolved: list[ResolvedMcpServer] = []
        for decl in manifest.mcp_servers:
            try:
                resolved.append(self._resolve_mcp(manifest, decl))
            except ExtensionError as exc:
                status.warnings.append(f"mcp server {decl.name!r} not started: {exc}")
        loaded = self._loaded.get(manifest.name)
        if loaded is not None and loaded.ctx is not None:
            dyn = loaded.ctx._dynamic_mcp
            resolved.extend(dyn[k] for k in sorted(dyn))
        if resolved:
            self._mcp[manifest.name] = tuple(resolved)
        else:
            self._mcp.pop(manifest.name, None)
        status.mcp_servers = tuple(s.name for s in resolved)

    def _resolve_mcp(self, manifest: ExtensionManifest, decl: Any) -> ResolvedMcpServer:
        name = manifest.name
        settings = resolved_values(manifest, self._config_values.read(name))
        secrets = self.secrets_of(name)
        used_secret = False

        def one(match: re.Match[str]) -> str:
            nonlocal used_secret
            ph = match.group(1)
            if ph == "root":
                return str(manifest.root)
            if ph == "data_dir":
                data_dir = self.data_dir_of(name)
                data_dir.mkdir(parents=True, exist_ok=True)
                return str(data_dir)
            if ph == "python":
                return sys.executable
            kind, _, key = ph.partition(":")
            if kind == "setting":
                v = settings.get(key)
                return "" if v is None else (str(v).lower() if isinstance(v, bool) else str(v))
            try:
                present = secrets.exists(key)
                secret = secrets.get(key) if present else None
            except Exception as exc:
                raise ExtensionError(f"secret {key!r} cannot be read: {exc}") from exc
            if secret is None:
                raise ExtensionError(f"secret setting {key!r} is not set")
            used_secret = True
            return secret

        def fill(value: str) -> str:
            return _PLACEHOLDER.sub(one, value)

        env: dict[str, str] = {}
        secret_env: list[str] = []
        for key, value in decl.env.items():
            used_secret = False
            env[key] = fill(value)
            if used_secret:
                secret_env.append(key)
        return ResolvedMcpServer(
            name=f"{name}-{decl.name}",
            extension=name,
            transport=decl.transport,
            command=fill(decl.command) if decl.command is not None else None,
            args=tuple(fill(a) for a in decl.args),
            env=env,
            # No default cwd: a process sitting in the extension directory would keep
            # Windows from deleting it on uninstall.
            cwd=fill(decl.cwd) if decl.cwd is not None else None,
            url=fill(decl.url) if decl.url is not None else None,
            headers={k: fill(v) for k, v in decl.headers.items()},
            timeout_s=decl.timeout_s,
            secret_env_keys=tuple(secret_env),
        )

    # -- prompts / skills -----------------------------------------------------------------

    def _commit_prompts(
        self, name: str, fragments: tuple[PromptFragment, ...], status: ExtensionStatus
    ) -> None:
        if fragments:
            self._prompts[name] = fragments
        counts: dict[str, int] = {}
        for f in fragments:
            counts[f.when] = counts.get(f.when, 0) + 1
        status.prompts = counts

    def _commit_skills(self, manifest: ExtensionManifest, status: ExtensionStatus) -> None:
        claimed = {sid for r in self._skill_roots.values() for sid in r.skill_ids}
        root = _collect_skills(
            manifest,
            edition=self._edition,
            taken=self._taken_skill_ids(),
            claimed=frozenset(claimed),
            warnings=status.warnings,
        )
        if root is not None:
            self._skill_roots[manifest.name] = root
            status.skills = root.skill_ids

    # -- UI (actions, commands, front end) ---------------------------------------------------

    def ui_entries(self) -> list[dict[str, Any]]:
        """The Extension menu: loaded extensions with ``x_appbuilder.ui`` or a ``frontend``."""
        out: list[dict[str, Any]] = []
        owners = self._command_owners()
        for status in self.statuses:
            loaded = self._loaded.get(status.name)
            if status.state != "loaded" or loaded is None:
                continue
            manifest = loaded.manifest
            ui = manifest.ui
            # A sandboxed extension needs a menu entry, or it could never be used.
            if ui is None and manifest.frontend is None and not status.sandbox:
                continue
            handled = set(loaded.ctx._actions) if loaded.ctx is not None else set()
            out.append(
                {
                    "name": status.name,
                    "label": manifest.label,
                    "labels": dict(manifest.display_name),
                    "description": manifest.description,
                    "descriptions": dict(manifest.descriptions),
                    "sandbox": status.sandbox,
                    "module": self.ui_module_url(status.name),
                    "tool_panels": [
                        {"tool": t.name, "panel": t.opens_panel, "key": t.opens_panel_key}
                        for t in manifest.tools
                        if t.opens_panel
                    ],
                    "commands": [
                        {
                            "name": c.name,
                            "action": c.action,
                            "description": c.description,
                            "descriptions": dict(c.descriptions),
                            "subcommands": [
                                {
                                    "name": s.name,
                                    "description": s.description,
                                    "descriptions": dict(s.descriptions),
                                }
                                for s in c.subcommands
                            ],
                        }
                        for c in (ui.commands if ui is not None else ())
                        if c.action in handled and owners.get(c.name) == status.name
                    ],
                }
            )
        return out

    def _command_owners(self) -> dict[str, str]:
        owners: dict[str, str] = {}
        losers: dict[str, list[str]] = {}
        for status in sorted(self.statuses, key=lambda s: s.name):
            loaded = self._loaded.get(status.name)
            if (
                status.state != "loaded"
                or loaded is None
                or loaded.ctx is None
                or loaded.manifest.ui is None
            ):
                continue
            for c in loaded.manifest.ui.commands:
                if c.action not in loaded.ctx._actions:
                    continue
                if c.name not in owners:
                    owners[c.name] = status.name
                elif owners[c.name] != status.name:
                    losers.setdefault(status.name, []).append(c.name)
        for status in self.statuses:
            status.warnings[:] = [w for w in status.warnings if not w.startswith(_LOST_COMMAND)]
            for name in losers.get(status.name, []):
                status.warnings.append(
                    f"{_LOST_COMMAND}/{name} is already used by the extension {owners[name]!r}; "
                    f"it is not available here. Type /{owners[name]}:{name} for that one."
                )
        return owners

    def ui_module_dir(self, name: str) -> Path | None:
        """``<ext>/frontend`` of a LOADED extension (the only directory served), else ``None``."""
        loaded = self._loaded.get(name)
        status = self._statuses.get(name)
        if (
            loaded is None
            or status is None
            or status.state != "loaded"
            or loaded.manifest.frontend_dir is None
        ):
            return None
        root = loaded.manifest.root.resolve()
        directory = (loaded.manifest.root / loaded.manifest.frontend_dir).resolve()
        if not directory.is_dir() or not directory.is_relative_to(root):
            return None
        return directory

    def ui_module_url(self, name: str) -> str | None:
        """``/api/ext/<name>/_ui/index.js?v=<version>-<n>`` (``v`` changes with every load)."""
        loaded = self._loaded.get(name)
        directory = self.ui_module_dir(name)
        if loaded is None or directory is None:
            return None
        file = loaded.manifest.frontend_file
        if file is None or not (directory / file).is_file():
            return None
        token = self._load_tokens.get(name, 0)
        return f"/api/ext/{name}/_ui/{file}?v={loaded.manifest.version}-{token}"

    def action_handler(
        self, name: str, action_id: str
    ) -> tuple[Any, Callable[[ActionCall], Any]] | None:
        loaded = self._loaded.get(name)
        status = self._statuses.get(name)
        if loaded is None or status is None or status.state != "loaded" or loaded.ctx is None:
            return None
        ui = loaded.manifest.ui
        handler = loaded.ctx._actions.get(action_id)
        decl = ui.action(action_id) if ui is not None else None
        if handler is None or decl is None:
            return None
        return decl, handler

    def settings_actions(self, name: str) -> list[dict[str, Any]]:
        """The settings form's buttons: ``in_settings`` actions with a handler."""
        loaded = self._loaded.get(name)
        status = self._statuses.get(name)
        if loaded is None or status is None or status.state != "loaded" or loaded.ctx is None:
            return []
        ui = loaded.manifest.ui
        if ui is None:
            return []
        return [
            {
                "id": a.id,
                "label": a.label,
                "labels": dict(a.labels),
                "description": a.description,
                "requires_saved": a.requires_saved,
            }
            for a in ui.actions
            if a.in_settings and a.id in loaded.ctx._actions
        ]


# -- helpers ----------------------------------------------------------------------------

_PLACEHOLDER = re.compile(r"\$\{([^}]*)\}")


def check_requirement(requirement: str) -> str | None:
    """``None`` when the PEP 508 ``requirement`` is installed in this interpreter, else why not."""
    try:
        from importlib.metadata import PackageNotFoundError, version  # noqa: PLC0415

        from packaging.requirements import InvalidRequirement, Requirement  # noqa: PLC0415
    except ImportError:  # pragma: no cover - packaging is an app dependency
        return None
    try:
        req = Requirement(requirement)
    except InvalidRequirement as exc:
        return f"invalid requirement: {exc}"
    if req.marker is not None and not req.marker.evaluate():
        return None
    try:
        installed = version(req.name)
    except PackageNotFoundError:
        return "not installed"
    if req.specifier and not req.specifier.contains(installed, prereleases=True):
        return f"installed {installed} does not match {req.specifier}"
    return None


def _is_async_callable(fn: Any) -> bool:
    return inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(
        getattr(fn, "__call__", None)  # noqa: B004 - the method itself
    )


def _check_tool_schema(name: str, schema: Mapping[str, Any]) -> dict[str, Any]:
    where = f"register_chat_tool({name!r})"
    if not isinstance(schema, Mapping) or schema.get("type") != "function":
        raise ExtensionError(f'{where}: schema must be {{"type": "function", "function": {{...}}}}')
    fn = schema.get("function")
    if not isinstance(fn, Mapping) or fn.get("name") != name:
        raise ExtensionError(f"{where}: schema.function.name must be {name!r}")
    description = fn.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ExtensionError(f"{where}: schema.function.description must be a non-empty string")
    params = fn.get("parameters", {"type": "object", "properties": {}})
    if not isinstance(params, Mapping) or params.get("type") != "object":
        raise ExtensionError(f"{where}: schema.function.parameters must be a JSON schema object")
    out = {"type": "function", "function": {**dict(fn), "parameters": dict(params)}}
    try:
        json.dumps(out)
    except (TypeError, ValueError) as exc:
        raise ExtensionError(f"{where}: schema is not JSON-serialisable: {exc}") from exc
    return out


def _resolve_dynamic_mcp(
    extension: str, spec: Mapping[str, Any], *, where: str
) -> ResolvedMcpServer:
    if not isinstance(spec, Mapping):
        raise ExtensionError(f"{where}: each server must be a mapping")
    allowed = {
        "name",
        "transport",
        "command",
        "args",
        "env",
        "cwd",
        "url",
        "headers",
        "timeout_s",
        "secret_env",
    }
    unknown = sorted(set(spec) - allowed)
    if unknown:
        raise ExtensionError(f"{where}: unknown key(s) {', '.join(unknown)}")
    name = spec.get("name")
    if not isinstance(name, str) or len(name) > _MCP_NAME_MAX or not _MCP_NAME_RE.match(name):
        raise ExtensionError(f"{where}: name must match ^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
    transport = spec.get("transport", "stdio")
    if transport not in MCP_TRANSPORTS:
        raise ExtensionError(f"{where}: transport must be one of {sorted(MCP_TRANSPORTS)}")
    command, url = spec.get("command"), spec.get("url")
    args, env, headers = spec.get("args", ()), spec.get("env") or {}, spec.get("headers") or {}
    if transport == "stdio":
        if not isinstance(command, str) or not command.strip() or url is not None or headers:
            raise ExtensionError(f"{where}: stdio needs command (and no url / headers)")
    elif not isinstance(url, str) or not url.strip() or command is not None or args or env:
        raise ExtensionError(f"{where}: {transport} needs url (and no command / args / env)")
    timeout_s = spec.get("timeout_s", 30.0)
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not 0 < timeout_s <= _MCP_TIMEOUT_MAX
    ):
        raise ExtensionError(f"{where}: timeout_s must be in (0, 600]")
    if isinstance(args, (str, bytes)) or not all(isinstance(a, str) for a in args):
        raise ExtensionError(f"{where}: args must be a list of strings")
    if not isinstance(env, Mapping) or not isinstance(headers, Mapping):
        raise ExtensionError(f"{where}: env / headers must be mappings")
    env_map = {str(k): str(v) for k, v in env.items()}
    secret_env = spec.get("secret_env", ())
    if isinstance(secret_env, (str, bytes)):
        raise ExtensionError(f"{where}: secret_env must be a list of env keys")
    cwd = spec.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise ExtensionError(f"{where}: cwd must be a string")
    return ResolvedMcpServer(
        name=f"{extension}-{name}",
        extension=extension,
        transport=transport,
        command=command,
        args=tuple(args),
        env=env_map,
        cwd=cwd,
        url=url,
        headers={str(k): str(v) for k, v in headers.items()},
        timeout_s=float(timeout_s),
        secret_env_keys=tuple(k for k in secret_env if k in env_map),
    )


def _read_prompts(manifest: ExtensionManifest) -> tuple[PromptFragment, ...]:
    ext_root = manifest.root.resolve()
    out: list[PromptFragment] = []
    for index, decl in enumerate(manifest.prompts):
        where = f"x_appbuilder.prompts[{index}].file"
        text = decl.text
        if decl.file is not None:
            path = manifest.root / decl.file
            try:
                inside = path.resolve(strict=True).is_relative_to(ext_root)
            except OSError as exc:
                raise ExtensionError(f"{where} {decl.file!r} not found") from exc
            if not inside:
                raise ExtensionError(f"{where} resolves outside the extension")
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                raise ExtensionError(f"{where} cannot be read: {exc}") from exc
            if len(text) > PROMPT_MAX_CHARS:
                raise ExtensionError(f"{where} is longer than {PROMPT_MAX_CHARS} characters")
        assert text is not None
        text = text.strip()
        if text:
            out.append(PromptFragment(extension=manifest.name, when=decl.when, text=text))
    return tuple(out)


def _collect_skills(
    manifest: ExtensionManifest,
    *,
    edition: str,
    taken: frozenset[str],
    claimed: frozenset[str],
    warnings: list[str],
) -> ExtensionSkillRoot | None:
    """``<ext>/<skills_dir>/<id>/SKILL.md``; ``skills[]`` gives editions and default modes.

    A skill declared for other editions only is excluded; a skill id already used
    by an app skill or an earlier extension is refused.
    """
    ext_root = manifest.root.resolve()
    skills_root = manifest.root / manifest.skills_dir
    declared = {s.skill_id: s for s in manifest.skills}
    if not skills_root.is_dir():
        for skill_id in sorted(declared):
            warnings.append(f"skills[]: no skill {skill_id!r} in this extension")
        return None
    try:
        confined = skills_root.resolve(strict=True)
        children = sorted(skills_root.iterdir())
    except OSError as exc:
        warnings.append(f"could not list skills_dir {manifest.skills_dir!r}: {exc}")
        return None
    if not confined.is_relative_to(ext_root):
        warnings.append(
            f"skills_dir {manifest.skills_dir!r} resolves outside the extension; ignored"
        )
        return None
    excluded: list[Path] = []
    ids: list[str] = []
    present: set[str] = set()
    for child in filter(_is_skill_dir, children):
        present.add(child.name)
        decl = declared.get(child.name)
        try:
            inside = child.resolve(strict=True).is_relative_to(confined)
        except OSError:
            inside = False
        if not inside:
            warnings.append(f"skill {child.name!r} resolves outside skills_dir; ignored")
            excluded.append(child)
            continue
        if decl is not None and edition not in decl.editions:
            excluded.append(child)
            continue
        if child.name in taken or child.name in claimed:
            warnings.append(
                f"skill {child.name!r} refused: the id is already used by another skill"
            )
            excluded.append(child)
            continue
        ids.append(child.name)
    for skill_id in sorted(set(declared) - present):
        warnings.append(f"skills[]: no skill {skill_id!r} in this extension")
    return ExtensionSkillRoot(
        extension=manifest.name,
        path=skills_root,
        excluded=tuple(excluded),
        skill_ids=tuple(ids),
        default_modes={
            k: d.default_mode for k, d in declared.items() if d.default_mode is not None
        },
    )


def _is_skill_dir(path: Path) -> bool:
    return path.is_dir() and ((path / "SKILL.md").is_file() or (path / "skill.json").is_file())


def _hook(module: ModuleType | None, name: str) -> Callable[..., Any] | None:
    found = getattr(module, name, None) if module is not None else None
    return found if callable(found) else None


def _require_sync(hook: str, result: Any) -> Any:
    if not inspect.isawaitable(result):
        return result
    if inspect.iscoroutine(result):
        result.close()
    raise ExtensionError(
        f"{hook} must be a synchronous function "
        "(it returned an awaitable; MB treats this as contract.conflict)"
    )


def _check_tool_names(result: Any) -> None:
    """MB does ``tuple(wire_into_chat(...))``: ``None`` there disables the extension."""
    if isinstance(result, (tuple, list)) and all(isinstance(n, str) for n in result):
        return
    raise ExtensionError(
        "wire_into_chat must return the names of the tools it registered, as a tuple "
        f"(() when none); got {type(result).__name__} (ModelBuilder refuses it)"
    )


async def _as_coroutine(awaitable: Awaitable[Any]) -> Any:
    return await awaitable


def _await_blocking(
    awaitable: Awaitable[Any], loop: asyncio.AbstractEventLoop | None, timeout: float | None
) -> Any:
    """Wait for ``awaitable`` from a synchronous (worker-thread) caller.

    On the app loop when one is bound and we are not on it; otherwise on a private
    loop in a helper thread (tests, or a caller that is itself on a loop thread).
    """
    on_loop = False
    with contextlib.suppress(RuntimeError):
        on_loop = asyncio.get_running_loop() is loop
    if loop is not None and loop.is_running() and not on_loop:
        future = asyncio.run_coroutine_threadsafe(_as_coroutine(awaitable), loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise ExtensionError(f"timed out after {timeout:g}s") from None
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = asyncio.run(asyncio.wait_for(_as_coroutine(awaitable), timeout))
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    thread = threading.Thread(target=runner, name="qai-ext-hook", daemon=True)
    thread.start()
    thread.join(None if timeout is None else timeout + 1.0)
    if thread.is_alive():
        raise ExtensionError(f"timed out after {timeout:g}s")
    if "error" in box:
        if isinstance(box["error"], TimeoutError):
            raise ExtensionError(f"timed out after {timeout:g}s")
        raise box["error"]
    return box.get("value")


# -- package import -----------------------------------------------------------------------


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compile from source every time; never read or write cached bytecode.

    A cached ``.pyc`` is trusted when mtime (whole seconds) and size match, so a
    quick edit + reload could otherwise run the OLD code (``sys.pycache_prefix``
    may hold the cache outside the extension).
    """

    def get_code(self, fullname: str) -> Any:
        path = self.get_filename(fullname)
        return compile(self.get_data(path), path, "exec", dont_inherit=True)


class _ExtensionModuleFinder(importlib.abc.MetaPathFinder):
    """Load an active extension package (and its submodules) with :class:`_SourceOnlyLoader`."""

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        top = fullname.split(".", 1)[0]
        entry = _ACTIVE_PACKAGES.get(top)
        if entry is None:
            return None
        search = [entry] if fullname == top else path
        spec = importlib.machinery.PathFinder.find_spec(fullname, search)
        if spec is None or not isinstance(spec.loader, importlib.machinery.SourceFileLoader):
            return spec
        spec.loader = _SourceOnlyLoader(fullname, spec.loader.path)
        return spec


#: Package name -> its ``python/`` directory, for the finder.
_ACTIVE_PACKAGES: dict[str, str] = {}
if not any(isinstance(f, _ExtensionModuleFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _ExtensionModuleFinder())


def _import_package(manifest: ExtensionManifest) -> tuple[ModuleType, str]:
    """Put ``<ext>/python`` on ``sys.path`` and import ``python_package`` (MB way)."""
    package = manifest.python_package
    assert package is not None
    entry = str((manifest.root / PYTHON_DIRNAME).resolve(strict=True))
    if package in sys.modules or package in _ACTIVE_PACKAGES:
        raise ExtensionError(f"module {package!r} is already imported")
    _ACTIVE_PACKAGES[package] = entry
    if entry in sys.path:
        sys.path.remove(entry)
    sys.path.insert(0, entry)
    importlib.invalidate_caches()
    try:
        module = importlib.import_module(package)
        module_file = getattr(module, "__file__", None)
        if module_file is not None and Path(module_file).resolve().parent != Path(entry) / package:
            raise ExtensionError(  # noqa: TRY301
                f"{package!r} resolved to {module_file}, expected under {entry}"
            )
    except BaseException:
        _forget_package(package, entry)
        raise
    return module, entry


def _forget_package(package: str, entry: str | None) -> None:
    prefix = package + "."
    for name in [m for m in sys.modules if m == package or m.startswith(prefix)]:
        sys.modules.pop(name, None)
    _ACTIVE_PACKAGES.pop(package, None)
    if entry is not None:
        while entry in sys.path:
            sys.path.remove(entry)
    importlib.invalidate_caches()


# -- misc -------------------------------------------------------------------------------


def _remove_tree(path: Path, *, attempts: int = 20) -> None:
    """Delete ``path`` (a link is unlinked, its target left alone); retries on Windows locks."""
    for attempt in range(attempts):
        try:
            if path.is_symlink() or _is_junction(path):
                os.unlink(path) if path.is_symlink() else os.rmdir(path)
            elif path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.25)
        else:
            return


def _is_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", None)
    return bool(is_junction and is_junction(path))


def discover_extension_dirs(scan_root: Path) -> list[Path]:
    """Immediate sub-directories of ``scan_root`` (``_`` / ``.`` prefixed skipped), sorted."""
    if not scan_root.is_dir():
        return []
    return [
        entry
        for entry in sorted(scan_root.iterdir(), key=lambda p: p.name)
        if entry.is_dir() and not entry.name.startswith((".", "_"))
    ]


def _field_wire(f: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "key": f.key,
        "type": f.type,
        "label": f.label,
        "labels": dict(f.labels),
        "required": f.required,
        "placeholder": f.placeholder,
    }
    if f.options:
        item["options"] = [
            {"value": o.value, "label": o.label, "labels": dict(o.labels)} for o in f.options
        ]
    if f.type == "number":
        item["min"], item["max"] = f.min, f.max
    if f.type != "secret" and f.has_default:
        item["default"] = f.default
    return item


async def run_action(
    decl: Any,
    handler: Callable[[ActionCall], Any],
    *,
    conversation_id: str = "",
    tab_id: str = "",
    lang: str = "",
    arg: str = "",
) -> ActionResult:
    """Call ``handler``; its own exception propagates."""
    call = ActionCall(
        action_id=decl.id,
        conversation_id=conversation_id,
        tab_id=tab_id,
        lang=lang,
        arg=str(arg or "").strip(),
    )
    result = await call_handler(handler, call)
    if result is None:
        return ActionResult()
    if isinstance(result, str):
        return ActionResult(message=result)
    if isinstance(result, ActionResult):
        return result
    raise ExtensionError(
        f"action {decl.id!r} returned {type(result).__name__}; return ActionResult, str or None"
    )


async def call_handler(handler: Callable[[Any], Any], arg: Any) -> Any:
    """Run an extension handler: async on the loop, sync in a worker thread."""
    result = handler(arg) if _is_async_callable(handler) else await asyncio.to_thread(handler, arg)
    if inspect.isawaitable(result):
        result = await result
    return result


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


def _log_status(status: ExtensionStatus) -> None:
    if status.state == "loaded":
        logger.info(
            "user_extensions.loaded extension=%s version=%s tools=%s skills=%s",
            status.name,
            status.version,
            ",".join(status.tools) or "-",
            ",".join(status.skills) or "-",
        )
    else:
        logger.warning("user_extensions.failed extension=%s error=%s", status.name, status.error)
    for warning in status.warnings:
        logger.warning("user_extensions.warning extension=%s %s", status.name, warning)
