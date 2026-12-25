# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``/api/extensions`` + extension routers, against the real manager, host, tool registry
and FastAPI app (MB-format extensions)."""

from __future__ import annotations

import io
import json
import shutil
import sys
import textwrap
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api._user_extensions_di import (
    RESERVED_TOOL_NAMES,
    bind_user_extension_routes,
    wire_user_extensions_into_chat,
)
from interfaces.http.error_handlers import register_error_handlers
from interfaces.http.routes import extension_routes, extensions
from qai.chat.adapters import RegistryBackedToolInvocation
from qai.chat.application.ports import ToolInvocationRequest
from qai.chat.domain import tool_groups
from qai.chat.domain.ids import ConversationId, TabId
from qai.platform.skills import resolve_skill_mode, set_contributed_default_modes

pytestmark = pytest.mark.unit

_ROUTER_CODE = """
from fastapi import APIRouter

def _router(services, ctx):
    r = APIRouter()

    @r.get("/hello")
    async def hello():
        return {{"reply": {reply!r}, "greeting": ctx.host_settings().get("greeting")}}

    return r

async def _tool(request):
    return {reply!r}

async def _failing(request):
    return {{"ok": False, "error_code": "bad", "error_message": "nope"}}

def build_services(ctx):
    ctx.register_router(_router, prefix="/api/ext/{name}")

def wire_into_chat(ctx, services):
    ctx.register_chat_tool({tool!r}, _tool, schema={schema!r})
    ctx.register_chat_tool({tool!r} + "_fail", _failing)
    return ()
