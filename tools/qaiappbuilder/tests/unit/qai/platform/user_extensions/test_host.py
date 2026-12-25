# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The host: MB lifecycle (BUILD -> WIRE -> STARTUP -> RUNTIME -> SHUTDOWN) and ``ctx``."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qai.platform.user_extensions import (
    HOST_NAME,
    ExtensionPhase,
    ExtensionPhaseError,
    UnsupportedMemberError,
)

from .conftest import echo_code, tool_decl

pytestmark = pytest.mark.unit

_TRACE = """
EVENTS = []
"""


def _events(name: str = "demo-ext") -> list[Any]:
    return sys.modules["qai_ext_" + name.replace("-", "_")].EVENTS


def _req(**arguments: Any) -> SimpleNamespace:
    return SimpleNamespace(arguments=arguments, conversation_id="c", tab_id="t", tool_name="x")


# -- lifecycle ------------------------------------------------------------------


def test_hooks_run_in_order_with_services(make_ext, make_host) -> None:
    make_ext(
        code=_TRACE
        + """
def build_services(ctx):
    EVENTS.append(("build", ctx._phase.value))
    return {"svc": 1}
def wire_into_chat(ctx, services):
    EVENTS.append(("wire", ctx._phase.value, services))
    return ()
async def on_startup(ctx, *, is_primary):
    EVENTS.append(("startup", ctx._phase.value, is_primary))
def on_shutdown(ctx):
    EVENTS.append(("shutdown", ctx._phase.value))
"""
    )
    host = make_host()
    (status,) = host.load_all()
    assert status.state == "loaded", status.error
    events = _events()
    host.start(None)
    host.unload("demo-ext")
    assert events == [
        ("build", "build"),
        ("wire", "wire", {"svc": 1}),
        ("startup", "startup", True),
        ("shutdown", "shutdown"),
    ]
    assert "qai_ext_demo_ext" not in sys.modules


def test_on_shutdown_skipped_when_never_started(make_ext, make_host) -> None:
    make_ext(code=_TRACE + "def on_shutdown(ctx):\n    EVENTS.append('down')\n")
    host = make_host()
    host.load_all()
    events = _events()
    host.unload("demo-ext")
    assert events == []


def test_loaded_after_start_starts_at_once(make_ext, make_host) -> None:
    host = make_host()
    host.start(None)
    make_ext(code=_TRACE + "def on_startup(ctx, *, is_primary):\n    EVENTS.append('up')\n")
    host.load_all()
    assert _events() == ["up"]


@pytest.mark.parametrize("hook", ["build_services", "wire_into_chat"])
def test_async_sync_hooks_are_rejected(make_ext, make_host, hook: str) -> None:
    args = "ctx" if hook == "build_services" else "ctx, services"
    make_ext(code=f"async def {hook}({args}):\n    return None\n")
    (status,) = make_host().load_all()
    assert status.state == "failed" and "synchronous" in status.error


def test_hook_exception_fails_and_rolls_back(make_ext, make_host, sink) -> None:
    make_ext(
        code=echo_code("demo_echo")
        + "\ndef build_services(ctx):\n    raise RuntimeError('boom')\n",
        contributes={"tools": [tool_decl("demo_echo")]},
    )
    (status,) = make_host().load_all()
    assert status.state == "failed" and "boom" in status.error
    assert "demo_echo" not in sink.handlers and "qai_ext_demo_ext" not in sys.modules


def test_startup_failure_fails_the_extension(make_ext, make_host, sink) -> None:
    make_ext(
        code=echo_code("demo_echo")
        + "\ndef on_startup(ctx, *, is_primary):\n    raise ValueError('no')\n",
        contributes={"tools": [tool_decl("demo_echo")]},
    )
    host = make_host()
    host.load_all()
    host.start(None)
    status = host.status("demo-ext")
    assert status is not None and status.state == "failed" and "on_startup" in status.error
    assert "demo_echo" not in sink.handlers


def test_no_python_package_is_fine(make_ext, make_host) -> None:
    make_ext(code=None)
    (status,) = make_host().load_all()
    assert status.state == "loaded"


