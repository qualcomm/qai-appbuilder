# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Handler + schema for the ``extension_manage`` tool (agent self-service extension management).

Same operations as the Extensions page:

* ``list``    -- every known extension with its state.
* ``stage``   -- copy a local folder / ``.zip`` into a staging area and validate its manifest.
  Nothing is executed. Returns the capability summary and a ``token``.
* ``commit``  -- move the staged copy into place and load it (this is when its code can run).
* ``discard`` -- throw a staged copy away.
* ``enable`` / ``disable`` -- switch an extension on / off (persisted).
* ``remove``  -- uninstall. Only extensions the user added; built-in ones are refused.

An extension can run backend Python and in-page JavaScript, so committing and removing are the
user's decision -- the ``install-extension`` skill makes the agent ask first.

* Main-agent only (see ``tool_advertise.SUB_AGENT_EXCLUDED_TOOLS``).
* Not FileGuard-gated, like the page's endpoints.
* Failures come back as short diagnostic text, never as an exception.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from qai.platform.logging import get_logger

__all__ = ["EXTENSION_MANAGE_TOOL_SCHEMA", "ExtensionManageToolHandler"]

_log = get_logger(__name__)

_ACTIONS = ("list", "stage", "commit", "discard", "enable", "disable", "remove")

EXTENSION_MANAGE_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "extension_manage",
        "description": (
            "Install and manage app extensions, like the Extensions page. "
            "Install is two steps: action='stage' copies and validates a user-supplied folder or "
            ".zip WITHOUT running anything and returns what it would add (code it runs, tools, "
            "skills, MCP servers) plus a token; show that to the user and ask (question tool), "
            "and only after they agree call action='commit' with the token ('discard' drops it). "
            "Also: 'list' (all extensions and state), 'enable' / 'disable' (by name), 'remove' "
            "(uninstall by name; user-added extensions only, built-in ones are refused; ask the "
            "user first). Do not copy, unzip or delete files in the extensions folder yourself."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": list(_ACTIONS),
                    "description": "list | stage | commit | discard | enable | disable | remove.",
                },
                "source": {
                    "type": "string",
                    "description": (
                        "action=stage only: absolute path of the extension folder or .zip, "
                        "exactly as the user gave it (no extra quotes or escaping)."
                    ),
                },
                "token": {
                    "type": "string",
                    "description": "action=commit / discard: the token returned by stage.",
                },
                "name": {
                    "type": "string",
                    "description": "action=enable / disable / remove: the extension name (see list).",
                },
                "replace": {
                    "type": "boolean",
                    "description": (
                        "action=commit only. Set true ONLY to upgrade an extension that is "
                        "already installed (stage reports replaces=true), after the user "
                        "agreed. Default false."
                    ),
                },
                "purge_data": {
                    "type": "boolean",
                    "description": (
                        "action=remove only. Also delete the extension's data, settings and "
                        "secrets. Default false (they are kept). Set true only if the user asked."
                    ),
                },
            },
            "required": ["action"],
        },
    },
}


def _bool_arg(args: dict[str, Any], key: str) -> bool | None:
    """The boolean at ``key`` (default False); ``None`` when present but not a boolean."""
    value = args.get(key, False)
    return value if isinstance(value, bool) else None


class ExtensionManageToolHandler:
    """Handler for the ``extension_manage`` tool.

    ``manager_provider`` returns the live ``UserExtensionManager`` (or ``None`` when extensions
    are unavailable); resolved per call because the manager is wired after the chat container.
    """

    __slots__ = ("_provider",)

    def __init__(self, *, manager_provider: Callable[[], Any | None]) -> None:
        self._provider = manager_provider

    async def execute(self, request: Any) -> str:
        args = request.arguments if isinstance(request.arguments, dict) else {}
        action = args.get("action")
        if action not in _ACTIONS:
            return f"[extension_manage] 'action' must be one of: {', '.join(_ACTIONS)}."
        manager = self._provider()
        if manager is None:
            return "[extension_manage] extensions are not available in this build."
        loop = asyncio.get_running_loop()
        try:
            if action == "list":
                return _format_list(manager.statuses)
            if action == "stage":
                source = args.get("source")
                if not isinstance(source, str) or not source.strip():
                    return "[extension_manage] stage needs 'source' (absolute path of a folder or .zip)."
                summary = await loop.run_in_executor(None, _stage, manager, source)
                return _format_stage(summary)
            if action in ("commit", "discard"):
                token = args.get("token")
                if not isinstance(token, str) or not token.strip():
                    return f"[extension_manage] {action} needs 'token' (from stage)."
                token = token.strip()
                if action == "discard":
                    ok = await loop.run_in_executor(None, manager.discard_staged, token)
                    return "Discarded the staged extension." if ok else "No such staged extension (already gone)."
                replace = _bool_arg(args, "replace")
                if replace is None:
                    return "[extension_manage] 'replace' must be true or false."
                status = await loop.run_in_executor(
                    None, lambda: manager.install(token, replace=replace)
                )
                await manager.sync_runtime()
                return _format_commit(status)
            # enable / disable / remove: by name
            name = args.get("name")
            if not isinstance(name, str) or not name.strip():
                return f"[extension_manage] {action} needs 'name' (see action=list)."
            name = name.strip()
            if action == "remove":
                return await self._remove(manager, loop, name, args)
            enabled = action == "enable"
            status = await loop.run_in_executor(None, manager.set_enabled, name, enabled)
            await manager.sync_runtime()
            return (
                f"{'Enabled' if enabled else 'Disabled'} extension '{status.name}': "
                f"state={status.state}." + (f" Load error: {status.error}" if status.error else "")
            )
        except Exception as exc:  # noqa: BLE001 -- tool contract: text, never raise
            return _format_error(action, exc)

    @staticmethod
    async def _remove(manager: Any, loop: asyncio.AbstractEventLoop, name: str, args: dict[str, Any]) -> str:
        purge = _bool_arg(args, "purge_data")
        if purge is None:
            return "[extension_manage] 'purge_data' must be true or false."
        # Same order as the page's DELETE route: refuse built-ins before stopping anything,
        # stop MCP server processes before the directory goes away.
        if manager.host.is_builtin(name):
            return (
                f"[extension_manage] remove REFUSED: '{name}' ships with the app. "
                "Built-in extensions can be disabled, not removed."
            )
        await loop.run_in_executor(None, manager.unload, name)
        await loop.run_in_executor(None, lambda: manager.remove(name, purge_data=purge))
        await manager.sync_runtime()
        return f"Removed extension '{name}'." + (
            " Its data, settings and secrets were deleted." if purge else " Its data and settings were kept."
        )


