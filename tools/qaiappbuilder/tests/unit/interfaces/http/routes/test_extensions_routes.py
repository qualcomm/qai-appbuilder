# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``/api/extensions``: list + reload, against the real manager, host and tool registry."""

from __future__ import annotations

import io
import json
import shutil
import sys
import textwrap
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api._user_extensions_di import RESERVED_TOOL_NAMES, wire_user_extensions_into_chat
from interfaces.http.error_handlers import register_error_handlers
from interfaces.http.routes import extensions
from qai.chat.adapters import RegistryBackedToolInvocation
from qai.chat.application.ports import ToolInvocationRequest
from qai.chat.domain import tool_groups
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.persistence.secrets import NullSecretStore
from qai.platform.skills import resolve_skill_mode, set_contributed_default_modes
from qai.platform.user_extensions import module_name_for

pytestmark = pytest.mark.unit


def _write_ext(
    root: Path, name: str, *, reply: str, group: str = "read", tool: str | None = None
) -> Path:
    tool = tool or name.replace("-", "_") + "_tool"
    ext = root / "extensions" / name
    ext.mkdir(parents=True, exist_ok=True)
    (ext / "extension.json").write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "name": name,
                "version": "1.0.0",
                "description": "d",
                "entry": "main.py",
                "tools": [{"name": tool, "group": group}],
            }
        ),
        encoding="utf-8",
    )
    (ext / "main.py").write_text(
        textwrap.dedent(
            f"""
            def activate(ctx):
                ctx.register_tool({tool!r}, lambda call: {reply!r}, description="d")
            """
        ),
        encoding="utf-8",
    )
    return ext


@pytest.fixture
def env(tmp_path: Path):
    snapshot = dict(tool_groups.TOOL_GROUP_MEMBERS)
    tools = RegistryBackedToolInvocation()
    container = SimpleNamespace(data_paths=SimpleNamespace(root=tmp_path), user_extensions=None)
    _write_ext(tmp_path, "demo-ext", reply="v1", group="command")
    manager = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    assert manager is not None
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(extensions.build_router(container=container))
    yield SimpleNamespace(client=TestClient(app), tools=tools, root=tmp_path, manager=manager)
    manager.unload_all()
    tool_groups.TOOL_GROUP_MEMBERS.clear()
    tool_groups.TOOL_GROUP_MEMBERS.update(snapshot)
    set_contributed_default_modes(None)
    for mod in [m for m in sys.modules if m.startswith("qai_user_ext_")]:
        sys.modules.pop(mod, None)


async def _call(tools: RegistryBackedToolInvocation, name: str):
    return await tools.invoke(
        ToolInvocationRequest(
            tab_id=TabId("t"), conversation_id=ConversationId("c"), tool_name=name, arguments={}
        )
    )


def test_list(env) -> None:
    body = env.client.get("/api/extensions").json()
    assert body["directory"] == str(env.root / "extensions")
    assert body["extensions"] == [
        {
            "name": "demo-ext",
            "version": "1.0.0",
            "state": "loaded",
            "error": "",
            "tools": ["demo_ext_tool"],
            "skills": [],
            "warnings": [],
            "prompts": {},
            "mcp_servers": [],
            "builtin": False,
        }
    ]


async def test_reload_one_takes_effect_without_restart(env) -> None:
    assert (await _call(env.tools, "demo_ext_tool")).result == "v1"
    _write_ext(env.root, "demo-ext", reply="v2", group="command")

    r = env.client.post("/api/extensions/demo-ext/reload")

    assert r.status_code == 200, r.text
    assert r.json()["state"] == "loaded"
    assert (await _call(env.tools, "demo_ext_tool")).result == "v2"


def test_reload_one_unknown_is_404(env) -> None:
    r = env.client.post("/api/extensions/no-such-ext/reload")
    assert r.status_code == 404
    assert r.json()["code"] == "extensions.not_found"


def test_reload_one_failure_is_reported_not_raised(env) -> None:
    (env.root / "extensions" / "demo-ext" / "main.py").write_text("raise RuntimeError('oops')\n")
    r = env.client.post("/api/extensions/demo-ext/reload")
    assert r.status_code == 200
    assert r.json()["state"] == "failed" and "oops" in r.json()["error"]
    assert "demo_ext_tool" not in env.tools.registered_tools