def test_stray_importable_refused(make_ext, make_host) -> None:
    make_ext(files={"python/evil.py": ""})
    (status,) = make_host().load_all()
    assert status.state == "failed" and "evil.py" in status.error


def test_disabled_is_not_imported(make_ext, make_host) -> None:
    make_ext(code="raise RuntimeError('must not run')\n")
    (status,) = make_host(is_disabled=lambda n: True).load_all()
    assert status.state == "disabled"


def test_requires_python_checked(make_ext, make_host) -> None:
    make_ext(requires={"python": ["nonexistent-pkg-xyz>=1"]})
    (status,) = make_host().load_all()
    assert status.state == "failed" and "nonexistent-pkg-xyz" in status.error


# -- ctx ----------------------------------------------------------------------------


def test_ctx_members(make_ext, make_host, data_root: Path) -> None:
    make_ext(
        code=_TRACE
        + """
def build_services(ctx):
    EVENTS.append((ctx.name, ctx.extension_root.name, ctx.data_root, ctx.host_name,
                   dict(ctx.config), ctx.proxy_url(), ctx.ssl_verify))
""",
        files={"config.toml": "[a]\nb = 1\n"},
    )
    make_host().load_all()
    (row,) = _events()
    assert row[:4] == ("demo-ext", "demo-ext", data_root, HOST_NAME)
    assert row[4]["a"]["b"] == 1 and row[5] is None and row[6] is True


def test_unsupported_mb_member(make_ext, make_host) -> None:
    make_ext(
        code=_TRACE
        + """
def build_services(ctx):
    EVENTS.append(getattr(ctx, "database", "absent"))
    try:
        ctx.register_mode
    except Exception as e:
        EVENTS.append(str(e))
"""
    )
    make_host().load_all()
    absent, message = _events()
    assert absent == "absent" and "appbuilder 不支持" in message
    assert issubclass(UnsupportedMemberError, AttributeError)


@pytest.mark.parametrize(
    ("where", "call", "ok"),
    [
        ("build_services(ctx)", "ctx.register_chat_tool('demo_echo', _echo)", False),
        ("wire_into_chat(ctx, s)", "ctx.register_chat_tool('demo_echo', _echo)", True),
        (
            "build_services(ctx)",
            "ctx.register_router(lambda s, c: None, prefix='/api/ext/demo-ext')",
            True,
        ),
        (
            "wire_into_chat(ctx, s)",
            "ctx.register_router(lambda s, c: None, prefix='/api/ext/demo-ext')",
            True,
        ),
        ("build_services(ctx)", "ctx.report_availability(True)", False),
        ("wire_into_chat(ctx, s)", "ctx.report_availability(True)", True),
    ],
)
def test_phase_rules(make_ext, make_host, where: str, call: str, ok: bool) -> None:
    make_ext(
        code=f"""
async def _echo(request):
    return 1
def {where}:
    {call}
""",
        contributes={"tools": [tool_decl("demo_echo")]},
    )
    (status,) = make_host().load_all()
    if ok:
        assert "ExtensionPhaseError" not in status.error
    else:
        assert status.state == "failed" and "ExtensionPhaseError" in status.error


def test_phase_error_names_method_and_phases() -> None:
    err = ExtensionPhaseError(
        "register_chat_tool", ExtensionPhase.BUILD, frozenset({ExtensionPhase.WIRE})
    )
    assert "register_chat_tool" in str(err) and "'build'" in str(err) and "wire" in str(err)


def test_router_late_registration_is_refused(make_ext, make_host) -> None:
    make_ext(
        code=_TRACE
        + """
def on_startup(ctx, *, is_primary):
    try:
        ctx.register_router(lambda s, c: None, prefix="/api/ext/demo-ext")
    except Exception as e:
        EVENTS.append(type(e).__name__)
"""
    )
    host = make_host()
    host.load_all()
    host.start(None)
    assert _events() == ["ExtensionPhaseError"]


