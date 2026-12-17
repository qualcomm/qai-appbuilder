# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``mcp_manage`` called WITHOUT ``action`` but WITH other arguments: an error, never a silent 'status'.

Real incident (45-turn session installing the Qraft MCP): the model sent
``mcp_manage(name="dragonwing-windows", wheel_path="...whl", args=[])`` -- it meant ``install_wheel``
but forgot ``action``. The tool treated it as ``status`` and answered with an ordinary-looking
server list, so the model concluded the install "did not register", retried the identical call,
and went on to hand-edit config files and ``uv pip install`` into the app's own venv.

Rule now: a bare ``mcp_manage()`` is still the harmless status query; a call that carries
arguments but no action does NOTHING and says so, naming the action it was probably meant for.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters.mcp_manage_tool import MCP_MANAGE_TOOL_SCHEMA, McpManageToolHandler
from qai.chat.adapters.mcp_wheel_installer import WheelInstallResult
from qai.chat.application.ports import McpServerStatus
from qai.chat.domain.mcp_server import McpServerConfig


class _FakeRegistry:
    """Just enough of ``McpServerRegistryPort`` for the handler (own copy: ``tests`` is not a package)."""

    def __init__(self, *, gate: bool = False) -> None:
        self.gate = gate
        self.servers: dict[str, McpServerConfig] = {}
        self.calls: list[tuple[str, Any]] = []

    def global_enabled(self) -> bool:
        return self.gate

    async def set_global_enabled(self, enabled: bool) -> None:
        self.calls.append(("set_global_enabled", enabled))
        self.gate = enabled

    def _status(self, name: str) -> McpServerStatus:
        up = self.gate
        return McpServerStatus(
            config=self.servers[name], connected=up, tool_count=2 if up else 0,
            tool_names=(f"{name}__a",) if up else (), error="",
        )

    async def list_servers(self) -> tuple[McpServerStatus, ...]:
        return tuple(self._status(n) for n in self.servers)

    async def add_server(self, config: McpServerConfig) -> McpServerStatus:
        self.calls.append(("add_server", config))
        self.servers[config.name] = config
        return self._status(config.name)

    async def remove_server(self, name: str) -> bool:
        self.calls.append(("remove_server", name))
        return self.servers.pop(name, None) is not None

    async def test_server(self, name: str) -> McpServerStatus:
        self.calls.append(("test_server", name))
        return self._status(name)

    async def set_enabled(self, name: str, enabled: bool) -> McpServerStatus:
        self.calls.append(("set_enabled", (name, enabled)))
        return self._status(name)


def _ok_install() -> Any:
    async def fn(wheel_path: str, **kw: Any) -> WheelInstallResult:
        fn.calls += 1  # type: ignore[attr-defined]
        return WheelInstallResult(
            ok=True, dist_name="demo_mcp", version="0.1.1", venv_dir="V",
            command="V/Scripts/demo-server.exe", args=(), console_scripts=("demo-server",),
        )

    fn.calls = 0  # type: ignore[attr-defined]
    return fn


def _run(handler: McpManageToolHandler, **arguments: Any) -> str:
    return asyncio.run(handler.execute(SimpleNamespace(arguments=arguments)))  # type: ignore[arg-type]


def _Install() -> Any:
    """An install_fn that counts how many times anything was actually installed."""
    return _ok_install()


def _handler(reg: Any = None, install: Any = None) -> McpManageToolHandler:
    return McpManageToolHandler(registry=reg, data_dir=Path("D"), install_fn=install)


# ── the incident ────────────────────────────────────────────────────────────


def test_the_real_incident_wheel_path_without_action_is_an_error_not_status() -> None:
    reg, inst = _FakeRegistry(), _Install()
    out = _run(
        _handler(reg, inst),
        name="dragonwing-windows",
        wheel_path="C:/WoS_AI/mcp_temp/dragonwing/dragonwing_windows_mcp-1.0-py3-none-any.whl",
        args=[],
    )
    assert out.startswith("[mcp_manage] NOTHING WAS DONE")
    assert 'action="install_wheel"' in out and "wheel_path" in out
    assert "MCP master switch" not in out, "must not look like a status listing"
    assert inst.calls == 0 and not reg.servers, "nothing may be installed or registered"


