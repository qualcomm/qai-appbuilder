# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Built-in ``qualcomm-package-manager``: loaded through the real extension host.

No test talks to Qualcomm. The QSC client is replaced by a fake that records what it was
asked, so these tests prove the SAFETY properties of the extension, not the QSC service:

* no tool can reach a write or confirm one: QSC changes only through the Submit SR dialog's
  routes (check, then confirm), once, before the check expires;
* the API key, proxy and TLS setting are read live from the host and never logged.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import shutil
import sys
import threading
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qai.ext import ExtensionError, RouteRequest
from qai.platform.user_extensions import (
    UserExtensionHost,
    call_handler,
    module_name_for,
    run_action,
)

ROOT = Path(__file__).resolve().parents[3]
EXT = ROOT / "factory" / "extensions" / "qualcomm-package-manager"
NAME = "qualcomm-package-manager"
KEY = "qsc-key-SECRET-0123456789"
PROXY = "http://user:proxy-pass@proxy.example:8080"


class Sink:
    def __init__(self) -> None:
        self.tools: dict[str, tuple[Any, Any]] = {}

    def tool_names(self) -> frozenset[str]:
        return frozenset(self.tools)

    def register(self, name, handler, *, schema) -> None:
        self.tools[name] = (handler, schema)

    def unregister(self, name) -> None:
        self.tools.pop(name, None)

    def handler_for(self, name):
        return self.tools.get(name, (None,))[0]


class SecretStore:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get(self, service, key):
        return self.data[(service, key)]

    def set(self, service, key, value) -> None:
        self.data[(service, key)] = value

    def delete(self, service, key) -> None:
        del self.data[(service, key)]

    def list_keys(self, service):
        return [k for s, k in self.data if s == service]

    def exists(self, service, key) -> bool:
        return (service, key) in self.data


class Env:
    """What the host would inject; tests change it between calls."""

    def __init__(self) -> None:
        self.settings: dict[str, Any] = {}
        self.proxy: str | None = None
        self.verify = True


@pytest.fixture
def world(tmp_path: Path):
    scan = tmp_path / "extensions"
    scan.mkdir()
    builtin = tmp_path / "builtin"
    shutil.copytree(EXT, builtin / NAME, ignore=shutil.ignore_patterns("__pycache__"))
    prefix = module_name_for(NAME)
    before = {k for k in sys.modules if k == prefix or k.startswith(prefix + ".")}
    sink, store, env = Sink(), SecretStore(), Env()
    host = UserExtensionHost(
        scan,
        sink,
        data_root=tmp_path,
        builtin_root=builtin,
        secret_store=store,
        stored_settings=lambda _n: env.settings,
        proxy_url=lambda: env.proxy,
        ssl_verify=lambda: env.verify,
    )
    host.load_all()
    try:
        yield SimpleNamespace(host=host, sink=sink, store=store, env=env, tmp=tmp_path)
    finally:
        host.unload_all()
        for key in list(sys.modules):
            if (key == prefix or key.startswith(prefix + ".")) and key not in before:
                sys.modules.pop(key, None)


def pkg(world, module: str):
    """A submodule of the loaded extension (the same module objects the tools use)."""
    return sys.modules[f"{module_name_for(NAME)}.{module}"]


def call(world, tool: str, conversation: str = "c1", **arguments):
    req = SimpleNamespace(
        arguments=arguments, tool_name=tool, conversation_id=conversation, tab_id="t"
    )
    return asyncio.run(world.sink.tools[tool][0](req))


def press(world, action: str, conversation: str = "c1", values: dict | None = None):
    decl, handler = world.host.action_handler(NAME, action)
    return asyncio.run(
        run_action(decl, handler, values or {}, conversation_id=conversation, tab_id="t")
    )


# ---- a fake QSC, so no test goes near the network ----------------------------------------