@pytest.mark.parametrize(
    "prefix", ["/api/other", "/api/ext/other", "/api/ext/demo-ext/", "/api/ext/demo-ext/../x"]
)
def test_router_prefix_confined(make_ext, make_host, prefix: str) -> None:
    make_ext(
        code=f"def build_services(ctx):\n    ctx.register_router(lambda s, c: None, prefix={prefix!r})\n"
    )
    (status,) = make_host().load_all()
    assert status.state == "failed" and "prefix" in status.error


def test_secret_store_is_scoped(make_ext, make_host) -> None:
    store: dict[tuple[str, str], str] = {}

    class Store:
        def get(self, s: str, k: str) -> str:
            return store[(s, k)]

        def set(self, s: str, k: str, v: str) -> None:
            store[(s, k)] = v

        def delete(self, s: str, k: str) -> None:
            store.pop((s, k))

        def list_keys(self, s: str) -> list[str]:
            return [k for (sv, k) in store if sv == s]

        def exists(self, s: str, k: str) -> bool:
            return (s, k) in store

    make_ext(
        code=_TRACE
        + """
def build_services(ctx):
    s = ctx.secret_store()
    s.set("token", "abc")
    EVENTS.append((s.exists("token"), s.get("token"), s.list_keys()))
    try:
        s.set("../x", "v")
    except Exception as e:
        EVENTS.append(type(e).__name__)
"""
    )
    make_host(secret_store=Store()).load_all()
    assert _events() == [(True, "abc", ["token"]), "ExtensionError"]
    assert store == {("ext.demo-ext", "token"): "abc"}


# -- tools ------------------------------------------------------------------------


def test_tool_registered_and_callable(make_ext, make_host, sink) -> None:
    make_ext(
        code=echo_code("demo_echo"), contributes={"tools": [tool_decl("demo_echo", "command")]}
    )
    host = make_host()
    (status,) = host.load_all()
    assert status.tools == ("demo_echo",)
    assert asyncio.run(sink.handlers["demo_echo"](_req(text="hi"))) == "echo:hi"
    assert sink.schemas["demo_echo"]["function"]["name"] == "demo_echo"
    assert host.tools_of_group("command") == {"demo_echo"}
    host.unload("demo-ext")
    assert "demo_echo" not in sink.handlers


@pytest.mark.parametrize(
    ("code", "match"),
    [
        ("def wire_into_chat(ctx, s):\n    return ()\n", "never registered"),
        ("def wire_into_chat(ctx, s):\n    pass\n", "must return the names"),
        (
            "def h(r): pass\ndef wire_into_chat(ctx, s):\n    ctx.register_chat_tool('demo_echo', h)\n",
            "async",
        ),
        (
            "async def h(r): pass\ndef wire_into_chat(ctx, s):\n    ctx.register_chat_tool('other_tool', h)\n",
            "not declared",
        ),
        (
            "async def h(r): pass\ndef wire_into_chat(ctx, s):\n"
            "    ctx.register_chat_tool('demo_echo', h, schema={'type': 'function', 'function': {'name': 'x'}})\n",
            "schema.function.name",
        ),
    ],
)
def test_tool_contract(make_ext, make_host, code: str, match: str) -> None:
    make_ext(code=code, contributes={"tools": [tool_decl("demo_echo")]})
    (status,) = make_host().load_all()
    assert status.state == "failed" and match in status.error


def test_tool_name_clash(make_ext, make_host) -> None:
    from .conftest import FakeSink

    make_ext(code=echo_code("demo_echo"), contributes={"tools": [tool_decl("demo_echo")]})
    (status,) = make_host(sink=FakeSink(frozenset({"demo_echo"}))).load_all()
    assert status.state == "failed" and "already used" in status.error


# -- availability ---------------------------------------------------------------------


def test_report_availability(make_ext, make_host) -> None:
    make_ext(code="def wire_into_chat(ctx, s):\n    ctx.report_availability(False, 'no device')\n    return ()\n")
    host = make_host()
    (status,) = host.load_all()
    assert status.state == "loaded" and not status.available
    assert status.unavailable_detail == "no device" and not host.is_available("demo-ext")


# -- routers ----------------------------------------------------------------------


