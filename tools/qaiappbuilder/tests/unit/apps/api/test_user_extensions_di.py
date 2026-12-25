# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""User extensions wired into the REAL chat tool registry (stage 1 vertical slice).

Covers: an extension under ``<data>/extensions`` becomes an advertised,
dispatchable chat tool; a built-in name always wins; the tool joins its
declared persona group; the tool reaches ``compose_advertised_tools``
like any built-in; the explore sub-agent never sees it.
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

import apps.api._user_extensions_di as di
from apps.api._user_extensions_di import extension_skill_roots, wire_user_extensions_into_chat
from qai.chat.adapters import RegistryBackedToolInvocation
from qai.chat.application.ports import ToolInvocationRequest
from qai.chat.application.use_cases.tool_advertise import compose_advertised_tools
from qai.chat.domain import tool_groups
from qai.chat.domain.agent_profile import EXPLORE
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.persistence.secrets import NullSecretStore
from qai.platform.skills import SkillDiscovery

_CODE = """
def wire_into_chat(ctx, services):
    prefix = ctx.config.get("prefix", "?")

    async def _echo(request):
        return prefix + ":" + request.arguments.get("text", "")

    for name in ("demo_echo", "demo_run"):
        ctx.register_chat_tool(
            name,
            _echo,
            schema={
                "type": "function",
                "function": {
                    "name": name,
                    "description": "demo",
                    "parameters": {"type": "object", "properties": {"text": {"type": "string"}}},
                },
            },
        )
    return ()
"""

_PKG = "qai_ext_demo_ext"
#: Indirection so the fixture can unload every manager a test creates.
_WIRE = [wire_user_extensions_into_chat]


def wire_user_extensions_into_chat(**kwargs):  # tracked wrapper
    return _WIRE[0](**kwargs)


def _schema(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "description": "b", "parameters": {}}}