class FakeQsc:
    """Records every request; answers the few endpoints the write path uses."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.created_sr = 0
        self.added: list[list[int]] = []
        self.search_status = "Not Fixed"

    def get(self, path, params=None):
        self.requests.append(("GET", path))
        if path.endswith("/changeRequests"):
            built = [{"changeRequestId": c} for batch in self.added for c in batch]
            return {"spBuildCrDetails": [{"productBuild": "B", "changeRequestDetails": built}]}
        return {}

    def post(self, path, body=None, params=None):
        self.requests.append(("POST", path))
        if path.endswith("/changeRequests") and isinstance(body, dict):
            self.added.append(list(body["changeRequestIds"]))
            return {}
        if path.endswith("/changeRequests/details"):
            return {"crDetails": [{"problemDescription": "a title"}]}
        return {}

    def _headers(self):
        return {}


@pytest.fixture
def qsc(world, monkeypatch) -> FakeQsc:
    fake = FakeQsc()
    for mod in ("qsc_client", "skills.write_skills", "skills.cr_skills"):
        m = pkg(world, mod)
        if hasattr(m, "get_client"):
            monkeypatch.setattr(m, "get_client", lambda: fake)

    def fake_search(cr_ids, build_id, wait=False, client=None):
        rows = [{"changeRequestId": c, "crStatus": fake.search_status} for c in cr_ids]
        return SimpleNamespace(ok=True, data={"result": {"data": rows}}, message="ok")

    monkeypatch.setattr(pkg(world, "skills.cr_skills"), "search_cr_in_build", fake_search)
    # the verification waits would only slow the test down
    ws = pkg(world, "skills.write_skills")
    monkeypatch.setattr(ws, "_VERIFY_INITIAL_WAIT", 0)
    monkeypatch.setattr(ws, "_VERIFY_RETRY_WAIT", 0)
    return fake


# ---- loading -----------------------------------------------------------------------------


def test_the_extension_loads_clean_through_the_real_host(world) -> None:
    st = world.host.status(NAME)
    assert st.state == "loaded" and st.error == "" and list(st.warnings) == []
    assert world.host.is_builtin(NAME)
    assert set(st.tools) == {"qpm_query", "qpm_download_diff"}
    assert st.prompts == {"active": 1}


def test_each_tool_has_the_permission_group_it_needs(world) -> None:
    group = {n: world.host.tools[n].declaration.group for n in world.host.status(NAME).tools}
    assert group == {
        "qpm_query": "read",  # never changes anything
        "qpm_download_diff": "command",  # writes files on this computer
    }


def test_there_is_no_tool_that_writes_to_qsc_or_confirms(world) -> None:
    names = set(world.host.status(NAME).tools)
    assert not any(w in n for n in names for w in ("confirm", "cancel", "prepare", "write", "sr"))
    for name in names:
        function = world.sink.tools[name][1]["function"]
        props = function["parameters"].get("properties", {})
        enum = props.get("intent", {}).get("enum", [])
        assert not any(i.startswith(("confirm", "cancel", "prepare")) for i in enum)
        assert "confirm_token" not in props


def test_the_menu_has_a_name_in_every_language_two_panels_and_no_buttons(world) -> None:
    entry = next(e for e in world.host.ui_entries() if e["name"] == NAME)
    assert set(entry["labels"]) == {"en", "zh-CN", "zh-TW"}
    # the old Confirm / Cancel buttons are gone: confirming happens inside the dialog
    assert entry["actions"] == []
    assert entry["module"].startswith(f"/api/ext/{NAME}/_ui/")  # the two dialogs


def test_the_api_key_is_a_secret_setting_that_is_never_stored_by_the_extension(world) -> None:
    settings = {s.key: s for s in world.host.manifest(NAME).settings}
    assert settings["qsc_api_key"].type == "secret" and settings["qsc_api_key"].required
    assert "qsc_api_key" not in dict(world.host._contexts[NAME].settings)  # secrets are not here


# ---- the doors: what each tool may reach ---------------------------------------------------


@pytest.mark.parametrize(
    "intent",
    ["confirm_add_cr", "confirm_create_sr", "cancel_op", "prepare_add_cr", "prepare_create_sr"],
)
def test_the_read_tool_cannot_reach_a_write_or_a_confirmation(world, intent) -> None:
    out = call(world, "qpm_query", intent=intent, params={"confirm_token": "x"})
    assert out.startswith("ERROR") and "not available through this tool" in out


@pytest.mark.parametrize("alias", ["add_cr", "create_sr", "cancel"])
def test_an_alias_cannot_smuggle_a_write_through_the_read_tool(world, alias) -> None:
    out = call(world, "qpm_query", intent=alias, params={})
    # refused because of the door, not because the name is unknown
    assert out.startswith("ERROR") and "not available through this tool" in out


def test_the_ambiguous_confirm_alias_does_not_exist(world) -> None:
    d = pkg(world, "dispatcher")
    assert "confirm" not in d._ALIASES  # it could have been a way around the button
    assert d.intent_group("confirm") is None
    # through no door does it run anything: it is refused, and no handler exists for it
    args = {"intent": "confirm", "params": {"confirm_token": "x"}}
    assert call(world, "qpm_query", **args).startswith("ERROR")  # the download tool has no intent
    assert d.dispatch("confirm", confirm_token="x").ok is False
    assert "confirm" not in d._HANDLERS


def test_every_intent_belongs_to_exactly_one_door(world) -> None:
    d = pkg(world, "dispatcher")
    doors = [d.READ_INTENTS, d.DOWNLOAD_INTENTS, d.PREPARE_INTENTS, d.CONFIRM_INTENTS]
    assert set().union(*doors) == set(d._HANDLERS)  # nothing is unreachable or unguarded
    assert sum(len(x) for x in doors) == len(set().union(*doors))  # no intent in two doors
    # an alias keeps the door of its target
    assert all(d.intent_group(a) is not None for a in d._ALIASES)


def test_blocking_wait_is_not_passed_through_to_a_lookup(world, monkeypatch) -> None:
    seen: dict[str, Any] = {}
    disp = pkg(world, "dispatcher")
    real = disp.dispatch

    def spy(intent, **kw):
        seen.update(kw)
        return real(intent, **kw)

    monkeypatch.setattr(disp, "dispatch", spy)
    monkeypatch.setattr(sys.modules[module_name_for(NAME)], "dispatcher", disp)
    call(world, "qpm_query", intent="check_job", params={"job_id": "nope", "wait": "true"})
    assert "wait" not in seen


def test_download_refuses_a_relative_or_a_file_destination(world, tmp_path: Path) -> None:
    out = call(world, "qpm_download_diff", st_id=1, base_build="b", save_dir="relative/dir")
    assert out.startswith("ERROR") and "absolute" in out
    a_file = tmp_path / "f.txt"
    a_file.write_text("x")
    out = call(world, "qpm_download_diff", st_id=1, base_build="b", save_dir=str(a_file))
    assert out.startswith("ERROR") and "not a folder" in out


# ---- two-stage writes, through the Submit SR dialog's routes ----------------------------


def check(world, **form):
    """The dialog's Check: ask the extension to verify the form (nothing is sent to QSC)."""
    body = {"kind": "add_cr", "sr_id": "5", "cr_ids": "11, 22", "base_build": "BASE.1", **form}
    return route(world, "POST", "write/prepare", body)


def confirm(world, token):
    return route(world, "POST", "write/confirm", {"token": token})