class _Routes:
    def __init__(self) -> None:
        self.mounted: dict[str, list[tuple[Any, str]]] = {}
        self.unmounted: list[str] = []

    def mount(self, extension: str, routers: Any) -> None:
        self.mounted[extension] = list(routers)

    def unmount(self, extension: str, *, drain_timeout: float) -> None:
        self.unmounted.append(extension)
        self.mounted.pop(extension, None)


def test_routers_mounted_with_services(make_ext, make_host) -> None:
    make_ext(
        code="""
def build_services(ctx):
    ctx.register_router(lambda services, ctx: ("router", services), prefix="/api/ext/demo-ext")
    return 7
"""
    )
    host = make_host()
    host.load_all()
    routes = _Routes()
    host.bind_router_host(routes)
    assert routes.mounted == {"demo-ext": [(("router", 7), "/api/ext/demo-ext")]}
    assert host.status("demo-ext").routes == ("/api/ext/demo-ext",)
    host.reload("demo-ext")
    assert routes.unmounted == ["demo-ext"] and "demo-ext" in routes.mounted


def test_router_factory_failure_fails_extension(make_ext, make_host) -> None:
    make_ext(
        code="def build_services(ctx):\n    ctx.register_router(lambda s, c: 1 / 0, prefix='/api/ext/demo-ext')\n"
    )
    host = make_host()
    host.load_all()
    host.bind_router_host(_Routes())
    status = host.status("demo-ext")
    assert status is not None and status.state == "failed" and "ZeroDivisionError" in status.error


# -- conversation close -------------------------------------------------------------------


def test_conversation_close(make_ext, make_host) -> None:
    make_ext(
        code=_TRACE
        + """
async def on_conversation_close(ctx, conversation_id, *, reason):
    EVENTS.append((conversation_id, reason))
"""
    )
    host = make_host()
    host.load_all()
    asyncio.run(host.close_conversation("c1"))  # not started yet: skipped
    host.start(None)
    asyncio.run(host.close_conversation("c2"))
    assert _events() == [("c2", "deleted")]


# -- skills / prompts / UI ---------------------------------------------------------------


def test_skills_editions_and_default_mode(make_ext, make_host) -> None:
    make_ext(
        code=None,
        skills=[
            {"dir": "skills/one", "editions": ["internal"], "default_mode": "local"},
            {"dir": "skills/two", "editions": ["external"]},
        ],
        files={
            "skills/one/SKILL.md": "---\nname: one\ndescription: d\n---\n",
            "skills/two/SKILL.md": "---\nname: two\ndescription: d\n---\n",
        },
    )
    host = make_host(edition="internal")
    (status,) = host.load_all()
    assert status.skills == ("one",)
    (root,) = host.skill_roots()
    assert [p.name for p in root.excluded] == ["two"]
    assert host.skill_default_modes() == {"one": "local"}


def test_prompts(make_ext, make_host) -> None:
    make_ext(
        code=None,
        x_appbuilder={
            "prompts": [{"when": "always", "text": "A"}, {"when": "active", "file": "p.md"}]
        },
        files={"p.md": "B\n"},
    )
    host = make_host()
    (status,) = host.load_all()
    assert status.prompts == {"always": 1, "active": 1}
    assert [f.text for f in host.prompt_fragments("always")] == ["A"]
    assert [
        f.text for f in host.prompt_fragments("active", extensions=frozenset({"demo-ext"}))
    ] == ["B"]


def test_commands_and_ui_entries(make_ext, make_host) -> None:
    make_ext(
        code="""
def wire_into_chat(ctx, services):
    ctx.register_action("hello", lambda call: "hi " + call.arg)
    return ()
""",
        display_name={"en": "Demo"},
        frontend="frontend/index.js",
        files={"frontend/index.js": "export function activate(api) {}\n"},
        x_appbuilder={
            "ui": {
                "actions": [
                    {"id": "hello", "label": {"en": "Hello"}},
                    {"id": "unhandled", "label": {"en": "X"}},
                ],
                "commands": [
                    {"name": "hi", "action": "hello", "description": {"en": "Hi"}},
                    {"name": "nothing", "action": "unhandled", "description": {"en": "X"}},
                ],
            }
        },
    )
    host = make_host()
    (status,) = host.load_all()
    assert any("unhandled" in w for w in status.warnings)
    (entry,) = host.ui_entries()
    assert entry["label"] == "Demo" and "actions" not in entry
    assert [c["name"] for c in entry["commands"]] == ["hi"]
    assert entry["module"].startswith("/api/ext/demo-ext/_ui/index.js?v=1.0.0-")
    from qai.platform.user_extensions import run_action

    decl, handler = host.action_handler("demo-ext", "hello")
    result = asyncio.run(run_action(decl, handler, arg=" bob "))
    assert result.message == "hi bob"