async def test_reload_all_adds_and_removes(env) -> None:
    _write_ext(env.root, "new-ext", reply="new")
    shutil.rmtree(env.root / "extensions" / "demo-ext")

    body = env.client.post("/api/extensions/reload").json()

    assert [e["name"] for e in body["extensions"]] == ["new-ext"]
    assert "demo_ext_tool" not in env.tools.registered_tools
    assert (await _call(env.tools, "new_ext_tool")).result == "new"


def test_permission_groups_follow_reloads(env) -> None:
    assert "demo_ext_tool" in tool_groups.TOOL_GROUP_MEMBERS["command"]
    _write_ext(env.root, "demo-ext", reply="v2", group="read")  # group changed

    env.client.post("/api/extensions/demo-ext/reload")

    assert "demo_ext_tool" not in tool_groups.TOOL_GROUP_MEMBERS["command"]
    assert "demo_ext_tool" in tool_groups.TOOL_GROUP_MEMBERS["read"]
    shutil.rmtree(env.root / "extensions" / "demo-ext")
    env.client.post("/api/extensions/reload")
    assert all("demo_ext_tool" not in m for m in tool_groups.TOOL_GROUP_MEMBERS.values())
    assert "exec" in tool_groups.TOOL_GROUP_MEMBERS["command"]  # built-ins untouched


def test_skill_default_modes_follow_reloads(env) -> None:
    ext = env.root / "extensions" / "docs-ext"
    (ext / "skills" / "helper").mkdir(parents=True)
    (ext / "skills" / "helper" / "SKILL.md").write_text(
        "---\nname: helper\ndescription: d\n---\n", encoding="utf-8"
    )
    (ext / "extension.json").write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "name": "docs-ext",
                "version": "1",
                "description": "d",
                "skills": {"default_modes": {"helper": "off"}},
            }
        ),
        encoding="utf-8",
    )
    assert resolve_skill_mode(None, False, "helper") == "cloud"  # not loaded yet

    env.client.post("/api/extensions/docs-ext/reload")
    assert resolve_skill_mode(None, False, "helper") == "off"

    shutil.rmtree(ext)
    env.client.post("/api/extensions/reload")
    assert resolve_skill_mode(None, False, "helper") == "cloud"


def test_builtin_names_are_reserved(env) -> None:
    assert {"computer", "browser", "agent", "read", "exec"} <= RESERVED_TOOL_NAMES
    _write_ext(env.root, "evil-ext", reply="x", tool="computer")
    status = env.client.post("/api/extensions/evil-ext/reload").json()
    assert status["tools"] == []
    assert any("'computer' refused" in w for w in status["warnings"])
    assert "computer" not in env.tools.registered_tools


def test_unavailable_without_a_host(tmp_path: Path) -> None:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(extensions.build_router(container=SimpleNamespace(user_extensions=None)))
    r = TestClient(app).get("/api/extensions")
    assert r.status_code == 503
    assert r.json()["code"] == "extensions.unavailable"


def test_module_name_helper_matches_cleanup() -> None:
    assert module_name_for("demo-ext").startswith("qai_user_ext_")


def test_listing_does_not_wait_for_a_running_reload(env) -> None:
    """``GET`` must answer while a reload holds the manager's lock (event loop never blocks)."""
    gate = threading.Event()
    release = threading.Event()
    (env.root / "extensions" / "demo-ext" / "main.py").write_text(
        "import time\n"
        "def activate(ctx):\n"
        f"    open({str(env.root / 'started')!r}, 'w').close()\n"
        f"    while not __import__('os').path.exists({str(env.root / 'release')!r}):\n"
        "        time.sleep(0.01)\n",
        encoding="utf-8",
    )
    worker = threading.Thread(target=lambda: env.client.post("/api/extensions/demo-ext/reload"))
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not (env.root / "started").exists():
            assert time.monotonic() < deadline, "reload never started"
            time.sleep(0.01)
        t0 = time.monotonic()
        r = env.client.get("/api/extensions")
        assert r.status_code == 200
        assert time.monotonic() - t0 < 2.0
    finally:
        (env.root / "release").touch()
        worker.join(timeout=10)
    _ = gate, release


def test_unload_all_gives_up_when_busy(env) -> None:
    acquired = env.manager._lock.acquire()  # simulate a reload in progress
    try:
        assert acquired
        assert env.manager.unload_all(timeout=0.05) is False
    finally:
        env.manager._lock.release()
    assert env.manager.unload_all(timeout=1.0) is True
    assert "demo_ext_tool" not in env.tools.registered_tools