def _stage(manager: Any, source: str) -> dict[str, Any]:
    path = Path(source.strip().strip('"').strip("'")).expanduser()
    if path.is_dir():
        return manager.stage_folder(path)  # type: ignore[no-any-return]
    if path.is_file():
        return manager.stage_zip(path)  # type: ignore[no-any-return]
    from qai.platform.user_extensions import InstallError

    raise InstallError("extensions.not_found_path", f"{path} does not exist")


def _format_list(statuses: Any) -> str:
    rows = [
        f"- {s.name} v{s.version} | state={s.state} | {'built-in' if s.builtin else 'user-added'}"
        + (f" | error: {s.error}" if s.error else "")
        for s in statuses
    ]
    if not rows:
        return "No extensions are installed."
    return "Extensions:\n" + "\n".join(rows)


def _format_stage(s: dict[str, Any]) -> str:
    lines = [
        f"Staged extension '{s['name']}' v{s['version']} ({s['files']} files, "
        f"{s['bytes'] / 1024:.0f} KB). NOT installed yet. token={s['token']}",
        f"Description: {s.get('description') or '(none)'}",
    ]
    if s.get("runs_code"):
        lines.append("RUNS BACKEND PYTHON CODE in the app process once installed.")
    if s.get("runs_frontend_code"):
        lines.append("RUNS JAVASCRIPT inside the app's own page (same origin/session).")
    if s.get("requires_python"):
        lines.append("Needs Python packages: " + ", ".join(s["requires_python"]))
    if s.get("tools"):
        lines.append("Tools: " + ", ".join(t["name"] for t in s["tools"]))
    if s.get("skills"):
        lines.append("Skills: " + ", ".join(s["skills"]))
    if s.get("mcp_servers"):
        lines.append(
            "MCP servers: "
            + ", ".join(f"{m['name']} ({m['transport']}: {m.get('command') or m.get('url') or ''})" for m in s["mcp_servers"])
        )
    if s.get("dynamic_mcp_servers"):
        lines.append("Its code may start more MCP servers at run time.")
    if s.get("settings"):
        lines.append("Settings: " + ", ".join(x["key"] for x in s["settings"]))
    if s.get("replaces"):
        lines.append(
            f"It REPLACES an installed copy (installed version: {s.get('installed_version') or 'unreadable'}); "
            "commit needs replace=true, and only after the user agrees. Data and settings are kept."
        )
    lines.extend(f"warning: {w}" for w in s.get("warnings", ()))
    lines.append("Next: show this to the user and ask; call commit with the token only if they agree, else discard.")
    return "\n".join(lines)


def _format_commit(status: Any) -> str:
    lines = [f"Installed extension '{status.name}' v{status.version}: state={status.state}."]
    if status.error:
        lines.append(f"Load error: {status.error}")
    if status.tools:
        lines.append("Tools: " + ", ".join(status.tools))
    if status.skills:
        lines.append("Skills: " + ", ".join(status.skills))
    if status.mcp_servers:
        lines.append("MCP servers: " + ", ".join(status.mcp_servers))
    lines.extend(f"warning: {w}" for w in status.warnings)
    lines.append("New tools/skills are available from the NEXT model turn -- tell the user.")
    return "\n".join(lines)


def _format_error(action: str, exc: Exception) -> str:
    from qai.platform.user_extensions import (
        BuiltinExtensionError,
        InstallError,
        ManifestError,
        UnknownExtensionError,
    )

    if isinstance(exc, InstallError):
        hint = ""
        if exc.code == "extensions.exists":
            hint = " It is already installed: ask the user, then commit with replace=true."
        return f"[extension_manage] {action} FAILED ({exc.code}): {exc}.{hint} Nothing was changed."
    if isinstance(exc, ManifestError):
        return f"[extension_manage] {action} FAILED (invalid manifest): {exc}"
    if isinstance(exc, BuiltinExtensionError):
        return f"[extension_manage] {action} FAILED: '{exc}' ships with the app; it cannot be replaced or removed."
    if isinstance(exc, UnknownExtensionError):
        return f"[extension_manage] {action} FAILED: unknown extension {exc} (see action=list)."
    _log.warning("chat.extension_manage.failed", error=str(exc))
    return f"[extension_manage] {action} failed unexpectedly: {type(exc).__name__}: {exc}"