def test_checking_changes_nothing_in_qsc_and_returns_what_would_be_sent(world, qsc) -> None:
    out = check(world)
    assert out["ok"] and out["ready"] and out["token"]
    assert "11" in out["summary"] and "22" in out["summary"] and "SR" in out["operation"]
    assert out["expires_in"] > 0
    assert qsc.added == []
    assert not [r for r in qsc.requests if r[0] == "POST" and r[1].endswith("/5/changeRequests")]


def test_confirm_runs_the_checked_write_exactly_once(world, qsc) -> None:
    token = check(world)["token"]
    first = confirm(world, token)
    assert first["ok"] and qsc.added == [[11, 22]]
    again = confirm(world, token)
    assert not again["ok"] and qsc.added == [[11, 22]]  # a second click does not submit again


def test_confirm_needs_a_token_and_an_unknown_one_runs_nothing(world, qsc) -> None:
    with pytest.raises(ExtensionError):
        route(world, "POST", "write/confirm", {})
    out = confirm(world, "0" * 32)
    assert not out["ok"] and "not found" in out["message"] and qsc.added == []


def test_an_expired_check_is_not_run(world, qsc, monkeypatch) -> None:
    token = check(world)["token"]
    gate = pkg(world, "confirm_gate")
    real = time.time
    monkeypatch.setattr(gate.time, "time", lambda: real() + gate.CONFIRM_TTL + 1)
    out = confirm(world, token)
    assert not out["ok"] and "expired" in out["message"] and qsc.added == []


def test_cancel_drops_the_checked_write(world, qsc) -> None:
    token = check(world)["token"]
    assert route(world, "POST", "write/cancel", {"token": token})["ok"]
    assert not confirm(world, token)["ok"] and qsc.added == []
    assert route(world, "POST", "write/cancel", {}) == {"ok": True, "message": ""}


def test_a_token_is_long_and_random(world, qsc) -> None:
    tokens = {check(world, cr_ids=str(n))["token"] for n in (1, 2, 3)}
    assert len(tokens) == 3 and all(len(t) == 32 for t in tokens)  # not guessable


def test_a_check_with_nothing_to_do_gives_nothing_to_confirm(world, qsc) -> None:
    qsc.search_status = "Fixed"
    out = check(world)
    assert out["ok"] and not out["ready"] and out["token"] == ""
    assert "nothing to add" in out["message"] and qsc.added == []


@pytest.mark.parametrize("verdict", ["Queued", "NotApplicable", "weird"])
def test_a_check_needs_a_clear_not_fixed(world, qsc, verdict) -> None:
    qsc.search_status = verdict
    out = check(world)
    assert not out["ok"] and not out["ready"] and "clear Not Fixed" in out["message"]
    assert qsc.added == []


def test_a_write_needs_a_baseline(world, qsc) -> None:
    with pytest.raises(ExtensionError, match="baseline"):
        check(world, base_build="   ")
    assert qsc.requests == []


def test_creating_an_sr_is_checked_then_confirmed(world, qsc, monkeypatch) -> None:
    sent: list[dict] = []
    ws = pkg(world, "skills.write_skills")
    monkeypatch.setattr(
        ws,
        "_do_create_sr",
        lambda client, sp, ids, comments="", family=None: (
            sent.append({"sp": sp, "ids": ids, "comments": comments, "family": family}),
            SimpleNamespace(ok=True, message="created", data=None),
        )[1],
    )
    out = route(
        world,
        "POST",
        "write/prepare",
        {
            "kind": "create_sr",
            "sp": "SP.1",
            "cr_ids": ["7", "8", "7"],
            "base_build": "BASE.1",
            "comments": " hi ",
            "family": "",
        },
    )
    assert out["ready"] and "SP.1" in out["summary"] and sent == []  # checked, not created
    assert confirm(world, out["token"])["ok"]
    assert sent == [{"sp": "SP.1", "ids": [7, 8], "comments": "hi", "family": None}]


@pytest.mark.parametrize(
    "form",
    [
        {"kind": ""},
        {"kind": "delete_sr"},
        {"sr_id": ""},
        {"sr_id": "5x"},
        {"sr_id": "-5"},
        {"sr_id": "5\n6"},
        {"cr_ids": ""},
        {"cr_ids": "abc"},
        {"cr_ids": "1, 2x"},
        {"cr_ids": "1.5"},
        {"cr_ids": " , ;"},
        {"cr_ids": " ".join(str(n) for n in range(1, 32))},  # 31 > the 30 QSC allows
        {"cr_ids": {"a": 1}},
    ],
)
def test_a_malformed_form_is_refused_before_qsc_is_asked(world, qsc, form) -> None:
    with pytest.raises(ExtensionError):
        check(world, **form)
    assert qsc.requests == [] and qsc.added == []


@pytest.mark.parametrize(
    "form",
    [
        {"sp": ""},
        {"sp": "a\nb"},
        {"sp": "x" * 201},
        {"cr_ids": " ".join(str(n) for n in range(1, 22))},  # 21 > the 20 an SR allows
        {"comments": "x" * 2001},
    ],
)
def test_a_malformed_create_form_is_refused(world, qsc, form) -> None:
    base = {"kind": "create_sr", "sp": "SP.1", "cr_ids": "1", "base_build": "B"}
    with pytest.raises(ExtensionError):
        route(world, "POST", "write/prepare", {**base, **form})
    assert qsc.requests == []


def test_the_dialog_check_cannot_run_a_read_or_a_confirmation(world, qsc) -> None:
    # `kind` only ever maps to the two prepare intents; nothing the browser sends picks another
    for kind in ("confirm_add_cr", "cancel_op", "list_st_crs", "release_diff_download"):
        with pytest.raises(ExtensionError):
            route(world, "POST", "write/prepare", {"kind": kind, "base_build": "B", "cr_ids": "1"})
    assert qsc.requests == []