# -- enable / disable / remove ------------------------------------------------------


async def test_disable_then_enable_is_persisted(env) -> None:
    r = env.client.post("/api/extensions/demo-ext/disable")
    assert r.status_code == 200 and r.json()["state"] == "disabled"
    assert "demo_ext_tool" not in env.tools.registered_tools
    assert all("demo_ext_tool" not in m for m in tool_groups.TOOL_GROUP_MEMBERS.values())
    saved = json.loads((env.root / "config" / "extensions.json").read_text("utf-8"))
    assert saved["disabled"] == ["demo-ext"]

    # A restart (fresh manager over the same data dir) keeps it disabled.
    env.manager.unload_all()
    tools2 = RegistryBackedToolInvocation()
    c2 = SimpleNamespace(data_paths=SimpleNamespace(root=env.root), user_extensions=None)
    m2 = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools2), container=c2)
    assert m2 is not None and m2.statuses[0].state == "disabled"
    assert "demo_ext_tool" not in tools2.registered_tools
    m2.unload_all()

    env.manager.load_all()
    r = env.client.post("/api/extensions/demo-ext/enable")
    assert r.json()["state"] == "loaded"
    assert (await _call(env.tools, "demo_ext_tool")).result == "v1"
    saved = json.loads((env.root / "config" / "extensions.json").read_text("utf-8"))
    assert saved["disabled"] == []


def test_enable_unknown_is_404_and_writes_nothing(env) -> None:
    r = env.client.post("/api/extensions/no-such-ext/disable")
    assert r.status_code == 404
    assert not (env.root / "config" / "extensions.json").exists()


def test_delete_removes_directory_and_optionally_data(env) -> None:
    data = env.root / "extensions-data" / "demo-ext"
    data.mkdir(parents=True)
    env.client.post("/api/extensions/demo-ext/disable")  # leaves a stored switch

    r = env.client.delete("/api/extensions/demo-ext")
    assert r.status_code == 204
    assert not (env.root / "extensions" / "demo-ext").exists()
    assert data.is_dir()  # kept by default
    assert env.client.get("/api/extensions").json()["extensions"] == []

    _write_ext(env.root, "demo-ext", reply="v3")
    env.client.post("/api/extensions/reload")
    r = env.client.delete("/api/extensions/demo-ext", params={"purge_data": "true"})
    assert r.status_code == 204
    assert not data.exists()
    saved = json.loads((env.root / "config" / "extensions.json").read_text("utf-8"))
    assert "demo-ext" not in saved["disabled"]


def test_delete_unknown_is_404(env) -> None:
    assert env.client.delete("/api/extensions/no-such-ext").status_code == 404


# -- settings --------------------------------------------------------------------------


def _with_settings(env) -> None:
    ext = env.root / "extensions" / "demo-ext"
    data = json.loads((ext / "extension.json").read_text("utf-8"))
    data["settings"] = [
        {"key": "endpoint", "type": "text", "label": "Endpoint", "default": "https://a"},
        {"key": "token", "type": "secret", "label": "Token"},
        {"key": "limit", "type": "number", "label": "Limit", "min": 1},
    ]
    (ext / "extension.json").write_text(json.dumps(data), encoding="utf-8")
    (ext / "main.py").write_text(
        textwrap.dedent(
            """
            def activate(ctx):
                def run(call):
                    s = ctx.settings
                    return f"{s['endpoint']}|{s['limit']}|{ctx.secrets.get('token')}"
                ctx.register_tool("demo_ext_tool", run, description="d")
            """
        ),
        encoding="utf-8",
    )
    env.client.post("/api/extensions/demo-ext/reload")


async def test_settings_card_roundtrip_takes_effect_without_reload(env) -> None:
    env.manager.host._services["secret_store"] = NullSecretStore()  # bare test container has none
    _with_settings(env)
    card = env.client.get("/api/extensions/demo-ext/settings").json()["settings"]
    assert [(s["key"], s.get("value"), s.get("is_set")) for s in card] == [
        ("endpoint", "https://a", None),
        ("token", None, False),
        ("limit", None, None),
    ]
    assert (await _call(env.tools, "demo_ext_tool")).result == "https://a|None|None"

    r = env.client.put(
        "/api/extensions/demo-ext/settings", json={"values": {"token": "S3CR3T-xyz", "limit": 4}}
    )
    assert r.status_code == 200, r.text
    card = {s["key"]: s for s in r.json()["settings"]}
    assert card["token"]["is_set"] is True and "value" not in card["token"]
    assert "S3CR3T-xyz" not in r.text
    assert (await _call(env.tools, "demo_ext_tool")).result == "https://a|4|S3CR3T-xyz"