@pytest.fixture
def data_root(tmp_path: Path):
    ext = tmp_path / "extension" / "installed" / "demo-ext"
    ext.mkdir(parents=True)
    (ext / "extension.json").write_text(
        json.dumps(
            {
                "name": "demo-ext",
                "version": "0.1.0",
                "api_version": 2,
                "description": {"en": "demo"},
                "python_package": _PKG,
                "contributes": {
                    "tools": [
                        {"name": "demo_echo", "group": "read", "result_category": "query"},
                        {"name": "demo_run", "group": "command", "result_category": "command"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (ext / "python" / _PKG).mkdir(parents=True)
    (ext / "python" / _PKG / "__init__.py").write_text(textwrap.dedent(_CODE), encoding="utf-8")
    (ext / "config.toml").write_text('prefix = "demo"\n', encoding="utf-8")
    snapshot = {k: set(v) for k, v in tool_groups.TOOL_GROUP_MEMBERS.items()}
    managers: list = []
    real_wire = di.wire_user_extensions_into_chat

    def _tracking(**kwargs):
        manager = real_wire(**kwargs)
        if manager is not None:
            managers.append(manager)
        return manager

    _WIRE[0] = _tracking
    yield tmp_path
    _WIRE[0] = real_wire
    for manager in managers:
        manager.unload_all()
    tool_groups.TOOL_GROUP_MEMBERS.clear()
    tool_groups.TOOL_GROUP_MEMBERS.update(snapshot)
    sys.modules.pop(_PKG, None)


@pytest.fixture
def wired(data_root: Path):
    tools = RegistryBackedToolInvocation()
    builtin_read = object()

    async def _builtin_read(_request):
        return builtin_read

    tools.register("read", _builtin_read, schema=_schema("read"))
    chat = SimpleNamespace(tools=tools)
    container = SimpleNamespace(data_paths=SimpleNamespace(root=data_root), user_extensions=None)
    host = wire_user_extensions_into_chat(chat=chat, container=container)
    return SimpleNamespace(tools=tools, host=host, container=container, builtin_read=builtin_read)


def _request(tool: str, **arguments) -> ToolInvocationRequest:
    return ToolInvocationRequest(
        tab_id=TabId("tab-1"),
        conversation_id=ConversationId("conv-1"),
        tool_name=tool,
        arguments=arguments,
    )


async def test_extension_tool_is_dispatchable(wired) -> None:
    result = await wired.tools.invoke(_request("demo_echo", text="hello"))
    assert result.ok is True
    assert result.result == "demo:hello"


def test_extension_tool_is_advertised(wired) -> None:
    names = {s["function"]["name"] for s in wired.tools.schemas()}
    assert {"demo_echo", "demo_run", "read"} <= names


async def test_builtin_name_wins(data_root: Path) -> None:
    """Declaring a built-in tool name fails the extension (MB: contract conflict)."""
    ext = data_root / "extension" / "installed" / "demo-ext"
    doc = json.loads((ext / "extension.json").read_text(encoding="utf-8"))
    doc["contributes"]["tools"].append({"name": "read", "group": "read", "result_category": "read"})
    (ext / "extension.json").write_text(json.dumps(doc), encoding="utf-8")
    init = ext / "python" / _PKG / "__init__.py"
    init.write_text(
        init.read_text(encoding="utf-8").replace(
            '("demo_echo", "demo_run")', '("demo_echo", "demo_run", "read")'
        ),
        encoding="utf-8",
    )
    tools = RegistryBackedToolInvocation()
    builtin_read = object()

    async def _builtin_read(_request):
        return builtin_read

    tools.register("read", _builtin_read, schema=_schema("read"))
    container = SimpleNamespace(data_paths=SimpleNamespace(root=data_root), user_extensions=None)
    manager = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    (status,) = manager.statuses
    assert status.state == "failed" and "read" in status.error
    assert "demo_echo" not in tools.registered_tools
    result = await tools.invoke(_request("read"))
    assert result.result is builtin_read


def test_host_stashed_on_container(wired) -> None:
    assert wired.container.user_extensions is wired.host
    assert wired.host.statuses[0].state == "loaded", wired.host.statuses[0].error


def test_tool_joins_declared_persona_group(wired) -> None:
    assert "demo_echo" in tool_groups.TOOL_GROUP_MEMBERS["read"]
    assert "demo_run" in tool_groups.TOOL_GROUP_MEMBERS["command"]
    disabled = tool_groups.groups_to_disabled_tools(["read"])
    assert "demo_run" in disabled
    assert "demo_echo" not in disabled


def test_main_agent_advertises_extension_tools(wired) -> None:
    advertised = compose_advertised_tools(
        wired.tools.schemas(),
        tool_mode=None,
        is_local=False,
        excluded=frozenset(),
        inject_agent=False,
        agent_schema_factory=None,
    )
    names = {s["function"]["name"] for s in advertised}
    assert {"demo_echo", "demo_run"} <= names


def test_session_disabled_tools_drop_extension_tool(wired) -> None:
    advertised = compose_advertised_tools(
        wired.tools.schemas(),
        tool_mode=None,
        is_local=False,
        excluded=frozenset(),
        inject_agent=False,
        agent_schema_factory=None,
        disabled_tools=frozenset({"demo_run"}),
    )
    names = {s["function"]["name"] for s in advertised}
    assert "demo_run" not in names
    assert "demo_echo" in names


def test_explore_subagent_never_sees_extension_tools(wired) -> None:
    advertised = compose_advertised_tools(
        wired.tools.schemas(),
        tool_mode=None,
        is_local=False,
        excluded=frozenset(),
        inject_agent=False,
        agent_schema_factory=None,
        profile=EXPLORE,
    )
    names = {s["function"]["name"] for s in advertised}
    assert not names & {"demo_echo", "demo_run"}
    assert "read" in names


def test_no_extensions_dir_is_a_noop(tmp_path: Path) -> None:
    tools = RegistryBackedToolInvocation()
    container = SimpleNamespace(data_paths=SimpleNamespace(root=tmp_path), user_extensions=None)
    host = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    assert host is not None
    assert host.statuses == ()
    assert tools.registered_tools == ()


async def test_app_services_reach_the_context(data_root: Path) -> None:
    """The secret store and the live proxy / TLS settings come from the container."""
    (data_root / "extension" / "installed" / "demo-ext" / "python" / _PKG / "__init__.py").write_text(
        textwrap.dedent(
            """
            def wire_into_chat(ctx, services):
                async def _probe(request):
                    ctx.secret_store().set("k", "v")
                    secret = ctx.secret_store().get("k")
                    return (ctx.proxy_url(), ctx.ssl_verify, secret, str(ctx.data_root))
                async def _run(request):
                    return None
                ctx.register_chat_tool("demo_echo", _probe)
                ctx.register_chat_tool("demo_run", _run)
                return ()
            """
        ),
        encoding="utf-8",
    )
    store = NullSecretStore()
    settings = SimpleNamespace(
        tools=SimpleNamespace(global_proxy="http://proxy:8080"), ssl_verify=False
    )
    container = SimpleNamespace(
        data_paths=SimpleNamespace(root=data_root),
        user_extensions=None,
        secret_store=store,
        settings=settings,
    )
    tools = RegistryBackedToolInvocation()
    host = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    assert host is not None and host.statuses[0].state == "loaded", host.statuses[0].error
    result = await tools.invoke(_request("demo_echo"))
    proxy, ssl, secret, data_dir = result.result
    assert proxy == "http://proxy:8080"
    assert ssl is False
    assert secret == "v" and store.get("ext.demo-ext", "k") == "v"
    assert Path(data_dir) == data_root


def test_a_policy_failure_fails_that_extension_and_leaves_no_tool(
    data_root: Path, monkeypatch
) -> None:
    """If the permission group cannot be joined, the tool must not be registered at all."""

    def _boom(*_args):
        raise RuntimeError("policy failed")

    monkeypatch.setattr(di, "add_group_members", _boom)
    tools = RegistryBackedToolInvocation()
    container = SimpleNamespace(data_paths=SimpleNamespace(root=data_root), user_extensions=None)
    manager = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    assert manager is not None
    (status,) = manager.statuses
    assert status.state == "failed" and "policy failed" in status.error
    assert tools.registered_tools == ()


def test_skill_added_after_load_is_not_discovered(data_root: Path) -> None:
    """Only the skills vetted at load reach the scan (allow-list)."""
    skills = data_root / "extension" / "installed" / "demo-ext" / "skills"
    for sid in ("vetted",):
        (skills / sid).mkdir(parents=True)
        (skills / sid / "SKILL.md").write_text(
            f"---\nname: {sid}\ndescription: d\n---\n", encoding="utf-8"
        )
    tools = RegistryBackedToolInvocation()
    container = SimpleNamespace(data_paths=SimpleNamespace(root=data_root), user_extensions=None)
    wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    (skills / "late").mkdir()
    (skills / "late" / "SKILL.md").write_text(
        "---\nname: late\ndescription: d\n---\n", encoding="utf-8"
    )
    disc = SkillDiscovery([], contributed_roots=lambda: extension_skill_roots(container))
    assert {s.skill_id for s in disc.scan()} == {"vetted"}


def test_non_registry_tools_port_is_skipped(tmp_path: Path) -> None:
    container = SimpleNamespace(data_paths=SimpleNamespace(root=tmp_path), user_extensions=None)
    chat = SimpleNamespace(tools=object())
    assert wire_user_extensions_into_chat(chat=chat, container=container) is None
    assert container.user_extensions is None