def test_the_check_route_has_its_own_door_even_if_the_form_parser_were_wrong(
    world, qsc, monkeypatch
) -> None:
    """Defence in depth: the route runs only prepare intents, whatever the parser returns."""
    init = sys.modules[module_name_for(NAME)]
    for intent in ("list_st_crs", "confirm_add_cr", "cancel_op", "release_diff_download"):
        monkeypatch.setattr(init, "_write_params", lambda _b, i=intent: (i, {"st_id": 1}))
        out = route(world, "POST", "write/prepare", {})
        assert not out["ok"] and not out["ready"] and "not available" in out["message"], intent
    assert qsc.requests == []


def test_the_write_routes_are_not_reachable_through_any_tool(world, qsc) -> None:
    out = call(world, "qpm_query", intent="prepare_add_cr", params={"sr_id": 5, "cr_ids": [1]})
    assert out.startswith("ERROR") and "not available through this tool" in out
    assert qsc.requests == []


def test_a_check_in_one_dialog_session_can_be_confirmed_only_by_its_token(world, qsc) -> None:
    mine = check(world, cr_ids="1")["token"]
    other = check(world, cr_ids="2")["token"]
    assert confirm(world, other)["ok"] and qsc.added == [[2]]  # exactly the one named
    assert confirm(world, mine)["ok"] and qsc.added == [[2], [1]]


@pytest.mark.parametrize("flag", [True, "true", "True"])
def test_skip_check_cannot_bypass_the_baseline_check(world, qsc, flag) -> None:
    disp = pkg(world, "dispatcher")
    for intent, params in (
        ("prepare_add_cr", {"sr_id": 5, "cr_ids": [1]}),
        ("prepare_create_sr", {"sp": "SP.1", "cr_ids": [1]}),
    ):
        out = disp.dispatch(intent, **params, skip_check=flag)
        assert not out.ok and "cannot be skipped" in out.message
    assert qsc.requests == [] and qsc.added == []  # it stopped before asking QSC anything


# ---- credentials, proxy, TLS, logs -----------------------------------------------------------


def test_the_key_is_read_live_from_the_secret_store(world) -> None:
    cfg = pkg(world, "config")
    assert cfg.read_api_key() == ""  # nothing entered yet
    assert call(world, "qpm_query", intent="get_st_build", params={"st_id": 1}).startswith("ERROR")
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    assert cfg.read_api_key() == KEY  # picked up without a reload
    world.store.delete(f"ext.{NAME}", "qsc_api_key")
    assert cfg.read_api_key() == ""


def test_proxy_and_tls_follow_the_app_live(world) -> None:
    cfg, net = pkg(world, "config"), pkg(world, "net")
    assert cfg.read_proxy_url() is None and cfg.read_ssl_verify() is True
    world.env.proxy, world.env.verify = PROXY, False
    assert cfg.read_proxy_url() == PROXY and cfg.read_ssl_verify() is False
    opener = net.build_opener()
    assert any(type(h).__name__ == "ProxyHandler" for h in opener.handlers)
    ctx = next(h for h in opener.handlers if type(h).__name__ == "HTTPSHandler")._context
    assert ctx.verify_mode.name == "CERT_NONE"
    world.env.verify = True
    handlers = net.build_opener().handlers
    ctx = next(h for h in handlers if type(h).__name__ == "HTTPSHandler")._context
    assert ctx.verify_mode.name == "CERT_REQUIRED"


def test_only_https_urls_are_opened(world) -> None:
    net = pkg(world, "net")
    for url in ("http://insecure.example/x", "file:///etc/passwd", "ftp://x/y"):
        with pytest.raises(ValueError, match="https"):
            net.open_url(url, timeout=1)


def test_the_ledger_lives_in_the_extension_data_dir_not_the_home_dir(world) -> None:
    where = pkg(world, "ledger")._db_path()
    data_dir = world.tmp / "extensions-data" / NAME
    assert where == data_dir / "ledger.db"
    assert "qpm_skill" not in where.parts  # not the old ~/.qpm_skill folder


def test_log_lines_carry_the_extension_tag_and_never_a_secret(world, caplog, monkeypatch) -> None:
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    world.env.proxy = PROXY
    client = pkg(world, "qsc_client")
    monkeypatch.setattr(client.time, "sleep", lambda _s: None)

    def refuse(request, timeout):
        # what a gateway answering 503 looks like: the URL (with the query) is in the error
        raise urllib.error.HTTPError(
            request.full_url + "?key=" + KEY, 503, "Service Unavailable", {}, None
        )

    monkeypatch.setattr(client.net, "open_url", refuse)
    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        pkg(world, "log").info("hello %s", "world")
        out = call(world, "qpm_query", intent="get_st_build", params={"st_id": 1})
    assert out.startswith("ERROR")  # it failed, so the error path really ran
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"[{NAME}] hello world" in text
    assert f"[{NAME}] GET /chipSoftware/serviceRequests/1/releases -> HTTP 503" in text
    for secret in (KEY, "proxy-pass", PROXY):
        assert secret not in text
        assert secret not in out


# ---- what QSC said: its message and traceId reach the user, nothing else of the answer ----------

TRACE = "917395fe-8ac8-44bb-a696-1bc922318771"
UPSTREAM = '{"message":"Unexpected upstream error","traceId":"' + TRACE + '"}'


class Answer:
    """What `urllib` raises for an HTTP error answer: status, headers and a readable body."""

    def __init__(self, status: int, body: str) -> None:
        self.status, self.body = status, body

    def error(self, request) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            request.full_url, self.status, "x", {}, io.BytesIO(self.body.encode("utf-8"))
        )


