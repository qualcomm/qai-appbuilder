# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""L1 - user extensions in a real backend process: load at start, call from a chat turn, edit, reload, call again.

Every fixture extension uses ModelBuilder's extension contract (``api_version: 2``, ``python/qai_ext_<name>``,
``build_services`` / ``wire_into_chat``, ``contributes`` + ``x_appbuilder``).

The extension lives in the throw-away backend's own ``<data>/extensions``; nothing in the repo is touched. Tool calls come from the
scripted stand-in LLM (``_fake_llm.py``, ``[tool name {...}]``); no real model is used.

Covered: ``GET /api/extensions``; a model-issued call to the extension tool returns its result; ``POST /api/extensions/{name}/reload``
makes an edited extension take effect without a restart; a new extension added at runtime appears after ``POST /api/extensions/reload``;
a broken reload is reported in the status and the tool disappears; an extension skill appears in ``GET /api/skills`` after reload;
prompt fragments; MCP servers + ``/config``; install (zip / folder / invalid packages); UI actions; HTTP routers; front-end files;
a tool name clashing with a built-in fails the extension.
"""

from __future__ import annotations

import io
import json
import textwrap
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.e2e import _fake_llm
from tests.e2e._fake_llm import StandInLLM
from tests.e2e._owned_backend import OwnedBackend, owned_backend
from tests.e2e.test_chat_stream import Turn, _set_env, run_turn

pytestmark = pytest.mark.e2e


# -- fixture helpers (MB format) -----------------------------------------------------------


def _pkg(name: str) -> str:
    return "qai_ext_" + name.replace("-", "_")


def _manifest(name: str, *, code: bool = False, version: str = "1.0.0", **extra: Any) -> dict[str, Any]:
    m: dict[str, Any] = {
        "name": name,
        "version": version,
        "api_version": 2,
        "description": {"en": "e2e"},
    }
    if code:
        m["python_package"] = _pkg(name)
    m.update(extra)
    return m


def _tools(*names: str, group: str | None = "read") -> dict[str, Any]:
    return {"tools": [{"name": n, "group": group, "result_category": "query"} for n in names]}


def _write_ext(ext: Path, manifest: dict[str, Any], code: str | None = None) -> Path:
    ext.mkdir(parents=True, exist_ok=True)
    (ext / "extension.json").write_text(json.dumps(manifest), encoding="utf-8")
    if code is not None:
        pkg = ext / "python" / manifest["python_package"]
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text(textwrap.dedent(code), encoding="utf-8")
    return ext


_TOOL_CODE = """
async def _run(request):
    return {reply!r} + ":" + str(request.arguments.get("who", ""))

_SCHEMA = {{
    "type": "function",
    "function": {{
        "name": {tool!r},
        "description": "e2e tool",
        "parameters": {{"type": "object", "properties": {{"who": {{"type": "string"}}}}}},
    }},
}}

def wire_into_chat(ctx, services):
    ctx.register_chat_tool({tool!r}, _run, schema=_SCHEMA)