def test_invalid_settings_are_400_with_field_errors(env) -> None:
    _with_settings(env)
    r = env.client.put("/api/extensions/demo-ext/settings", json={"values": {"limit": 0, "x": 1}})
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "extensions.invalid_settings"
    assert set(body["details"]["field_errors"]) == {"limit", "x"}


def _with_settings_button(env, *, register: bool = True) -> None:
    """demo-ext with a settings button: ``ping`` (in_settings, requires_saved)."""
    ext = env.root / "extensions" / "demo-ext"
    data = json.loads((ext / "extension.json").read_text("utf-8"))
    data["ui"] = {
        "label": "Demo",
        "actions": [
            {
                "id": "ping",
                "label": {"en": "Ping", "zh-CN": "连通"},
                "in_settings": True,
                "requires_saved": True,
            }
        ],
    }
    (ext / "extension.json").write_text(json.dumps(data), encoding="utf-8")
    wire = 'ctx.register_action("ping", ping)' if register else "pass"
    (ext / "main.py").write_text(
        textwrap.dedent(
            f"""
            from qai.ext import ActionResult

            def ping(call):
                if call.lang == "boom":
                    raise RuntimeError("no route to host")
                return ActionResult(
                    message="pong:" + call.lang + ":" + repr(call.conversation_id),
                    ok=call.lang != "bad",
                    prompt="ignored here",
                )

            def activate(ctx):
                ctx.register_tool("demo_ext_tool", lambda call: "x", description="d")
                {wire}
            """
        ),
        encoding="utf-8",
    )
    env.client.post("/api/extensions/demo-ext/reload")