@pytest.fixture
def qsc_answers(world, monkeypatch):
    """Make every QSC call answer with the next prepared HTTP error."""
    client = pkg(world, "qsc_client")
    monkeypatch.setattr(client.time, "sleep", lambda _s: None)
    queue: list[Answer] = []
    seen: list[str] = []

    def answer(request, timeout):
        seen.append(request.full_url)
        raise (queue[0] if len(queue) == 1 else queue.pop(0)).error(request)

    monkeypatch.setattr(client.net, "open_url", answer)
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    return SimpleNamespace(queue=queue, seen=seen)


def get_cr(world, ids=(1234567,)):
    return call(world, "qpm_query", intent="get_cr_detail", params={"cr_ids": list(ids)})


def test_a_server_error_is_reported_with_qscs_own_message_and_trace_id(world, qsc_answers) -> None:
    qsc_answers.queue.append(Answer(500, UPSTREAM))
    out = get_cr(world)
    assert out.startswith("ERROR")
    assert "Unexpected upstream error" in out and TRACE in out
    assert "HTTP 500" in out and "QSC's side" in out
    # it must not let the assistant blame the number or the account
    assert "Do not guess a cause" in out and "does not exist" in out.split("Do not guess")[1]
    assert "retrying" not in out.lower()
    assert len(qsc_answers.seen) == 4  # first try + 3 retries, then it stops


def test_the_log_carries_qscs_message_and_trace_id_but_no_secret(
    world, qsc_answers, caplog
) -> None:
    qsc_answers.queue.append(Answer(500, UPSTREAM))
    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        get_cr(world)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"[{NAME}] POST /chipSoftware/changeRequests/details -> HTTP 500" in text
    assert "Unexpected upstream error" in text and TRACE in text
    assert KEY not in text


def test_a_4xx_answer_is_reported_with_qscs_message_too(world, qsc_answers, caplog) -> None:
    qsc_answers.queue.append(
        Answer(400, '{"message":"Missing inputs: crList","traceId":"abc-123"}')
    )
    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        out = get_cr(world)
    assert "Invalid request (HTTP 400)" in out and "Missing inputs: crList" in out
    assert "abc-123" in out and len(qsc_answers.seen) == 1  # a 400 is not retried
    assert "Missing inputs: crList" in "\n".join(r.getMessage() for r in caplog.records)


def test_a_missing_resource_is_still_reported_as_missing(world, qsc_answers) -> None:
    qsc_answers.queue.append(Answer(404, '{"message":"Not found","traceId":"t-1"}'))
    out = call(world, "qpm_query", intent="get_st_build", params={"st_id": 1})
    assert "does not exist" in out and "QSC's side" not in out


def test_an_error_without_a_body_still_says_it_gave_no_details(world, qsc_answers) -> None:
    qsc_answers.queue.append(Answer(502, ""))
    out = get_cr(world)
    assert "HTTP 502" in out and "It gave no details" in out and "traceId" not in out


@pytest.mark.parametrize(
    "body",
    [
        "<html><body>Bad gateway</body></html>",
        "not json at all",
        "[1, 2, 3]",
        '"just a string"',
        "null",
        '{"message": 5, "traceId": 7}',
        '{"message": {"a": 1}, "traceId": ["x"]}',
    ],
)
def test_an_answer_that_is_not_the_expected_shape_is_not_passed_on(
    world, qsc_answers, body
) -> None:
    qsc_answers.queue.append(Answer(500, body))
    out = get_cr(world)
    assert "HTTP 500" in out and "It gave no details" in out
    for fragment in ("<html", "Bad gateway", "not json", "[1, 2, 3]"):
        assert fragment not in out


def test_only_message_and_trace_id_are_taken_from_the_answer(world, qsc_answers, caplog) -> None:
    secret_ish = "internal-host.corp.example:8443 password=hunter2"
    qsc_answers.queue.append(
        Answer(
            500,
            '{"message":"boom","traceId":"t-9","detail":"' + secret_ish + '","stack":"at x.y"}',
        )
    )
    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        out = get_cr(world)
    text = out + "\n".join(r.getMessage() for r in caplog.records)
    assert "boom" in out and "t-9" in out
    for leaked in ("hunter2", "internal-host", "at x.y", "corp.example"):
        assert leaked not in text


def test_the_servers_text_is_one_short_clean_line(world, qsc_answers) -> None:
    long = "x" * 5000
    qsc_answers.queue.append(
        Answer(500, '{"message":"line1\\n\\u0000line2\\u001b[31m ' + long + '","traceId":"t"}')
    )
    out = get_cr(world)
    said = out.split('QSC said: "')[1].split('"')[0]
    assert len(said) <= 300 and "\n" not in said and "\x00" not in said and "\x1b" not in said
    assert said.startswith("line1 line2")


@pytest.mark.parametrize(
    "trace", ["has space", "a/b", "x" * 65, "<script>", "a;b", "", "tab\tx", "名字"]
)
def test_a_trace_id_that_is_not_a_plain_token_is_dropped(world, qsc_answers, trace) -> None:
    body = json.dumps({"message": "boom", "traceId": trace})
    qsc_answers.queue.append(Answer(500, body))
    out = get_cr(world)
    assert "boom" in out and "traceId" not in out


def test_a_retry_that_recovers_returns_the_data_and_no_error(world, monkeypatch) -> None:
    client = pkg(world, "qsc_client")
    monkeypatch.setattr(client.time, "sleep", lambda _s: None)
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    calls: list[int] = []

    class Ok:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"crDetails": []}'

    def flaky(request, timeout):
        calls.append(1)
        if len(calls) < 3:
            raise urllib.error.HTTPError(
                request.full_url, 500, "x", {}, io.BytesIO(UPSTREAM.encode())
            )
        return Ok()

    monkeypatch.setattr(client.net, "open_url", flaky)
    out = get_cr(world)
    assert len(calls) == 3 and not out.startswith("ERROR") and TRACE not in out