"""


def _schema(tool: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool,
            "description": "d",
            "parameters": {"type": "object", "properties": {}},
        },
    }


def _write_ext(
    root: Path, name: str, *, reply: str, group: str | None = "read", tool: str | None = None
) -> Path:
    tool = tool or name.replace("-", "_") + "_tool"
    pkg_name = "qai_ext_" + name.replace("-", "_")
    ext = root / "extension" / "installed" / name
    (ext / "python" / pkg_name).mkdir(parents=True, exist_ok=True)
    (ext / "extension.json").write_text(
        json.dumps(
            {
                "name": name,
                "version": "1.0.0",
                "api_version": 2,
                "description": {"en": "d"},
                "python_package": pkg_name,
                "contributes": {
                    "tools": [
                        {"name": tool, "group": group, "result_category": "query"},
                        {"name": tool + "_fail", "group": None, "result_category": "query"},
                    ],
                    "settings_schema": {
                        "fields": [
                            {
                                "key": "greeting",
                                "type": "string",
                                "label": {"en": "G"},
                                "default": "hi",
                            },
                            {"key": "token", "type": "secret", "label": {"en": "T"}},
                        ]
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    (ext / "python" / pkg_name / "__init__.py").write_text(
        textwrap.dedent(
            _ROUTER_CODE.format(reply=reply, tool=tool, name=name, schema=_schema(tool))
        ),
        encoding="utf-8",
    )
    return ext


class _Secrets:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get(self, s: str, k: str) -> str:
        return self.data[(s, k)]

    def set(self, s: str, k: str, v: str) -> None:
        self.data[(s, k)] = v

    def delete(self, s: str, k: str) -> None:
        self.data.pop((s, k), None)

    def list_keys(self, s: str) -> list[str]:
        return [k for (sv, k) in self.data if sv == s]

    def exists(self, s: str, k: str) -> bool:
        return (s, k) in self.data


@pytest.fixture
def env(tmp_path: Path):
    snapshot = {k: set(v) for k, v in tool_groups.TOOL_GROUP_MEMBERS.items()}
    tools = RegistryBackedToolInvocation()
    secrets = _Secrets()
    container = SimpleNamespace(
        data_paths=SimpleNamespace(root=tmp_path), user_extensions=None, secret_store=secrets
    )
    _write_ext(tmp_path, "demo-ext", reply="v1", group="command")
    manager = wire_user_extensions_into_chat(chat=SimpleNamespace(tools=tools), container=container)
    assert manager is not None
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(extensions.build_router(container=container))
    app.include_router(extension_routes.build_router(container=container))
    bind_user_extension_routes(app, container)
    yield SimpleNamespace(
        client=TestClient(app), tools=tools, root=tmp_path, manager=manager, secrets=secrets
    )
    manager.unload_all()
    tool_groups.TOOL_GROUP_MEMBERS.clear()
    tool_groups.TOOL_GROUP_MEMBERS.update(snapshot)
    set_contributed_default_modes(None)
    for mod in [m for m in sys.modules if m.startswith("qai_ext_")]:
        sys.modules.pop(mod, None)


async def _call(tools: RegistryBackedToolInvocation, name: str):
    return await tools.invoke(
        ToolInvocationRequest(
            tab_id=TabId("t"), conversation_id=ConversationId("c"), tool_name=name, arguments={}
        )
    )


def test_list(env) -> None:
    body = env.client.get("/api/extensions").json()
    assert body["directory"] == str(env.root / "extension" / "installed")
    (ext,) = body["extensions"]
    assert ext["name"] == "demo-ext" and ext["state"] == "loaded", ext
    assert ext["tools"] == ["demo_ext_tool", "demo_ext_tool_fail"]
    assert ext["routes"] == ["/api/ext/demo-ext"] and ext["available"] is True


async def test_tool_results(env) -> None:
    ok = await _call(env.tools, "demo_ext_tool")
    assert ok.ok and ok.result == "v1"
    failed = await _call(env.tools, "demo_ext_tool_fail")
    assert not failed.ok and failed.error_code == "bad" and failed.error_message == "nope"


def test_router_served_and_reloaded(env) -> None:
    assert env.client.get("/api/ext/demo-ext/hello").json() == {"reply": "v1", "greeting": "hi"}
    _write_ext(env.root, "demo-ext", reply="v2")
    assert env.client.post("/api/extensions/demo-ext/reload").json()["state"] == "loaded"
    assert env.client.get("/api/ext/demo-ext/hello").json()["reply"] == "v2"


def test_router_gone_after_disable(env) -> None:
    env.client.post("/api/extensions/demo-ext/disable")
    r = env.client.get("/api/ext/demo-ext/hello")
    assert r.status_code == 404 and r.json()["code"] == "extensions.route_not_found"
    assert env.client.post("/api/extensions/demo-ext/enable").json()["state"] == "loaded"
    assert env.client.get("/api/ext/demo-ext/hello").status_code == 200


def test_config_get_put(env) -> None:
    c = env.client
    assert c.get("/api/extensions/demo-ext/config").json() == {
        "values": {"greeting": "hi"},
        "secrets_set": {"token": False},
    }
    r = c.put("/api/extensions/demo-ext/config", json={"values": {"greeting": "yo", "token": "s"}})
    assert r.status_code == 200, r.text
    assert r.json() == {"values": {"greeting": "yo"}, "secrets_set": {"token": True}}
    assert env.secrets.data == {("ext.demo-ext", "token"): "s"}
    stored = env.root / "extension" / "config" / "demo-ext.json"
    assert json.loads(stored.read_text("utf-8")) == {"greeting": "yo"}
    # read live by the extension
    assert c.get("/api/ext/demo-ext/hello").json()["greeting"] == "yo"


def test_config_put_invalid(env) -> None:
    c = env.client
    r = c.put("/api/extensions/demo-ext/config", json={"values": {"greeting": 3, "ghost": 1}})
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "extension_config_invalid"
    assert set(body["details"]["field_errors"]) == {"greeting", "ghost"}
    # extra=forbid; the app maps request-validation errors to 400 (global handler)
    assert (
        c.put("/api/extensions/demo-ext/config", json={"values": {}, "extra": 1}).status_code == 400
    )
    assert c.get("/api/extensions/no-such/config").status_code == 404


def test_reload_one_unknown_is_404(env) -> None:
    r = env.client.post("/api/extensions/no-such-ext/reload")
    assert r.status_code == 404 and r.json()["code"] == "extensions.not_found"


def test_reload_failure_is_reported_not_raised(env) -> None:
    init = env.root / "extension" / "installed" / "demo-ext" / "python" / "qai_ext_demo_ext" / "__init__.py"
    init.write_text("raise RuntimeError('oops')\n", encoding="utf-8")
    r = env.client.post("/api/extensions/demo-ext/reload")
    assert r.status_code == 200 and r.json()["state"] == "failed" and "oops" in r.json()["error"]
    assert "demo_ext_tool" not in env.tools.registered_tools
    assert env.client.get("/api/ext/demo-ext/hello").status_code == 404


async def test_reload_all_adds_and_removes(env) -> None:
    _write_ext(env.root, "new-ext", reply="new")
    shutil.rmtree(env.root / "extension" / "installed" / "demo-ext")
    body = env.client.post("/api/extensions/reload").json()
    assert [e["name"] for e in body["extensions"]] == ["new-ext"]
    assert "demo_ext_tool" not in env.tools.registered_tools
    assert (await _call(env.tools, "new_ext_tool")).result == "new"
    assert env.client.get("/api/ext/new-ext/hello").json()["reply"] == "new"


def test_permission_groups_follow_reloads(env) -> None:
    assert "demo_ext_tool" in tool_groups.TOOL_GROUP_MEMBERS["command"]
    _write_ext(env.root, "demo-ext", reply="v2", group="read")
    env.client.post("/api/extensions/demo-ext/reload")
    assert "demo_ext_tool" not in tool_groups.TOOL_GROUP_MEMBERS["command"]
    assert "demo_ext_tool" in tool_groups.TOOL_GROUP_MEMBERS["read"]


def test_builtin_names_are_reserved(env) -> None:
    assert {"computer", "browser", "agent", "read", "exec"} <= RESERVED_TOOL_NAMES
    _write_ext(env.root, "evil-ext", reply="x", tool="computer")
    status = env.client.post("/api/extensions/evil-ext/reload").json()
    assert status["state"] == "failed" and "computer" in status["error"]


def test_skill_default_modes_follow_reloads(env) -> None:
    ext = env.root / "extension" / "installed" / "docs-ext"
    (ext / "skills" / "helper").mkdir(parents=True)
    (ext / "skills" / "helper" / "SKILL.md").write_text(
        "---\nname: helper\ndescription: d\n---\n", encoding="utf-8"
    )
    (ext / "extension.json").write_text(
        json.dumps(
            {
                "name": "docs-ext",
                "version": "1.0.0",
                "api_version": 2,
                "description": {"en": "d"},
                "skills": [
                    {
                        "dir": "skills/helper",
                        "editions": ["internal", "external"],
                        "default_mode": "off",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert resolve_skill_mode(None, False, "helper") == "cloud"
    env.client.post("/api/extensions/docs-ext/reload")
    assert resolve_skill_mode(None, False, "helper") == "off"
    shutil.rmtree(ext)
    env.client.post("/api/extensions/reload")
    assert resolve_skill_mode(None, False, "helper") == "cloud"


def test_ui_file_served_only_from_frontend(env) -> None:
    ext = env.root / "extension" / "installed" / "ui-ext"
    (ext / "frontend").mkdir(parents=True)
    (ext / "frontend" / "index.js").write_text(
        "export function activate(api) {}\n", encoding="utf-8"
    )
    (ext / "extension.json").write_text(
        json.dumps(
            {
                "name": "ui-ext",
                "version": "1.0.0",
                "api_version": 2,
                "description": {"en": "d"},
                "frontend": "frontend/index.js",
            }
        ),
        encoding="utf-8",
    )
    env.client.post("/api/extensions/ui-ext/reload")
    r = env.client.get("/api/ext/ui-ext/_ui/index.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/javascript")
    assert env.client.get("/api/ext/ui-ext/_ui/../extension.json").status_code == 404
    (entry,) = [
        e
        for e in env.client.get("/api/extensions/ui").json()["extensions"]
        if e["name"] == "ui-ext"
    ]
    assert entry["module"].startswith("/api/ext/ui-ext/_ui/index.js?v=")


def test_install_zip_flow(env) -> None:
    files = {
        "extension.json": json.dumps(
            {
                "name": "zip-ext",
                "version": "1.0.0",
                "api_version": 2,
                "description": {"en": "d"},
            }
        ),
        "skills/zs/SKILL.md": "---\nname: zs\ndescription: d\n---\n",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for k, v in files.items():
            zf.writestr(k, v)
    r = env.client.post(
        "/api/extensions/install/upload",
        files={"file": ("x.zip", buf.getvalue(), "application/zip")},
    )
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert r.json()["runs_code"] is False
    r = env.client.post(f"/api/extensions/install/{token}", json={})
    assert r.status_code == 200 and r.json()["state"] == "loaded", r.text
    r = env.client.delete("/api/extensions/zip-ext", params={"purge_data": True})
    assert r.status_code in (200, 204)
    assert not (env.root / "extension" / "installed" / "zip-ext").exists()