def test_the_second_incident_call_with_timeout_is_the_same() -> None:
    out = _run(_handler(_FakeRegistry(), _Install()), name="d", wheel_path="w.whl", args=[], timeout_s=600)
    assert "NOTHING WAS DONE" in out and 'action="install_wheel"' in out


# ── the suggestion names the right action, but is never executed ────────────


@pytest.mark.parametrize(
    "arguments, expected",
    [
        ({"name": "s", "wheel_path": "w.whl"}, "install_wheel"),
        ({"name": "s", "command": "C:/x/server.exe", "args": ["serve"]}, "add"),
        ({"name": "s", "url": "http://x/mcp", "transport": "http"}, "add"),
        ({"enabled": True}, "set_global_enabled"),
        ({"enabled": False}, "set_global_enabled"),  # False is a real value, not "empty"
        ({"name": "s"}, "test"),
    ],
)
def test_suggested_action_matches_the_arguments(arguments: dict[str, Any], expected: str) -> None:
    out = _run(_handler(_FakeRegistry(), _Install()), **arguments)
    assert "NOTHING WAS DONE" in out and f'action="{expected}"' in out


def test_a_guess_is_never_executed_so_the_ask_the_user_rule_is_not_bypassed() -> None:
    """install_wheel / add / set_global_enabled change the machine; the skill asks the user first."""
    reg, inst = _FakeRegistry(gate=False), _Install()
    h = _handler(reg, inst)
    _run(h, name="s", wheel_path="w.whl")
    _run(h, name="s", command="c")
    _run(h, enabled=True)
    assert inst.calls == 0 and not reg.servers
    assert reg.global_enabled() is False, "the master switch must not have been flipped"


# ── what must keep working exactly as before ────────────────────────────────


def test_a_completely_bare_call_is_still_status() -> None:
    out = _run(_handler(_FakeRegistry(gate=False)))
    assert "OFF" in out and "No MCP servers" in out and "NOTHING WAS DONE" not in out


@pytest.mark.parametrize("empty", [{}, {"name": ""}, {"args": []}, {"env": {}}, {"name": None}, {"name": "", "args": []}])
def test_empty_or_null_arguments_count_as_no_arguments(empty: dict[str, Any]) -> None:
    out = _run(_handler(_FakeRegistry(gate=False)), **empty)
    assert "NOTHING WAS DONE" not in out and "MCP master switch" in out


def test_an_explicit_action_is_untouched() -> None:
    reg = _FakeRegistry()
    assert "MCP master switch" in _run(_handler(reg), action="status")
    out = _run(_handler(reg, _ok_install()), action="install_wheel", name="demo", wheel_path="w.whl")
    assert "NOTHING WAS DONE" not in out and "demo" in out


def test_explicit_status_with_extra_arguments_still_works() -> None:
    assert "MCP master switch" in _run(_handler(_FakeRegistry()), action="status", name="whatever")


def test_a_blank_action_string_counts_as_missing() -> None:
    out = _run(_handler(_FakeRegistry(), _Install()), action="", name="s", wheel_path="w.whl")
    assert "NOTHING WAS DONE" in out
    assert "MCP master switch" in _run(_handler(_FakeRegistry()), action="")


def test_unknown_action_message_is_unchanged() -> None:
    out = _run(_handler(_FakeRegistry()), action="explode", name="s")
    assert "unknown action" in out and "NOTHING WAS DONE" not in out


def test_no_registry_still_degrades_gracefully() -> None:
    assert "not available" in _run(_handler(None), name="s", wheel_path="w.whl")


# ── the model-facing schema no longer promises a silent default ─────────────


def test_schema_no_longer_says_it_defaults_to_status() -> None:
    desc = MCP_MANAGE_TOOL_SCHEMA["function"]["parameters"]["properties"]["action"]["description"]
    assert "Defaults to 'status'" not in desc
    assert "REQUIRED" in desc and "NO arguments" in desc


def test_error_text_lists_the_valid_actions() -> None:
    out = _run(_handler(_FakeRegistry(), _Install()), name="s", wheel_path="w.whl")
    for a in ("status", "install_wheel", "add", "test", "enable", "disable", "remove", "set_global_enabled"):
        assert a in out