def test_an_empty_sr_list_says_the_requester_is_an_email(world, qsc) -> None:
    qsc.get_all_pages = lambda *_a, **_k: []
    pkg(world, "skills.sr_skills").get_client = lambda: qsc
    route(world, "POST", "user", {"user_id": "jingweif"})
    out = call(world, "qpm_query", intent="list_my_srs", params={})
    assert "No Standard Request was found for user jingweif" in out
    assert "e-mail" in out and "Settings" in out and not out.startswith("ERROR")


def test_a_400_does_not_copy_the_raw_answer_back(world, qsc_answers, caplog) -> None:
    """Only message and traceId may come back; the rest of a 400 body must not."""
    qsc_answers.queue.append(
        Answer(
            400,
            json.dumps(
                {
                    "message": "Missing inputs: crList",
                    "traceId": "t-4",
                    "internal": "db-host-7 secret-token-xyz",
                }
            ),
        )
    )
    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        out = get_cr(world)
    text = out + "\n".join(r.getMessage() for r in caplog.records)
    assert "Missing inputs: crList" in out and "t-4" in out
    for leaked in ("db-host-7", "secret-token-xyz", "internal"):
        assert leaked not in text


def test_a_400_with_an_odd_body_is_not_echoed(world, qsc_answers) -> None:
    qsc_answers.queue.append(Answer(400, "<html>proxy says no: 10.1.2.3</html>"))
    out = get_cr(world)
    assert "Invalid request (HTTP 400)" in out
    assert "10.1.2.3" not in out and "<html" not in out


@pytest.mark.parametrize("status", [400, 418, 422])
def test_no_4xx_error_text_carries_the_raw_answer(world, status) -> None:
    """`str(error)` is printed by several skills, so it must not hold the raw body either."""
    client = pkg(world, "qsc_client")
    seen: list = []

    def answer(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            status,
            "x",
            {},
            io.BytesIO(b'{"message":"bad","traceId":"t-1","internal":"db-host-7 token-xyz"}'),
        )

    original = client.net.open_url
    client.net.open_url = answer
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    try:
        with pytest.raises(client.QSCError) as err:
            client.get_client().get("/chipSoftware/standardRequests/1")
    finally:
        client.net.open_url = original
    seen.append(str(err.value))
    assert "bad" in seen[0] and "t-1" in seen[0]
    assert "db-host-7" not in seen[0] and "token-xyz" not in seen[0]


def test_every_qsc_error_prints_with_what_qsc_said(world) -> None:
    """`str(error)` is what the other skills (read-back, download) put in their messages."""
    client = pkg(world, "qsc_client")
    err = client.QSCServerError("failed", status_code=500, body=UPSTREAM)
    assert str(err) == f'[HTTP 500] failed QSC said: "Unexpected upstream error" traceId: {TRACE}'
    assert str(client.QSCError("plain")) == "plain"
    assert str(client.QSCError("odd", 502, "<html>")) == "[HTTP 502] odd"


def test_a_read_back_failure_after_a_write_shows_the_trace_id(world, qsc_answers) -> None:
    """The create-SR read-back prints `str(e)`: it must still carry QSC's traceId."""
    qsc_answers.queue.append(Answer(500, UPSTREAM))
    client = pkg(world, "qsc_client")
    caught = None
    try:
        client.get_client().get("/chipSoftware/standardRequests/1")
    except client.QSCError as exc:
        caught = exc
    assert caught is not None and TRACE in str(caught) and TRACE in str(caught)[:300]


def test_an_empty_sr_list_tells_the_assistant_to_check_the_saved_id(world, qsc) -> None:
    qsc.get_all_pages = lambda *_a, **_k: []
    pkg(world, "skills.sr_skills").get_client = lambda: qsc
    route(world, "POST", "user", {"user_id": "jingweif"})
    out = call(world, "qpm_query", intent="list_my_srs", params={})
    assert "the requester is the user's e-mail address" in out
    assert "ask the user to correct it in Settings" in out and "may simply have none" in out


def test_the_prompt_forbids_guessing_a_cause_for_a_server_error() -> None:
    text = (EXT / "prompts" / "active.md").read_text(encoding="utf-8")
    assert "traceId" in text and "5xx" in text
    assert "Do **not** list possible causes" in text
    assert "e-mail" in text


# ---- the dialogs' routes: status and key ----------------------------------------------


def route(world, method: str, path: str, body=None):
    found = world.host.route_handler(NAME, method, path)
    assert found is not None, f"{method} {path} is not served"
    handler, params, _decl = found
    req = RouteRequest(method=method, path=path, params=params, query={}, body=body, headers={})
    return asyncio.run(call_handler(handler, req))


def test_only_the_dialog_routes_are_served(world) -> None:
    served = [
        ("GET", "status"),
        ("POST", "key"),
        ("POST", "user"),
        ("POST", "write/prepare"),
        ("POST", "write/confirm"),
        ("POST", "write/cancel"),
    ]
    for method, path in served:
        assert world.host.route_handler(NAME, method, path) is not None
    for method, path in (
        ("GET", "key"),
        ("POST", "status"),
        ("GET", "write/prepare"),
        ("PUT", "write/confirm"),
        ("POST", "write"),
        ("POST", "write/execute"),
        ("DELETE", "key"),
        ("GET", "dump"),
    ):
        assert world.host.route_handler(NAME, method, path) is None


def test_status_says_whether_a_key_is_saved_and_never_returns_it(world) -> None:
    assert route(world, "GET", "status") == {"api_key_set": False, "user_id": ""}
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    out = route(world, "GET", "status")
    assert out == {"api_key_set": True, "user_id": ""}
    assert KEY not in repr(out)