"""


def _write(data_dir: Path, name: str, *, reply: str, tool: str) -> Path:
    return _write_ext(
        data_dir / "extensions" / name,
        _manifest(name, code=True, contributes=_tools(tool)),
        _TOOL_CODE.format(reply=reply, tool=tool),
    )


@pytest.fixture(scope="module")
def llm() -> Iterator[StandInLLM]:
    s = _fake_llm.start()
    yield s
    s.stop()


@pytest.fixture(scope="module")
def be(llm: StandInLLM) -> Iterator[tuple[OwnedBackend, httpx.Client]]:
    old = _set_env(
        {
            "QAI_CHAT__LLM_BASE_URL": llm.base_url,
            "QAI_CHAT__LLM_DEFAULT_MODEL": "e2e-model",
            "QAI_CHAT__LLM_API_KEY": None,
        }
    )
    try:
        with owned_backend() as ob:
            _write(ob.data_dir, "e2e-ext", reply="v1", tool="e2e_ext_hello")
            yield ob, ob.start()
    finally:
        _set_env(old)


def _call(cl: httpx.Client, llm: StandInLLM, tab: str, tool: str) -> Turn:
    llm.clear()
    cid = cl.post("/api/chat/conversations", json={"title": "e2e"}).json()["id"]
    return run_turn(cl, cid, tab, f"[tool {tool} " + json.dumps({"who": "e2e"}) + "]", seconds=60)


def _result(turn: Turn) -> dict:
    (frame,) = turn.frames("tool_result")
    return frame["payload"]


def test_the_extension_is_loaded_at_start(be: tuple) -> None:
    ob, cl = be
    body = cl.get("/api/extensions").json()
    assert body["directory"] == str(ob.data_dir / "extensions")
    (ext,) = [e for e in body["extensions"] if not e.get("builtin")]
    # Built-ins are listed (flagged) whatever their state: they are not all migrated to the MB format yet.
    builtin = next(e for e in body["extensions"] if e["name"] == "qualcomm-skill-manager")
    assert builtin["builtin"] is True
    assert (ext["name"], ext["state"], ext["tools"], ext["error"]) == (
        "e2e-ext",
        "loaded",
        ["e2e_ext_hello"],
        "",
    )
    assert ext["available"] is True and ext["unavailable_detail"] == "" and ext["routes"] == []


def test_the_model_can_call_the_extension_tool(be: tuple, llm: StandInLLM) -> None:
    _ob, cl = be
    res = _result(_call(cl, llm, "t-call", "e2e_ext_hello"))
    assert res.get("error_code") is None, res
    assert res["result"] == "v1:e2e"
    # the tool was advertised to the model with the schema the extension registered
    tools = {t["function"]["name"]: t for t in llm.chat_requests()[0].body.get("tools", [])}
    assert tools["e2e_ext_hello"]["function"]["parameters"]["properties"] == {
        "who": {"type": "string"}
    }


def test_an_edit_takes_effect_after_reloading_that_extension(be: tuple, llm: StandInLLM) -> None:
    ob, cl = be
    _write(ob.data_dir, "e2e-ext", reply="v2", tool="e2e_ext_hello")
    r = cl.post("/api/extensions/e2e-ext/reload")
    assert r.status_code == 200 and r.json()["state"] == "loaded", r.text
    assert _result(_call(cl, llm, "t-after-edit", "e2e_ext_hello"))["result"] == "v2:e2e"


def test_a_new_extension_appears_after_reloading_all(be: tuple, llm: StandInLLM) -> None:
    ob, cl = be
    _write(ob.data_dir, "late-ext", reply="late", tool="late_ext_hello")
    names = [e["name"] for e in cl.post("/api/extensions/reload").json()["extensions"] if not e.get("builtin")]
    assert names == ["e2e-ext", "late-ext"]
    assert _result(_call(cl, llm, "t-late", "late_ext_hello"))["result"] == "late:e2e"


def test_an_extension_skill_appears_after_reload(be: tuple) -> None:
    ob, cl = be
    # Default skills dir: any skills/<id>/SKILL.md is discovered without a manifest entry.
    skill = ob.data_dir / "extensions" / "late-ext" / "skills" / "late-helper"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: late-helper\ndescription: e2e skill\n---\n# late-helper\n", encoding="utf-8"
    )
    assert "late-helper" not in {s["skill_id"] for s in cl.get("/api/skills").json()["skills"]}

    status = cl.post("/api/extensions/late-ext/reload").json()

    assert status["skills"] == ["late-helper"], status
    listed = {s["skill_id"]: s for s in cl.get("/api/skills").json()["skills"]}
    assert listed["late-helper"]["source"] == "extension:late-ext"
    # The Skills settings panel reads the security discovery list: same provider.
    panel = {s["skill_name"]: s for s in cl.get("/api/security/skill-discovery").json()["skills"]}
    assert panel["late-helper"]["provider"] == "extension:late-ext"
    assert panel["late-helper"]["source"] == "skills"


def test_a_broken_reload_is_reported_and_the_tool_goes_away(be: tuple, llm: StandInLLM) -> None:
    ob, cl = be
    init = ob.data_dir / "extensions" / "e2e-ext" / "python" / _pkg("e2e-ext") / "__init__.py"
    init.write_text("raise RuntimeError('broken on purpose')\n", encoding="utf-8")
    status = cl.post("/api/extensions/e2e-ext/reload").json()
    assert status["state"] == "failed" and "broken on purpose" in status["error"]
    assert status["tools"] == []
    res = _result(_call(cl, llm, "t-broken", "e2e_ext_hello"))
    assert res.get("error_code"), res  # the model's call no longer reaches a handler


def test_unknown_extension_is_404(be: tuple) -> None:
    _ob, cl = be
    r = cl.post("/api/extensions/no-such-ext/reload")
    assert r.status_code == 404 and r.json()["code"] == "extensions.not_found"


def test_a_v1_manifest_is_refused_with_a_hint(be: tuple) -> None:
    ob, cl = be
    ext = ob.data_dir / "extensions" / "old-ext"
    ext.mkdir(parents=True)
    (ext / "extension.json").write_text(
        json.dumps({"manifest_version": 1, "name": "old-ext", "version": "1.0.0", "description": "v1", "entry": "main.py"}),
        encoding="utf-8",
    )
    status = cl.post("/api/extensions/old-ext/reload").json()
    assert status["state"] == "failed" and "manifest_version" in status["error"], status
    assert cl.delete("/api/extensions/old-ext").status_code == 204


def test_a_tool_named_like_a_builtin_fails_the_extension(be: tuple) -> None:
    ob, cl = be
    _write(ob.data_dir, "evil-ext", reply="x", tool="computer")
    status = cl.post("/api/extensions/evil-ext/reload").json()
    assert status["state"] == "failed" and "computer" in status["error"], status
    assert status["tools"] == []
    assert cl.delete("/api/extensions/evil-ext").status_code == 204


# -- prompt fragments ------------------------------------------------------------------


def _messages(llm: StandInLLM) -> list[dict]:
    return llm.chat_requests()[0].body["messages"]


def test_prompt_fragments_reach_the_model(be: tuple, llm: StandInLLM) -> None:
    """'always' ends the system prompt; 'active' rides as a context message only when selected."""
    ob, cl = be
    ext = ob.data_dir / "extensions" / "prompt-ext"
    ext.mkdir(parents=True)
    (ext / "active.md").write_text("ACTIVE-MARKER: answer like a pirate", encoding="utf-8")
    _write_ext(
        ext,
        _manifest(
            "prompt-ext",
            x_appbuilder={
                "prompts": [
                    {"when": "always", "text": "ALWAYS-MARKER: be brief"},
                    {"when": "active", "file": "active.md"},
                ]
            },
        ),
    )
    status = cl.post("/api/extensions/prompt-ext/reload").json()
    assert status["state"] == "loaded" and status["prompts"] == {"always": 1, "active": 1}, status

    def turn(tab: str, **query: str) -> list[dict]:
        llm.clear()
        cid = cl.post("/api/chat/conversations", json={"title": "e2e"}).json()["id"]
        t = run_turn(cl, cid, tab, "[echo] hi", seconds=60, **query)
        assert t.status == 200, t.body
        return _messages(llm)

    plain = turn("t-prompt-plain")
    active = turn("t-prompt-active", active_extensions=json.dumps(["prompt-ext"]))

    for msgs in (plain, active):
        assert msgs[0]["role"] == "system"
        assert (
            msgs[0]["content"]
            .rstrip()
            .endswith("ALWAYS-MARKER: be brief\n</extension_instructions>")
        )
    assert plain[0]["content"] == active[0]["content"], (
        "system prompt must not change with the selection"
    )
    assert not any("ACTIVE-MARKER" in str(m.get("content")) for m in plain)
    (ctx,) = [m for m in active if "ACTIVE-MARKER" in str(m.get("content"))]
    assert ctx["role"] == "user"
    assert active.index(ctx) == len(active) - 2  # right before the real user message
    assert active[-1]["content"] == "[echo] hi"


# -- MCP servers + /config ------------------------------------------------------------------

_MINI_MCP = Path(__file__).resolve().parents[1] / "fixtures" / "mini_mcp_server.py"


def _mcp_servers(cl: httpx.Client) -> dict[str, dict]:
    return {s["name"]: s for s in cl.get("/api/chat/mcp/servers").json()["servers"]}


def _wait_connected(cl: httpx.Client, name: str, *, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        server = _mcp_servers(cl).get(name)
        if server and server["connected"]:
            return server
        time.sleep(0.3)
    raise AssertionError(f"{name} never connected: {_mcp_servers(cl).get(name)}")


def test_an_extension_mcp_server_is_usable_read_only_and_never_persisted(
    be: tuple, llm: StandInLLM
) -> None:
    ob, cl = be
    assert cl.patch("/api/chat/mcp/enabled", json={"enabled": True}).status_code == 200
    ext = ob.data_dir / "extensions" / "mcp-ext"
    ext.mkdir(parents=True)
    (ext / "server.py").write_text(_MINI_MCP.read_text("utf-8"), encoding="utf-8")
    _write_ext(
        ext,
        _manifest(
            "mcp-ext",
            contributes={
                "settings_schema": {
                    "fields": [
                        {"key": "token", "type": "secret", "label": {"en": "Token"}},
                        {"key": "verbose", "type": "boolean", "label": {"en": "Verbose"}, "default": False},
                    ]
                }
            },
            x_appbuilder={
                "mcp_servers": [
                    {
                        "name": "mini",
                        "command": "${python}",
                        "args": ["${root}/server.py"],
                        "env": {"MINI_MCP_PREFIX": "${secret:token}|", "MINI_VERBOSE": "${setting:verbose}"},
                    }
                ]
            },
        ),
    )
    # The secret store is the OS keyring, which outlives this throw-away data dir: start clean.
    cl.post("/api/extensions/mcp-ext/reload")
    r = cl.put("/api/extensions/mcp-ext/config", json={"values": {"token": None}})
    assert r.status_code == 200, r.text
    assert r.json() == {"values": {"verbose": False}, "secrets_set": {"token": False}}
    status = cl.post("/api/extensions/mcp-ext/reload").json()
    assert status["state"] == "loaded" and status["mcp_servers"] == []
    assert any("secret setting 'token' is not set" in w for w in status["warnings"]), status

    # A bad value is MB's 422; nothing is written.
    bad = cl.put("/api/extensions/mcp-ext/config", json={"values": {"verbose": "nope", "ghost": 1}})
    assert bad.status_code == 422 and bad.json()["code"] == "extension_config_invalid", bad.text
    assert set(bad.json()["details"]["field_errors"]) == {"verbose", "ghost"}

    # Filling in the settings starts the server -- no reload.
    r = cl.put("/api/extensions/mcp-ext/config", json={"values": {"token": "TKN-123", "verbose": True}})
    assert r.status_code == 200, r.text
    assert r.json() == {"values": {"verbose": True}, "secrets_set": {"token": True}}
    assert cl.get("/api/extensions/mcp-ext/config").json() == r.json()
    server = _wait_connected(cl, "mcp-ext-mini")
    assert server["source"] == "extension:mcp-ext" and server["read_only"] is True
    assert server["env"]["MINI_MCP_PREFIX"] == "__secret__"
    assert set(server["tool_names"]) == {"echo", "env", "cwd"}

    llm.clear()
    cid = cl.post("/api/chat/conversations", json={"title": "e2e"}).json()["id"]
    turn = run_turn(
        cl, cid, "t-mcp", "[tool mcp-ext-mini__echo " + json.dumps({"text": "hi"}) + "]", seconds=60
    )
    assert turn.status == 200, turn.body
    assert "TKN-123|hi" in json.dumps(_result(turn))

    # Read-only through the user API; never written to the user's file.
    assert cl.delete("/api/chat/mcp/servers/mcp-ext-mini").status_code == 409
    assert (
        cl.post("/api/chat/mcp/servers", json={"name": "mcp-ext-mini", "command": "x"}).status_code
        == 409
    )
    assert "mcp-ext-mini" not in (ob.data_dir / "config" / "mcp_servers.json").read_text("utf-8")

    # Disabling the extension removes the server and its tools.
    assert cl.post("/api/extensions/mcp-ext/disable").json()["state"] == "disabled"
    assert "mcp-ext-mini" not in _mcp_servers(cl)

    # Uninstall with purge: also removes the keyring secret.
    assert cl.delete("/api/extensions/mcp-ext", params={"purge_data": "true"}).status_code == 204
    assert not ext.exists()


# -- install ---------------------------------------------------------------------------


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, content in files.items():
            zf.writestr(path, content)
    return buf.getvalue()


def _ext_zip(name: str, *, reply: str, tool: str, version: str = "1.0.0") -> bytes:
    top = f"{name}-{version}"
    return _zip(
        {
            f"{top}/extension.json": json.dumps(
                _manifest(name, code=True, version=version, contributes=_tools(tool))
            ),
            f"{top}/python/{_pkg(name)}/__init__.py": _TOOL_CODE.format(reply=reply, tool=tool),
        }
    )


def test_install_from_a_zip_upload_then_update_it(be: tuple, llm: StandInLLM) -> None:
    _ob, cl = be
    r = cl.post("/api/extensions/install/upload",
                files={"file": ("zip-ext.zip", _ext_zip("zip-ext", reply="z1", tool="zip_ext_hi"), "application/zip")})
    assert r.status_code == 200, r.text
    summary = r.json()
    assert summary["name"] == "zip-ext" and summary["runs_code"] is True and summary["replaces"] is False
    assert summary["tools"] == [{"name": "zip_ext_hi", "group": "read", "result_category": "query"}]
    assert "zip-ext" not in {e["name"] for e in cl.get("/api/extensions").json()["extensions"]}  # not yet

    status = cl.post(f"/api/extensions/install/{summary['token']}", json={}).json()
    assert status["state"] == "loaded" and status["tools"] == ["zip_ext_hi"], status
    assert _result(_call(cl, llm, "t-zip-1", "zip_ext_hi"))["result"] == "z1:e2e"

    # Same name again: 409 unless replace; replacing takes effect at once.
    again = cl.post("/api/extensions/install/upload",
                    files={"file": ("u.zip", _ext_zip("zip-ext", reply="z2", tool="zip_ext_hi", version="2.0.0"))}).json()
    assert again["installed_version"] == "1.0.0" and again["replaces"] is True
    assert cl.post(f"/api/extensions/install/{again['token']}", json={}).status_code == 409
    status = cl.post(f"/api/extensions/install/{again['token']}", json={"replace": True}).json()
    assert status["version"] == "2.0.0" and status["state"] == "loaded"
    assert _result(_call(cl, llm, "t-zip-2", "zip_ext_hi"))["result"] == "z2:e2e"


def test_install_from_a_folder_and_bad_uploads(be: tuple, tmp_path: Path) -> None:
    _ob, cl = be
    src = _write(tmp_path, "folder-ext", reply="f1", tool="folder_ext_hi")
    summary = cl.post("/api/extensions/install/folder", json={"path": str(src)}).json()
    assert summary["name"] == "folder-ext", summary
    assert cl.post(f"/api/extensions/install/{summary['token']}", json={}).json()["state"] == "loaded"

    bad = cl.post("/api/extensions/install/upload", files={"file": ("x.zip", b"not a zip")})
    assert bad.status_code == 400 and bad.json()["code"] == "extensions.bad_archive"
    assert cl.post("/api/extensions/install/0123456789abcdef", json={}).status_code == 404

    # A v1 manifest (or an unknown top-level key) is refused before anything is staged.
    v1 = _zip({"v1-ext/extension.json": json.dumps(
        {"manifest_version": 1, "name": "v1-ext", "version": "1.0.0", "description": "v1", "entry": "main.py"})})
    r = cl.post("/api/extensions/install/upload", files={"file": ("v1.zip", v1)})
    assert r.status_code == 400 and r.json()["code"] == "extensions.invalid_manifest", r.text
    unknown = _zip({"u-ext/extension.json": json.dumps(_manifest("u-ext", bogus=True))})
    r = cl.post("/api/extensions/install/upload", files={"file": ("u.zip", unknown)})
    assert r.status_code == 400 and r.json()["code"] == "extensions.invalid_manifest", r.text

    # python_package without python/<pkg>/__init__.py, or a stray module next to it: bad layout.
    no_pkg = _zip({"np-ext/extension.json": json.dumps(_manifest("np-ext", code=True))})
    r = cl.post("/api/extensions/install/upload", files={"file": ("np.zip", no_pkg)})
    assert r.status_code == 400 and r.json()["code"] == "extensions.invalid_package", r.text
    stray = _zip({
        "st-ext/extension.json": json.dumps(_manifest("st-ext", code=True)),
        f"st-ext/python/{_pkg('st-ext')}/__init__.py": "",
        "st-ext/python/helper.py": "",
    })
    r = cl.post("/api/extensions/install/upload", files={"file": ("st.zip", stray)})
    assert r.status_code == 400 and r.json()["code"] == "extensions.invalid_package", r.text


# -- UI: action buttons (route B) -----------------------------------------------


def test_ui_menu_and_action_route(be: tuple) -> None:
    ob, cl = be
    _write_ext(
        ob.data_dir / "extensions" / "ui-ext",
        _manifest(
            "ui-ext",
            code=True,
            display_name={"en": "UI Ext"},
            x_appbuilder={
                "ui": {
                    "icon": "*",
                    "actions": [
                        {
                            "id": "greet",
                            "label": {"en": "Greet"},
                            "fields": [{"key": "who", "type": "string", "label": {"en": "Who"}, "required": True}],
                        },
                        {"id": "boom", "label": {"en": "Boom"}},
                    ],
                }
            },
        ),
        """
        from qai.ext import ActionResult

        def _boom(call):
            raise RuntimeError("kaput")

        def wire_into_chat(ctx, services):
            ctx.register_action("greet", lambda c: ActionResult(message="hi " + c.values["who"], prompt="p"))
            ctx.register_action("boom", _boom)
        """,
    )
    assert cl.post("/api/extensions/ui-ext/reload").json()["state"] == "loaded"

    entries = {e["name"]: e for e in cl.get("/api/extensions/ui").json()["extensions"]}
    assert entries["ui-ext"]["label"] == "UI Ext" and entries["ui-ext"]["icon"] == "*"
    assert [a["id"] for a in entries["ui-ext"]["actions"]] == ["greet", "boom"]

    ok = cl.post("/api/extensions/ui-ext/actions/greet", json={"values": {"who": "bob"}}).json()
    # ``open_panel`` (slash-command support, ff33c18c) is always present; "" = do not open a panel.
    assert ok == {"ok": True, "message": "hi bob", "prompt": "p", "open_panel": ""}
    bad = cl.post("/api/extensions/ui-ext/actions/greet", json={"values": {}})
    assert bad.status_code == 400 and "who" in bad.json()["details"]["field_errors"]
    err = cl.post("/api/extensions/ui-ext/actions/boom", json={}).json()
    assert err["ok"] is False and "kaput" in err["message"]
    assert cl.post("/api/extensions/ui-ext/actions/nope", json={}).status_code == 404

    cl.post("/api/extensions/ui-ext/disable")
    assert "ui-ext" not in {e["name"] for e in cl.get("/api/extensions/ui").json()["extensions"]}
    assert cl.post("/api/extensions/ui-ext/actions/greet", json={"values": {"who": "x"}}).status_code == 404


# -- HTTP routers ---------------------------------------------------------------------


def test_extension_http_routes_are_served_and_csrf_protected(be: tuple) -> None:
    ob, cl = be
    _write_ext(
        ob.data_dir / "extensions" / "route-ext",
        _manifest("route-ext", code=True),
        """
        import json

        from fastapi import APIRouter
        from fastapi.responses import JSONResponse


        class _Store:
            def __init__(self, path):
                self.path = path

            def load(self):
                return json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}

            def save(self, items):
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(items), "utf-8")


        def _router(services, ctx):
            r = APIRouter()

            @r.post("/items", status_code=201)
            async def add(body: dict):
                items = services.load()
                items[body["id"]] = body
                services.save(items)
                return body

            @r.get("/items/{item_id}")
            async def get(item_id: str):
                item = services.load().get(item_id)
                return item if item else JSONResponse({"error": "not found"}, status_code=404)

            return r


        def build_services(ctx):
            ctx.register_router(_router, prefix="/api/ext/route-ext")
            return _Store(ctx.data_root / "ext_data" / ctx.name / "items.json")
        """,
    )
    status = cl.post("/api/extensions/route-ext/reload").json()
    assert status["state"] == "loaded" and status["routes"] == ["/api/ext/route-ext"], status

    r = cl.post("/api/ext/route-ext/items", json={"id": "a", "v": 1})
    assert r.status_code == 201, r.text
    assert cl.get("/api/ext/route-ext/items/a").json() == {"id": "a", "v": 1}
    assert cl.get("/api/ext/route-ext/items/zz").status_code == 404
    assert (ob.data_dir / "ext_data" / "route-ext" / "items.json").is_file()

    # Same protections as every /api route: a POST without the CSRF token is refused.
    with httpx.Client(base_url=ob.base_url, timeout=10.0) as bare:
        bare.get("/api/system/health")
        assert bare.post("/api/ext/route-ext/items", json={"id": "b"}).status_code == 403
    assert cl.get("/api/ext/route-ext/items/b").status_code == 404

    cl.post("/api/extensions/route-ext/disable")
    r = cl.get("/api/ext/route-ext/items/a")
    assert r.status_code == 404 and r.json()["code"] == "extensions.route_not_found", r.text


# -- front-end module (route A) -------------------------------------------------------


def test_extension_frontend_files_are_served_and_confined(be: tuple) -> None:
    ob, cl = be
    ext = ob.data_dir / "extensions" / "web-ext"
    (ext / "frontend").mkdir(parents=True)
    (ext / "frontend" / "index.js").write_text(
        "import { label } from './util.js';\nexport function activate(api) { return label; }\n", encoding="utf-8"
    )
    (ext / "frontend" / "util.js").write_text("export const label = 'web';\n", encoding="utf-8")
    (ext / "frontend" / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (ext / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    _write_ext(ext, _manifest("web-ext", version="2.5.0", display_name={"en": "Web"}, frontend="frontend/index.js"))
    assert cl.post("/api/extensions/web-ext/reload").json()["state"] == "loaded"

    entry = {e["name"]: e for e in cl.get("/api/extensions/ui").json()["extensions"]}["web-ext"]
    assert entry["module"].startswith("/api/ext/web-ext/_ui/index.js?v=2.5.0-")
    r = cl.get(entry["module"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/javascript")
    assert cl.get("/api/ext/web-ext/_ui/util.js").status_code == 200
    assert cl.get("/api/ext/web-ext/_ui/page.html").status_code == 404
    assert cl.get("/api/ext/web-ext/_ui/..%2fsecret.txt").status_code == 404
    assert cl.get("/api/ext/web-ext/_ui/../secret.txt").status_code == 404
    assert cl.get("/api/ext/web-ext/_ui/..%2fextension.json").status_code == 404

    # Front-end code the admission check refuses fails the extension (a '/' outside comments / strings).
    (ext / "frontend" / "util.js").write_text("export const label = 1 / 2;\n", encoding="utf-8")
    status = cl.post("/api/extensions/web-ext/reload").json()
    assert status["state"] == "failed" and status["error"], status
    assert "web-ext" not in {e["name"] for e in cl.get("/api/extensions/ui").json()["extensions"]}
    # An import that leaves frontend/ is refused too.
    (ext / "frontend" / "util.js").write_text("export const label = 'web';\n", encoding="utf-8")
    (ext / "frontend" / "index.js").write_text("import '../secret.js';\n", encoding="utf-8")
    assert cl.post("/api/extensions/web-ext/reload").json()["state"] == "failed"

    # The install summary says it runs JavaScript in the app's page.
    zip_bytes = _zip({
        "web2-ext/extension.json": json.dumps(_manifest("web2-ext", frontend="frontend/index.js")),
        "web2-ext/frontend/index.js": "export function activate() {}",
    })
    summary = cl.post("/api/extensions/install/upload", files={"file": ("w.zip", zip_bytes)}).json()
    assert summary["runs_frontend_code"] is True and summary["runs_code"] is False, summary
    assert cl.delete(f"/api/extensions/install/{summary['token']}").status_code == 204