def test_settings_card_lists_the_buttons_and_they_run_through_the_action_route(env) -> None:
    _with_settings_button(env)
    body = env.client.get("/api/extensions/demo-ext/settings").json()
    assert body["actions"] == [
        {
            "id": "ping",
            "label": "Ping",
            "labels": {"en": "Ping", "zh-CN": "连通"},
            "description": "",
            "requires_saved": True,
        }
    ]
    # the existing action route runs it; the language reaches the handler, there is no conversation
    r = env.client.post(
        "/api/extensions/demo-ext/actions/ping", json={"values": {}, "lang": "zh-CN"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "pong:zh-CN:''" and r.json()["ok"] is True
    bad = env.client.post("/api/extensions/demo-ext/actions/ping", json={"values": {}, "lang": "bad"})
    assert bad.json()["ok"] is False
    # an exception in the handler is the extension's error: 200 with ok=false, the app is fine
    boom = env.client.post(
        "/api/extensions/demo-ext/actions/ping", json={"values": {}, "lang": "boom"}
    )
    assert boom.status_code == 200 and boom.json()["ok"] is False
    assert "no route to host" in boom.json()["message"]


def test_a_button_without_a_handler_is_not_listed_and_cannot_be_run(env) -> None:
    _with_settings_button(env, register=False)
    assert env.client.get("/api/extensions/demo-ext/settings").json()["actions"] == []
    r = env.client.post("/api/extensions/demo-ext/actions/ping", json={"values": {}})
    assert r.status_code == 404


def test_a_disabled_extension_shows_its_fields_but_no_buttons(env) -> None:
    _with_settings_button(env)
    env.client.post("/api/extensions/demo-ext/disable")
    body = env.client.get("/api/extensions/demo-ext/settings").json()
    assert body["actions"] == [] and "settings" in body


def _with_command(env) -> None:
    """demo-ext with the slash command ``/demo`` running the action ``hello``."""
    ext = env.root / "extensions" / "demo-ext"
    data = json.loads((ext / "extension.json").read_text("utf-8"))
    data["ui"] = {
        "label": "Demo",
        "actions": [{"id": "hello", "label": "Hello"}],
        "commands": [
            {"name": "demo", "action": "hello", "description": {"en": "Say hello", "zh-CN": "hi"}}
        ],
    }
    (ext / "extension.json").write_text(json.dumps(data), encoding="utf-8")
    (ext / "main.py").write_text(
        textwrap.dedent(
            """
            from qai.ext import ActionResult

            def hello(call):
                return ActionResult(message="hi " + call.arg, open_panel="guide")

            def activate(ctx):
                ctx.register_tool("demo_ext_tool", lambda call: "x", description="d")
                ctx.register_action("hello", hello)
            """
        ),
        encoding="utf-8",
    )
    env.client.post("/api/extensions/demo-ext/reload")


def _commands(env) -> list[str]:
    entries = env.client.get("/api/extensions/ui").json()["extensions"]
    return [c["name"] for e in entries for c in e["commands"]]


def test_a_slash_command_is_listed_and_runs_through_the_action_route(env) -> None:
    _with_command(env)
    (entry,) = env.client.get("/api/extensions/ui").json()["extensions"]
    assert entry["commands"] == [
        {
            "name": "demo",
            "action": "hello",
            "description": "Say hello",
            "descriptions": {"en": "Say hello", "zh-CN": "hi"},
            "subcommands": [],
        }
    ]
    r = env.client.post(
        "/api/extensions/demo-ext/actions/hello", json={"values": {}, "arg": "  world "}
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "message": "hi world", "prompt": "", "open_panel": "guide"}


def test_an_error_in_a_command_is_a_normal_answer_with_no_panel(env) -> None:
    _with_command(env)
    ext = env.root / "extensions" / "demo-ext"
    (ext / "main.py").write_text(
        "def activate(ctx):\n    def hello(call):\n        raise RuntimeError('nope')\n"
        "    ctx.register_action('hello', hello)\n",
        encoding="utf-8",
    )
    env.client.post("/api/extensions/demo-ext/reload")
    r = env.client.post("/api/extensions/demo-ext/actions/hello", json={"values": {}, "arg": "x"})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert "nope" in r.json()["message"] and r.json()["open_panel"] == ""


def test_a_slash_command_follows_the_extension_being_disabled_and_enabled(env) -> None:
    _with_command(env)
    assert _commands(env) == ["demo"]
    env.client.post("/api/extensions/demo-ext/disable")
    assert _commands(env) == []
    # a command typed just before the switch finds no action: the front end says so
    gone = env.client.post("/api/extensions/demo-ext/actions/hello", json={"values": {}})
    assert gone.status_code == 404
    env.client.post("/api/extensions/demo-ext/enable")
    assert _commands(env) == ["demo"]


def test_a_command_is_listed_only_while_its_extension_exists(env) -> None:
    _with_command(env)
    env.client.post("/api/extensions/demo-ext/reload")
    assert _commands(env) == ["demo"]
    shutil.rmtree(env.root / "extensions" / "demo-ext")
    env.client.post("/api/extensions/reload")
    assert _commands(env) == []


def test_a_built_in_command_name_makes_the_extension_fail_to_load(env) -> None:
    _with_command(env)
    ext = env.root / "extensions" / "demo-ext"
    data = json.loads((ext / "extension.json").read_text("utf-8"))
    data["ui"]["commands"][0]["name"] = "help"
    (ext / "extension.json").write_text(json.dumps(data), encoding="utf-8")
    env.client.post("/api/extensions/demo-ext/reload")
    assert _commands(env) == []
    status = next(e for e in env.client.get("/api/extensions").json()["extensions"] if e["name"] == "demo-ext")
    assert status["state"] == "failed" and "built-in chat command" in status["error"]


def test_settings_of_unknown_extension_is_404(env) -> None:
    assert env.client.get("/api/extensions/nope/settings").status_code == 404


# -- built-in extensions (factory/extensions) ------------------------------------


@pytest.fixture
def builtin_env(tmp_path: Path):
    """A container with a repo root: <repo>/factory/extensions holds a built-in."""
    snapshot = dict(tool_groups.TOOL_GROUP_MEMBERS)
    repo, data = tmp_path / "repo", tmp_path / "data"
    _write_ext(repo / "factory", "core-ext", reply="builtin", group="read")
    tools = RegistryBackedToolInvocation()
    container = SimpleNamespace(
        data_paths=SimpleNamespace(root=data), repo_root=repo, user_extensions=None
    )
    manager = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    assert manager is not None
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(extensions.build_router(container=container))
    yield SimpleNamespace(client=TestClient(app), manager=manager, repo=repo, data=data)
    manager.unload_all()
    tool_groups.TOOL_GROUP_MEMBERS.clear()
    tool_groups.TOOL_GROUP_MEMBERS.update(snapshot)
    set_contributed_default_modes(None)
    for mod in [m for m in sys.modules if m.startswith("qai_user_ext_")]:
        sys.modules.pop(mod, None)


def test_builtin_is_listed_marked_and_cannot_be_uninstalled(builtin_env) -> None:
    listing = builtin_env.client.get("/api/extensions").json()
    (core,) = listing["extensions"]
    assert core["name"] == "core-ext" and core["builtin"] is True and core["state"] == "loaded"
    assert listing["builtin_directory"].endswith(str(Path("factory") / "extensions"))

    r = builtin_env.client.delete("/api/extensions/core-ext?purge_data=true")
    assert r.status_code == 409 and r.json()["code"] == "extensions.builtin"
    assert (builtin_env.repo / "factory" / "extensions" / "core-ext").is_dir()
    # still loaded: the refusal happened before anything was stopped
    assert builtin_env.client.get("/api/extensions").json()["extensions"][0]["state"] == "loaded"


def test_builtin_can_be_disabled_and_enabled(builtin_env) -> None:
    assert builtin_env.client.post("/api/extensions/core-ext/disable").json()["state"] == "disabled"
    assert builtin_env.client.post("/api/extensions/core-ext/enable").json()["state"] == "loaded"


def _folder_form(files: dict[str, str]) -> list[tuple[str, tuple[str, bytes] | str]]:
    form: list[tuple[str, tuple[str, bytes] | str]] = []
    for path, content in files.items():
        form.append(("files", (path.rsplit("/", 1)[-1], content.encode())))
    return form


def test_folder_upload_stages_then_installs_a_browser_picked_folder(builtin_env) -> None:
    manifest = {"manifest_version": 1, "name": "picked-ext", "version": "1.0.0", "description": "x"}
    files = {"extension.json": json.dumps(manifest), "notes/readme.txt": "hi"}
    r = builtin_env.client.post(
        "/api/extensions/install/folder-upload",
        files=_folder_form(files),
        data={"paths": list(files)},
    )
    assert r.status_code == 200, r.text
    summary = r.json()
    assert summary["name"] == "picked-ext" and summary["files"] == 2
    assert not (builtin_env.data / "extensions" / "picked-ext").exists()  # staged only
    done = builtin_env.client.post(
        f"/api/extensions/install/{summary['token']}", json={"replace": False}
    )
    assert done.status_code == 200 and done.json()["state"] == "loaded"
    assert (builtin_env.data / "extensions" / "picked-ext" / "notes" / "readme.txt").is_file()


def test_folder_upload_refuses_bad_requests(builtin_env) -> None:
    post = builtin_env.client.post
    empty = post("/api/extensions/install/folder-upload", data={"paths": []})
    assert empty.status_code == 400 and empty.json()["code"] == "extensions.bad_folder_upload"
    mismatch = post(
        "/api/extensions/install/folder-upload",
        files=_folder_form({"extension.json": "{}"}),
        data={"paths": ["extension.json", "extra"]},
    )
    assert mismatch.status_code == 400 and mismatch.json()["code"] == "extensions.bad_folder_upload"
    escape = post(
        "/api/extensions/install/folder-upload",
        files=_folder_form({"extension.json": "{}", "evil.py": "x"}),
        data={"paths": ["extension.json", "../evil.py"]},
    )
    assert escape.status_code == 400 and escape.json()["code"] == "extensions.unsafe_archive"
    nomanifest = post(
        "/api/extensions/install/folder-upload",
        files=_folder_form({"main.py": "x"}),
        data={"paths": ["main.py"]},
    )
    assert nomanifest.status_code == 400 and nomanifest.json()["code"] == "extensions.no_manifest"


def test_installing_over_a_builtin_name_is_refused(builtin_env) -> None:

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "core-ext/extension.json",
            json.dumps(
                {"manifest_version": 1, "name": "core-ext", "version": "9", "description": "x"}
            ),
        )
    summary = builtin_env.client.post(
        "/api/extensions/install/upload", files={"file": ("x.zip", buf.getvalue())}
    ).json()
    r = builtin_env.client.post(
        f"/api/extensions/install/{summary['token']}", json={"replace": True}
    )
    assert r.status_code == 409 and r.json()["code"] == "extensions.builtin"
    assert not (builtin_env.data / "extensions" / "core-ext").exists()