def test_saving_the_key_stores_it_trimmed_and_never_logs_or_echoes_it(world, caplog) -> None:
    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        out = route(world, "POST", "key", {"api_key": f"  {KEY}  "})
    assert out == {"api_key_set": True}
    assert world.store.get(f"ext.{NAME}", "qsc_api_key") == KEY  # trimmed
    assert pkg(world, "config").read_api_key() == KEY  # the tools see it at once
    assert KEY not in repr(out)
    assert KEY not in "\n".join(r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("body", [None, {}, {"api_key": ""}, {"api_key": "   "}, "text", [1]])
def test_saving_without_a_key_changes_nothing(world, body) -> None:
    world.store.set(f"ext.{NAME}", "qsc_api_key", "old-key-value")
    with pytest.raises(ExtensionError):
        route(world, "POST", "key", body)
    assert world.store.get(f"ext.{NAME}", "qsc_api_key") == "old-key-value"


def test_a_store_failure_is_reported_without_the_key(world, monkeypatch, caplog) -> None:
    def broken(*_a, **_k):
        raise RuntimeError(f"keyring exploded while saving {KEY}")

    monkeypatch.setattr(world.store, "set", broken)
    with (
        caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"),
        pytest.raises(ExtensionError) as err,
    ):
        route(world, "POST", "key", {"api_key": KEY})
    assert KEY not in str(err.value) and KEY not in repr(err.value.__cause__)
    assert KEY not in "\n".join(r.getMessage() for r in caplog.records)


# ---- the QSC user id: saved from the Settings dialog, kept with the key ---------------------


def test_the_user_id_is_not_a_card_setting_any_more(world) -> None:
    keys = {s.key for s in world.host.manifest(NAME).settings}
    assert "qsc_user_id" not in keys and "qsc_api_key" in keys


def test_saving_the_user_id_stores_it_trimmed_and_status_returns_it(world, qsc) -> None:
    assert route(world, "POST", "user", {"user_id": "  jsmith  "}) == {"user_id": "jsmith"}
    assert world.store.get(f"ext.{NAME}", "qsc_user_id") == "jsmith"
    assert route(world, "GET", "status")["user_id"] == "jsmith"
    assert pkg(world, "config").read_user_id() == "jsmith"  # the tools see it at once


def test_an_empty_user_id_clears_it(world) -> None:
    route(world, "POST", "user", {"user_id": "jsmith"})
    assert route(world, "POST", "user", {"user_id": "  "}) == {"user_id": ""}
    assert not world.store.exists(f"ext.{NAME}", "qsc_user_id")
    assert route(world, "POST", "user", {}) == {"user_id": ""}  # clearing nothing is fine
    assert route(world, "GET", "status")["user_id"] == ""


@pytest.mark.parametrize(
    "bad", ["a b", "a,b", "a:b", "x" * 101, "a\nb", "a/b", "a;status:Failed", "name=1", "名字"]
)
def test_a_user_id_that_could_alter_the_filter_is_refused(world, bad) -> None:
    route(world, "POST", "user", {"user_id": "keep"})
    with pytest.raises(ExtensionError):
        route(world, "POST", "user", {"user_id": bad})
    assert world.store.get(f"ext.{NAME}", "qsc_user_id") == "keep"  # nothing changed


@pytest.mark.parametrize("good", ["jsmith", "J.Smith", "a_b-c", "user@qti.qualcomm.com", "u+1"])
def test_ordinary_user_ids_are_accepted(world, good) -> None:
    assert route(world, "POST", "user", {"user_id": good}) == {"user_id": good}


def test_a_store_failure_for_the_user_id_is_reported_without_echoing_it(
    world, monkeypatch, caplog
) -> None:
    def broken(*_a, **_k):
        raise RuntimeError("keyring exploded for jsmith")

    monkeypatch.setattr(world.store, "set", broken)
    with (
        caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"),
        pytest.raises(ExtensionError) as err,
    ):
        route(world, "POST", "user", {"user_id": "jsmith"})
    assert "jsmith" not in str(err.value) and "jsmith" not in repr(err.value.__cause__)
    assert "jsmith" not in "\n".join(r.getMessage() for r in caplog.records)


def test_listing_my_requests_uses_the_saved_user_id_in_the_filter(world, qsc) -> None:
    seen: list[dict] = []

    def get_all_pages(path, params=None, page_size=50, max_items=50):
        seen.append({"path": path, "params": params})
        return [{"standardRequestId": 7, "status": "Submitted", "softwareProduct": "SP.1"}]

    qsc.get_all_pages = get_all_pages
    pkg_sr = pkg(world, "skills.sr_skills")
    pkg_sr.get_client = lambda: qsc
    out = call(world, "qpm_query", intent="list_my_srs", params={})
    assert out.startswith("ERROR") and "Settings" in out and not seen  # no id yet: asks for it
    route(world, "POST", "user", {"user_id": "jsmith"})
    out = call(world, "qpm_query", intent="list_my_srs", params={})
    assert "SR 7" in out and seen[0]["params"] == {"filter": "requester:jsmith"}
    # a different user is never listed, whatever the model passes
    other = call(world, "qpm_query", intent="list_my_srs", params={"user_id": "someone-else"})
    assert other.startswith("ERROR") and len(seen) == 1


def test_a_user_id_saved_in_settings_is_seen_by_the_very_next_call_in_the_same_chat(
    world, qsc
) -> None:
    """The assistant must not keep answering "no user ID" from an earlier error."""
    qsc.get_all_pages = lambda *_a, **_k: []
    pkg(world, "skills.sr_skills").get_client = lambda: qsc
    first = call(world, "qpm_query", conversation="chat-1", intent="list_my_srs", params={})
    assert first.startswith("ERROR") and "Settings" in first  # nothing saved yet
    route(world, "POST", "user", {"user_id": "jingweif"})
    again = call(world, "qpm_query", conversation="chat-1", intent="list_my_srs", params={})
    assert not again.startswith("ERROR")  # same conversation, no reload, no new chat
    assert "No Standard Request was found for user jingweif" in again
    route(world, "POST", "user", {"user_id": ""})  # and clearing it is seen at once too
    gone = call(world, "qpm_query", conversation="chat-1", intent="list_my_srs", params={})
    assert gone.startswith("ERROR") and "Settings" in gone


def test_the_prompt_tells_the_assistant_to_call_again_after_settings_change() -> None:
    text = (EXT / "prompts" / "active.md").read_text(encoding="utf-8")
    assert "call the tool again" in text and "earlier error" in text
    assert "An empty result is a result" in text


# ---- the front-end panel itself ---------------------------------------------------------------


def test_the_panel_module_is_shipped_and_keeps_the_key_out_of_storage() -> None:
    source = (EXT / "web" / "index.js").read_text(encoding="utf-8")
    assert "export function activate(api)" in source
    assert "import " not in source.replace("// ", "")  # no imports: the host's Vue only
    assert "getting-started" in source and "API Keys" in source and "Generate" in source
    assert "api.closePanel" in source and "api.sendPrompt" in source
    assert source.count("api.panel(") == 3  # Get started + Submit SR + Settings
    assert "write/prepare" in source and "write/confirm" in source
    assert "Confirm QSC write" not in source  # the old button is gone
    assert 'type: "password"' in source  # the key field hides what is typed
    assert "localStorage" not in source and "sessionStorage" not in source


# ---- reload / unload ----------------------------------------------------------------------------


def test_unloading_stops_the_background_pollers_and_forgets_the_key(world) -> None:
    runner, cfg = pkg(world, "async_runner"), pkg(world, "config")
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    assert cfg.read_api_key() == KEY
    world.host.unload_all()
    assert runner._stop.is_set()
    assert cfg.read_api_key() == ""  # the injected getters were dropped


def test_a_reload_starts_clean(world) -> None:
    world.host.unload_all()
    world.host.load_all()
    assert world.host.status(NAME).state == "loaded"
    assert not pkg(world, "async_runner")._stop.is_set()
    out = call(world, "qpm_query", intent="check_job", params={"job_id": "zzz"})
    assert out.startswith("ERROR")


# ---- the gate, called directly: its guarantees must hold without the button's own checks


@pytest.fixture
def gate(world):
    g = pkg(world, "confirm_gate")
    ran: list[int] = []

    def make(conversation="c1"):
        result = pkg(world, "skills.st_skills").SkillResult
        ctx = g.prepare(
            "op",
            "summary",
            lambda: (ran.append(1), result(ok=True, message="done"))[1],
            conversation_id=conversation,
        )
        return ctx

    return SimpleNamespace(g=g, make=make, ran=ran)


def test_the_gate_runs_a_prepared_operation_exactly_once(gate) -> None:
    ctx = gate.make()
    assert gate.g.execute(ctx.token, conversation_id="c1").ok
    again = gate.g.execute(ctx.token, conversation_id="c1")
    assert not again.ok and "already submitted" in again.message
    assert gate.ran == [1]


def test_the_gate_refuses_another_conversation_even_with_the_right_token(gate) -> None:
    ctx = gate.make(conversation="chat-A")
    refused = gate.g.execute(ctx.token, conversation_id="chat-B")
    assert not refused.ok and "different conversation" in refused.message
    assert not gate.g.cancel(ctx.token, conversation_id="chat-B").ok
    assert gate.ran == []
    assert gate.g.execute(ctx.token, conversation_id="chat-A").ok and gate.ran == [1]


def test_the_gate_refuses_an_expired_token(gate, monkeypatch) -> None:
    ctx = gate.make()
    real = time.time
    monkeypatch.setattr(gate.g.time, "time", lambda: real() + gate.g.CONFIRM_TTL + 1)
    refused = gate.g.execute(ctx.token, conversation_id="c1")
    assert not refused.ok and "expired" in refused.message and gate.ran == []


def test_the_gate_does_not_run_a_cancelled_operation(gate) -> None:
    ctx = gate.make()
    assert gate.g.cancel(ctx.token, conversation_id="c1").ok
    assert not gate.g.execute(ctx.token, conversation_id="c1").ok and gate.ran == []


def test_a_failed_write_is_never_retried_by_the_gate(gate) -> None:
    def boom():
        gate.ran.append(1)
        raise RuntimeError("timeout")

    ctx = gate.g.prepare("op", "s", boom, conversation_id="c1")
    first = gate.g.execute(ctx.token, conversation_id="c1")
    assert not first.ok and "unknown" in first.message.lower()
    second = gate.g.execute(ctx.token, conversation_id="c1")
    assert not second.ok and "not retried" in second.message
    assert gate.ran == [1]  # the write was attempted ONCE


def test_two_clicks_at_once_run_the_write_only_once(gate) -> None:
    started, release = threading.Event(), threading.Event()
    result = pkg_result = None  # noqa: F841

    def slow():
        gate.ran.append(1)
        started.set()
        release.wait(5)
        return SimpleNamespace(ok=True, message="done", data=None)

    ctx = gate.g.prepare("op", "s", slow, conversation_id="c1")
    out: list[Any] = []
    first = threading.Thread(
        target=lambda: out.append(gate.g.execute(ctx.token, conversation_id="c1"))
    )
    first.start()
    assert started.wait(5)
    second = gate.g.execute(ctx.token, conversation_id="c1")  # while the first is still running
    release.set()
    first.join(5)
    assert not second.ok and "already running" in second.message
    assert gate.ran == [1]