def test_a_composer_button_in_the_manifest_is_refused(make_ext, make_host) -> None:
    make_ext(x_appbuilder={"ui": {"actions": [{"id": "go", "label": {"en": "Go"}}]}})
    (status,) = make_host().load_all()
    assert status.state == "failed" and "api.modes.register" in status.error


def test_register_action_needs_declaration(make_ext, make_host) -> None:
    make_ext(code="def wire_into_chat(ctx, s):\n    ctx.register_action('nope', lambda c: None)\n")
    (status,) = make_host().load_all()
    assert status.state == "failed" and "not declared" in status.error


# -- MCP ----------------------------------------------------------------------------------


def test_static_mcp_with_settings_placeholder(make_ext, make_host) -> None:
    make_ext(
        code=None,
        contributes={
            "settings_schema": {
                "fields": [{"key": "port", "type": "string", "label": {"en": "P"}, "default": "9"}]
            }
        },
        x_appbuilder={
            "mcp_servers": [
                {"name": "srv", "command": "${python}", "args": ["-p", "${setting:port}"]}
            ]
        },
    )
    host = make_host()
    (status,) = host.load_all()
    assert status.mcp_servers == ("demo-ext-srv",)
    (server,) = host.mcp_servers()
    assert server.command == sys.executable and server.args == ("-p", "9")


def test_dynamic_mcp(make_ext, make_host) -> None:
    make_ext(
        code="""
def on_startup(ctx, *, is_primary):
    ctx.set_mcp_servers([{"name": "dyn", "command": "x", "secret_env": ["K"], "env": {"K": "v"}}])
""",
        x_appbuilder={"dynamic_mcp_servers": True},
    )
    host = make_host()
    host.load_all()
    assert host.mcp_servers() == ()
    host.start(None)
    (server,) = host.mcp_servers()
    assert server.name == "demo-ext-dyn" and server.secret_env_keys == ("K",)
    host.unload("demo-ext")
    assert host.mcp_servers() == ()


def test_dynamic_mcp_needs_flag(make_ext, make_host) -> None:
    make_ext(code="def build_services(ctx):\n    ctx.set_mcp_servers([])\n")
    (status,) = make_host().load_all()
    assert status.state == "failed" and "dynamic_mcp_servers" in status.error


# -- reload / remove ------------------------------------------------------------------------


def test_reload_picks_up_new_code(make_ext, make_host, sink) -> None:
    ext = make_ext(code=echo_code("demo_echo"), contributes={"tools": [tool_decl("demo_echo")]})
    host = make_host()
    host.load_all()
    pkg = ext / "python" / "qai_ext_demo_ext" / "__init__.py"
    pkg.write_text(pkg.read_text(encoding="utf-8").replace('"echo:"', '"v2:"'), encoding="utf-8")
    host.reload("demo-ext")
    assert asyncio.run(sink.handlers["demo_echo"](_req(text="x"))) == "v2:x"


def test_remove_with_purge(make_ext, make_host, data_root: Path) -> None:
    ext = make_ext(code=None)
    host = make_host()
    host.load_all()
    data_dir = host.data_dir_of("demo-ext")
    assert data_dir == data_root / "extension" / "data" / "demo-ext"
    data_dir.mkdir(parents=True)
    host.config_values.write("demo-ext", {"a": 1})
    host.remove("demo-ext", purge_data=True)
    assert not ext.exists() and not data_dir.exists()
    assert host.config_values.read("demo-ext") == {}
