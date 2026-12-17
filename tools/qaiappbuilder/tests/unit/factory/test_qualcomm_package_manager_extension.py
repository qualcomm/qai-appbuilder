# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Built-in ``qualcomm-package-manager``: loaded through the real extension host.

No test talks to Qualcomm. The QSC client is replaced by a fake that records what it was
asked, so these tests prove the SAFETY properties of the extension, not the QSC service:

* QSC changes only after a passed check and an explicit submit, once, before the check expires:
  through the Submit SR dialog's routes, or the chat tools ``qpm_check_write`` then
  ``qpm_submit_write`` (the read tool still cannot reach a write);
* the API key, proxy and TLS setting are read live from the host and never logged.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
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

    def post(self, path, body=None, params=None, *, retry=True):
        self.requests.append(("POST", path))
        if path.endswith("/changeRequests") and isinstance(body, dict):
            assert retry is False
            self.added.append(list(body["changeRequestIds"]))
            return {
                "changeRequests": [
                    {"changeRequestId": cid, "message": "add in progress", "error": None}
                    for cid in body["changeRequestIds"]
                ]
            }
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

    def fake_search(cr_ids, build_id, wait=False, client=None, item_type="auto"):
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
    assert set(st.tools) == {
        "qpm_query",
        "qpm_download_diff",
        "qpm_check_write",
        "qpm_draft_st",
        "qpm_submit_write",
    }
    assert st.prompts == {"active": 1}


def test_each_tool_has_the_permission_group_it_needs(world) -> None:
    group = {n: world.host.tools[n].declaration.group for n in world.host.status(NAME).tools}
    assert group == {
        "qpm_query": "read",  # never changes anything
        "qpm_download_diff": "command",  # writes files on this computer
        "qpm_check_write": "read",  # asks QSC read-only questions, sends nothing
        "qpm_draft_st": "edit",  # keeps a form in memory, opens the dialog, sends nothing
        "qpm_submit_write": "command",  # changes QSC
    }


def test_no_tool_takes_a_confirmation_code_or_a_free_intent_to_write(world) -> None:
    """The only ways to change QSC are the two named tools; none takes a token or an intent."""
    names = set(world.host.status(NAME).tools)
    writers = {n for n in names if any(w in n for w in ("confirm", "cancel", "prepare", "write"))}
    assert writers == {"qpm_check_write", "qpm_submit_write"}  # qpm_draft_st sends nothing
    for name in names:
        function = world.sink.tools[name][1]["function"]
        props = function["parameters"].get("properties", {})
        enum = props.get("intent", {}).get("enum", [])
        assert not any(i.startswith(("confirm", "cancel", "prepare")) for i in enum)
        assert "confirm_token" not in props and "token" not in props


# ---- two-stage writes from the chat: qpm_check_write, then qpm_submit_write ---------------


def chat_check(world, conversation: str = "c1", **over):
    args = {"kind": "add_cr", "st_id": 5, "cr_ids": [11, 22], "base_build": "BASE.1", **over}
    return call(world, "qpm_check_write", conversation, **args)


def chat_submit(world, conversation: str = "c1", reply: str = "yes, submit"):
    return call(world, "qpm_submit_write", conversation, user_reply=reply)


def test_a_chat_check_sends_nothing_and_says_so(world, qsc) -> None:
    out = chat_check(world)
    assert "CHECK PASSED" in out and "Nothing has been sent" in out
    assert "11" in out and "22" in out
    assert qsc.added == []


def test_a_chat_submit_sends_what_was_checked_exactly_once(world, qsc) -> None:
    chat_check(world)
    assert not chat_submit(world).startswith("ERROR") and qsc.added == [[11, 22]]
    again = chat_submit(world)
    assert again.startswith("ERROR") and qsc.added == [[11, 22]]  # nothing left to submit


def test_a_chat_submit_without_a_check_sends_nothing(world, qsc) -> None:
    out = chat_submit(world)
    assert out.startswith("ERROR") and "qpm_check_write" in out and qsc.added == []


def test_a_chat_submit_needs_the_users_own_words(world, qsc) -> None:
    chat_check(world)
    out = call(world, "qpm_submit_write", "c1", user_reply="  ")
    assert out.startswith("ERROR") and qsc.added == []
    # the refusal did not use up the check: a real confirmation still works
    assert not chat_submit(world).startswith("ERROR") and qsc.added == [[11, 22]]


def test_a_chat_submit_never_runs_a_check_from_another_conversation(world, qsc) -> None:
    chat_check(world, "c1")
    assert chat_submit(world, "c2").startswith("ERROR") and qsc.added == []
    assert not chat_submit(world, "c1").startswith("ERROR") and qsc.added == [[11, 22]]


def test_a_new_chat_check_replaces_the_old_one(world, qsc) -> None:
    chat_check(world, cr_ids=[11])
    chat_check(world, cr_ids=[33])
    chat_submit(world)
    assert qsc.added == [[33]]  # only what the user saw last
    assert chat_submit(world).startswith("ERROR") and qsc.added == [[33]]


def test_a_failed_chat_check_leaves_nothing_to_submit(world, qsc) -> None:
    qsc.search_status = "Queued"
    out = chat_check(world)
    assert "CHECK PASSED" not in out and "clear Not Fixed" in out
    assert chat_submit(world).startswith("ERROR") and qsc.added == []


def test_a_failed_recheck_withdraws_the_earlier_passed_check(world, qsc) -> None:
    chat_check(world)
    qsc.search_status = "Queued"
    chat_check(world)
    assert chat_submit(world).startswith("ERROR") and qsc.added == []


@pytest.mark.parametrize(
    "over",
    [{"st_id": "abc"}, {"cr_ids": []}, {"cr_ids": ["x"]}, {"base_build": ""}, {"kind": "nope"}],
)
def test_a_bad_chat_check_says_why_and_sends_nothing(world, qsc, over) -> None:
    out = chat_check(world, **over)
    assert out.startswith("ERROR") and qsc.added == []


def test_a_chat_check_expires_like_a_dialog_check(world, qsc, monkeypatch) -> None:
    chat_check(world)
    gate = pkg(world, "confirm_gate")
    real = time.time
    monkeypatch.setattr(gate.time, "time", lambda: real() + gate.CONFIRM_TTL + 1)
    out = chat_submit(world)
    assert "expired" in out and qsc.added == []


def test_a_chat_check_can_create_an_sr(world, qsc, monkeypatch) -> None:
    sent: list[dict] = []
    ws = pkg(world, "skills.write_skills")
    monkeypatch.setattr(
        ws,
        "_do_create_sr",
        lambda client, sp, ids, comments="", family=None: (
            sent.append({"sp": sp, "ids": ids, "comments": comments}),
            SimpleNamespace(ok=True, message="created", data=None),
        )[1],
    )
    out = chat_check(
        world, kind="create_sr", st_id=None, sp="SP.1", cr_ids=[11], comments="hello"
    )
    assert "CHECK PASSED" in out and "SP.1" in out
    assert sent == []  # checked, not created
    assert chat_submit(world) == "created"
    assert sent == [{"sp": "SP.1", "ids": [11], "comments": "hello"}]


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


@pytest.mark.parametrize("intent", ["search_cr", "cr_in_build"])
@pytest.mark.parametrize("wait", [None, False, "false", True])
def test_search_tool_forces_wait_in_dispatcher_even_for_alias_false(
    world, monkeypatch, intent, wait,
):
    disp = pkg(world, "dispatcher")
    seen = []

    def spy(name, **kw):
        seen.append((disp.resolve_intent(name), kw))
        return SimpleNamespace(ok=True, message="final result")

    monkeypatch.setattr(disp, "dispatch", spy)
    params = {"cr_ids": [11], "build_id": "B"}
    if wait is not None:
        params["wait"] = wait
    assert call(world, "qpm_query", intent=intent, params=params) == "final result"
    assert seen[0][0] == "search_cr"
    assert seen[0][1]["wait"] is True
    assert params.get("wait") is wait  # the caller's original arguments are not changed


@pytest.mark.parametrize("intent", ["build_delta", "delta", "known_issues"])
def test_other_async_tools_still_strip_model_wait(world, monkeypatch, intent):
    disp = pkg(world, "dispatcher")
    seen = {}

    def spy(name, **kw):
        seen.update(kw)
        return SimpleNamespace(ok=True, message="background job")

    monkeypatch.setattr(disp, "dispatch", spy)
    assert call(world, "qpm_query", intent=intent, params={"wait": True}) == "background job"
    assert "wait" not in seen


def test_search_worker_and_wait_share_search_only_budget(world, monkeypatch):
    cr = pkg(world, "skills.cr_skills")
    runner = pkg(world, "async_runner")
    seen = {}

    def submit(**kw):
        seen.update(kw)
        return "j"

    def wait(job_id, timeout):
        seen["timeout"] = timeout
        return SimpleNamespace(ok=False, message="simulated failure")

    monkeypatch.setattr(cr, "poll_qsc_async", submit)
    monkeypatch.setattr(cr, "wait_for_job", wait)
    monkeypatch.setattr(cr, "ASYNC_POLL_INTERVAL", 1)
    result = cr.search_cr_in_build([11], "B", wait=True, client=object())
    assert result.message == "simulated failure"
    # A waited search gets the stall budget, not the 30-minute background budget.
    assert seen["max_wait"] == cr.SEARCH_STALL_S == 180
    assert seen["timeout"] == 210
    assert runner.GLOBAL_DEADLINE_S == 1800
    assert seen["poll_interval"] >= 30
    assert cr.ASYNC_MAX_WAIT == 600


@pytest.mark.parametrize("outcome", ["complete", "failed", "timeout", "unload"])
def test_search_single_tool_call_real_worker_pending_to_terminal(world, monkeypatch, outcome):
    cr = pkg(world, "skills.cr_skills")
    runner = pkg(world, "async_runner")
    requests, intervals, outputs, errors = [], [], [], []
    pending, release, returned = threading.Event(), threading.Event(), threading.Event()
    real_stop = runner._stop

    class ControlledStop:
        # Only the QSC poll delay is simulated. Worker, registry, dispatcher and host are real.
        def is_set(self):
            return real_stop.is_set()

        def set(self):
            real_stop.set()
            release.set()

        def wait(self, seconds):
            if seconds >= 30:
                intervals.append(seconds)
                assert release.wait(5)
                return real_stop.is_set()
            return real_stop.wait(min(seconds, 0.01))

    class Client:
        def post(self, path, body=None):
            requests.append(("POST", path))
            return {"id": "request-1"}

        def get(self, path, params=None):
            requests.append(("GET", path))
            if len(requests) == 2 or outcome == "timeout":
                pending.set()
                return {"searchStatus": "Pending"}
            return {
                "searchStatus": "Complete" if outcome == "complete" else "Failed",
                "data": [{"changeRequestId": 11, "crStatus": "Fixed"}],
            }

    monkeypatch.setattr(runner, "_stop", ControlledStop())
    monkeypatch.setattr(cr, "get_client", Client)
    if outcome == "timeout":
        monkeypatch.setattr(cr, "SEARCH_STALL_S", 0.1)

    def invoke():
        try:
            outputs.append(
                call(world, "qpm_query", intent="cr_in_build", params={
                    "cr_ids": [11], "build_id": "B", "wait": False,
                })
            )
        except Exception as exc:  # noqa: BLE001 - capture tool-thread failures for assertion
            errors.append(exc)
        finally:
            returned.set()

    tool_thread = threading.Thread(target=invoke)
    tool_thread.start()
    try:
        assert pending.wait(5)
        if outcome != "timeout":
            assert not returned.wait(0.05)  # no intermediate job id escapes pending
        if outcome == "unload":
            world.host.unload_all()
        else:
            release.set()
        assert returned.wait(5)
        assert not errors
        assert len(outputs) == 1
        assert "job ID:" not in outputs[0] and "job_id:" not in outputs[0]
        assert sum(method == "POST" for method, _ in requests) == 1
        assert all(path == "/chipSoftware/changeRequests/search/request-1"
                   for method, path in requests if method == "GET")
        if outcome == "complete":
            assert "CR inclusion check finished" in outputs[0] and "[Fixed]" in outputs[0]
            assert len(requests) == 3  # one POST, pending GET, complete GET; no results GET
        else:
            assert outputs[0].startswith("ERROR:")
            expected = {"failed": "failed", "timeout": "[Stuck]", "unload": "stopped"}
            assert expected[outcome] in outputs[0]
        if outcome != "timeout":
            assert intervals and all(seconds >= 30 for seconds in intervals)
    finally:
        release.set()
        tool_thread.join(5)


def test_search_wait_returns_worker_exception_and_finite_wait_timeout(world):
    runner = pkg(world, "async_runner")

    def broken(job):
        raise RuntimeError("simulated worker failure")

    job_id = runner.submit_async_job("broken", broken)
    result = runner.wait_for_job(job_id, timeout=5)
    assert not result.ok and "simulated worker failure" in result.message
    assert runner.wait_for_job("missing", timeout=0.01) is None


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
    assert "11" in out["summary"] and "22" in out["summary"] and "ST" in out["operation"]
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


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, [3, 2, 1]),
        ({"cr_ids": []}, [3, 2, 1]),
        ({"build_id": "", "status": ""}, [3, 2, 1]),
        ({"cr_ids": [1, 3]}, [3, 1]),
        ({"cr_ids": [99]}, []),
        ({"build_id": "B"}, [2, 1]),
        ({"status": "Fixed"}, [3, 1]),
        ({"stale_only": True}, [1]),
        ({"cr_ids": [1, 2], "build_id": "B", "status": "Fixed", "stale_only": True}, [1]),
        ({"build_id": "B' OR 1=1 --"}, []),
        ({"status": "Fixed' OR 1=1 --"}, []),
        ({"cr_ids": ["1) OR 1=1 --"]}, []),
    ],
)
def test_ledger_query_binds_filters_and_preserves_order(world, monkeypatch, filters, expected):
    led = pkg(world, "ledger")
    now = 10 * led.JUDGMENT_STALE_S
    monkeypatch.setattr(led.time, "time", lambda: now)
    led.upsert_judgment(1, "B", "Fixed")
    led.upsert_judgment(2, "B", "Not Fixed")
    led.upsert_judgment(3, "C", "Fixed")
    with led._get_conn() as conn:
        conn.execute(
            "UPDATE cr_build_judgments SET queried_at = ? WHERE cr_id = ?",
            (now - led.JUDGMENT_STALE_S - 1, 1),
        )
        conn.execute(
            "UPDATE cr_build_judgments SET queried_at = ? WHERE cr_id = ?",
            (now - 1, 2),
        )
        conn.commit()
    assert [row["cr_id"] for row in led.query_judgments(**filters)] == expected
    assert len(led.query_judgments()) == 3  # Injection-shaped values cannot alter the ledger.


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


def test_confirmation_lifecycle_never_logs_or_echoes_codes(world, caplog) -> None:
    gate = pkg(world, "confirm_gate")
    codes = []

    def fail():
        raise RuntimeError("simulated failure")

    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        done = SimpleNamespace(ok=True, message="done", data=None)
        success = gate.prepare("add_cr", "summary", lambda: done, conversation_id="A")
        codes.append(success.token)
        assert not gate.execute(success.token, conversation_id="B").ok
        assert gate.execute(success.token, conversation_id="A").ok
        assert not gate.execute(success.token, conversation_id="A").ok
        failed = gate.prepare("add_cr", "summary", fail)
        codes.append(failed.token)
        assert not gate.execute(failed.token).ok
        cancelled = gate.prepare("add_cr", "summary", lambda: None)
        codes.append(cancelled.token)
        assert gate.cancel(cancelled.token).ok
        unknown = "unknown-confirmation-code-SECRET"
        codes.append(unknown)
        for result in (gate.execute(unknown), gate.cancel(unknown)):
            assert not result.ok
            assert unknown not in result.message
    records = [r for r in caplog.records if r.name == f"qai.user_extension.{NAME}"]
    text = "\n".join(r.getMessage() for r in records)
    for code in codes:
        assert code not in text
        assert all(code not in repr(r.args) for r in records)
    for event in ("prepared", "refused", "executing", "failed", "finished", "cancelled"):
        assert event in text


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
    assert len(calls) == 3 and "No details were returned" in out and TRACE not in out


def test_an_empty_sr_list_is_a_normal_result(world, qsc) -> None:
    qsc.get_all_pages = lambda *_a, **_k: []
    pkg(world, "skills.sr_skills").get_client = lambda: qsc
    save_settings(world, qsc_user_id="jingweif")
    out = call(world, "qpm_query", intent="list_my_srs", params={})
    assert "No Standard Request was found for user jingweif" in out
    assert not out.startswith("ERROR") and "e-mail" not in out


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


def test_an_empty_sr_list_does_not_infer_the_saved_id_is_wrong(world, qsc) -> None:
    qsc.get_all_pages = lambda *_a, **_k: []
    pkg(world, "skills.sr_skills").get_client = lambda: qsc
    save_settings(world, qsc_user_id="jingweif")
    out = call(world, "qpm_query", intent="list_my_srs", params={})
    assert out == "No Standard Request was found for user jingweif."
    assert "Settings" not in out and "correct" not in out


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


def save_settings(world, **values):
    """Save the way the settings form does: through the host's update (validated, all or nothing).

    The API key is required, so a key is saved first when none is (as a user has to).
    """
    from qai.platform.user_extensions import ExtensionStateStore, update_settings

    state = ExtensionStateStore(world.tmp / "state.json")
    world.state = getattr(world, "state", state)
    manifest, secrets = world.host.manifest(NAME), world.host.secrets_of(NAME)
    if "qsc_api_key" not in values and "qsc_api_key" not in secrets.keys():
        values = {"qsc_api_key": KEY, **values}
    update_settings(manifest, world.state, secrets, values)
    world.env.settings = world.state.settings(NAME)


def test_only_the_dialog_routes_are_served(world) -> None:
    for method, path in (
        ("GET", "status"),
        ("POST", "write/prepare"),
        ("POST", "write/confirm"),
        ("POST", "write/cancel"),
    ):
        assert world.host.route_handler(NAME, method, path) is not None
    for method, path in (
        ("POST", "key"),  # the host's settings form saves these now
        ("POST", "user"),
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


def test_the_key_saved_by_the_settings_form_is_seen_at_once_and_never_echoed(world, caplog) -> None:
    with caplog.at_level(logging.DEBUG, logger=f"qai.user_extension.{NAME}"):
        save_settings(world, qsc_api_key=KEY)
    assert world.store.get(f"ext.{NAME}", "qsc_api_key") == KEY
    assert pkg(world, "config").read_api_key() == KEY  # the tools see it at once
    assert route(world, "GET", "status")["api_key_set"] is True
    assert KEY not in "\n".join(r.getMessage() for r in caplog.records)
    # the settings card never returns it, only whether it is set
    view = {s["key"]: s for s in settings_view(world)}
    assert view["qsc_api_key"]["is_set"] is True and "value" not in view["qsc_api_key"]
    assert KEY not in repr(view)


def settings_view(world):
    from qai.platform.user_extensions import ExtensionStateStore
    from qai.platform.user_extensions import settings_view as view

    state = getattr(world, "state", None) or ExtensionStateStore(world.tmp / "state.json")
    return view(world.host.manifest(NAME), state, world.host.secrets_of(NAME))

# ---- the QSC user id: a settings field that is shown back, with no format check ---------------


def test_the_user_id_is_a_shown_setting_and_the_key_is_not(world) -> None:
    by_key = {s.key: s for s in world.host.manifest(NAME).settings}
    assert by_key["qsc_user_id"].reveal is True and by_key["qsc_user_id"].type == "secret"
    assert by_key["qsc_api_key"].reveal is False and by_key["qsc_api_key"].required is True


def test_saving_the_user_id_stores_it_and_the_card_and_status_show_it(world) -> None:
    save_settings(world, qsc_user_id="jsmith")
    assert world.store.get(f"ext.{NAME}", "qsc_user_id") == "jsmith"
    assert route(world, "GET", "status")["user_id"] == "jsmith"
    assert pkg(world, "config").read_user_id() == "jsmith"  # the tools see it at once
    view = {s["key"]: s for s in settings_view(world)}
    assert view["qsc_user_id"]["value"] == "jsmith" and view["qsc_user_id"]["reveal"] is True


def test_an_empty_user_id_clears_it(world) -> None:
    save_settings(world, qsc_user_id="jsmith")
    save_settings(world, qsc_user_id=None)
    assert not world.store.exists(f"ext.{NAME}", "qsc_user_id")
    assert route(world, "GET", "status")["user_id"] == ""


@pytest.mark.parametrize("any_id", ["jsmith", "J.Smith", "user@qti.qualcomm.com", "a b", "名字"])
def test_the_user_id_is_not_checked_the_user_answers_for_it(world, any_id) -> None:
    """A wrong ID just lists nothing; the user is responsible for it, so it is not refused."""
    save_settings(world, qsc_user_id=any_id)
    assert world.store.get(f"ext.{NAME}", "qsc_user_id") == any_id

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
    save_settings(world, qsc_user_id="jsmith")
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
    save_settings(world, qsc_user_id="jingweif")
    again = call(world, "qpm_query", conversation="chat-1", intent="list_my_srs", params={})
    assert not again.startswith("ERROR")  # same conversation, no reload, no new chat
    assert "No Standard Request was found for user jingweif" in again
    save_settings(world, qsc_user_id=None)  # and clearing it is seen at once too
    gone = call(world, "qpm_query", conversation="chat-1", intent="list_my_srs", params={})
    assert gone.startswith("ERROR") and "Settings" in gone


def test_the_prompt_tells_the_assistant_to_call_again_after_settings_change() -> None:
    text = (EXT / "prompts" / "active.md").read_text(encoding="utf-8")
    assert "call the tool again" in text and "earlier error" in text
    assert "An empty result is a normal result" in text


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
    # the key field is the host settings form: it hides what is typed and has its own tests
    assert "api.components.SettingsForm" in source and "write-only" in source
    assert "api.fetch(\"key\"" not in source and "api.fetch(\"user\"" not in source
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


# ST titles and CR problem descriptions are different fields, not conflicting data.
def test_st_and_cr_detail_keep_titles_and_descriptions_separate(world):
    skills = pkg(world, "skills.st_skills")
    problem = (
        "If NR response is received with other IEs, return Failure even with proper NR IEs. " * 3
    )
    change = "Removed adding status for unknown IE received along with NR IE"
    row = {
        "changeRequestId": 3763068,
        "area": "WConnect",
        "subSystem": "WLAN Embedded SW",
        "functionality": "CNSS_FW_OFFLOAD",
        "problemDescription": problem,
        "problemScenario": problem,
        "changeDescription": change,
    }

    class Client:
        def get_all_pages(self, *a, **kw):
            return [
                {
                    "productBuild": "BUILD.1",
                    "changeRequestDetails": [
                        {**row, "title": "DUT does not send Probe Request for roaming scan"}
                    ],
                }
            ]

        def post(self, *a, **kw):
            return {"crDetails": [row]}

    client = Client()
    st = skills.get_st_crs(67890, client=client)
    detail = skills.get_cr_details([3763068], client=client)
    assert st.ok and detail.ok
    assert st.data["crs"][0]["title"].startswith("DUT")
    assert "title" not in detail.data["crs"][0]  # no fallback to another field
    assert st.data["crs"][0]["problemDescription"] == detail.data["crs"][0]["problemDescription"]
    for result in (st, detail):
        assert problem in result.message and change in result.message  # not truncated
        assert "Problem description:" in result.message and "Change description:" in result.message
    assert "Status:" not in detail.message and "not returned" not in detail.message


def test_cr_with_only_change_description_still_reports_it(world):
    skills = pkg(world, "skills.st_skills")

    class Client:
        def post(self, *a, **kw):
            return {
                "crDetails": [
                    {"changeRequestId": 2026285, "changeDescription": "ST build WF Version"}
                ]
            }

    result = skills.get_cr_details([2026285], client=Client())
    assert "Change description: ST build WF Version" in result.message
    assert "Problem description:" not in result.message
    assert "title" not in result.data["crs"][0]


@pytest.mark.parametrize(
    "row, expected",
    [
        ({}, "Unknown"),
        ({"isIncluded": "false"}, "Unknown"),
        ({"isIncluded": False}, "Not Fixed"),
        ({"isIncluded": True}, "Fixed"),
        ({"crStatus": "Queued", "status": "Not Fixed", "isIncluded": False}, "Queued"),
        ({"crStatus": "Fixed", "status": "Not Fixed"}, "Fixed"),
    ],
)
def test_search_status_has_one_fail_closed_interpretation(world, row, expected):
    cr = pkg(world, "skills.cr_skills")
    assert cr.cr_search_status(row) == expected
    text = cr._interpret_cr_search_result({"data": [{"changeRequestId": 1, **row}]})
    assert f"[{expected}]" in text


@pytest.mark.parametrize(
    "response, status",
    [
        ({}, "unknown"),
        (
            {"changeRequests": [{"changeRequestId": 11, "message": "no", "error": "denied"}]},
            "failed",
        ),
        ({"changeRequests": [{"changeRequestId": 11, "message": "ok"}]}, "unknown"),
        ({"changeRequests": [{"changeRequestId": 99, "message": "ok", "error": None}]}, "unknown"),
    ],
)
def test_add_cr_does_not_claim_success_for_bad_item_response(world, qsc, response, status):
    ws = pkg(world, "skills.write_skills")
    qsc.post = lambda *a, **kw: response
    out = ws._do_add_cr_to_sr(qsc, 5, [11])
    assert not out.ok
    assert out.data["submission_status"] == status
    assert out.data["verification_status"] == "not_attempted"


def test_st_id_new_name_and_old_alias_are_service_task_only(world, qsc):
    out = route(
        world,
        "POST",
        "write/prepare",
        {
            "kind": "add_cr",
            "st_id": "5",
            "cr_ids": "11",
            "base_build": "B",
        },
    )
    assert out["ready"] and "ST 5" in out["operation"]
    assert confirm(world, out["token"])["ok"]
    assert any(path == "/chipSoftware/serviceRequests/5/changeRequests" for _, path in qsc.requests)
    assert not any("standardRequests" in path for _, path in qsc.requests)
    with pytest.raises(ExtensionError, match="Conflicting"):
        check(world, st_id="6")


@pytest.mark.parametrize("answer", [Answer(503, UPSTREAM), Answer(429, UPSTREAM)])
def test_write_post_has_explicit_no_retry(world, qsc_answers, answer):
    qsc_answers.queue.append(answer)
    client = pkg(world, "qsc_client")
    with pytest.raises(client.QSCError):
        client.get_client().post(
            "/chipSoftware/serviceRequests/5/changeRequests", body={}, retry=False
        )
    assert len(qsc_answers.seen) == 1


@pytest.mark.parametrize("status", ["Complete", "Completed", "Failed", "Deleted"])
def test_poll_async_handles_search_completion_and_terminal_failure(world, status):
    mod = pkg(world, "qsc_client")
    client = mod.QSCClient(api_key="fake-test-key")
    calls = []

    def get(path):
        calls.append(path)
        return {"searchStatus": status, "data": []}

    client.get = get
    if status in ("Failed", "Deleted"):
        with pytest.raises(mod.QSCError):
            client.poll_async("/search/1", "/search/1", poll_interval=0, max_wait=1)
    else:
        assert client.poll_async("/search/1", "/search/1")["searchStatus"] == status
    assert len(calls) == 1


@pytest.mark.parametrize("same_path", [True, False])
def test_async_search_reuses_completion_and_delta_fetches_all_pages(world, monkeypatch, same_path):
    runner = pkg(world, "async_runner")
    calls = []

    class Client:
        def get(self, path, params=None):
            calls.append((path, dict(params or {})))
            if path == "/status":
                return {"searchStatus": "Complete", "data": [{"changeRequestId": 1}]}
            return {
                "total": 3,
                "data": [{"changeRequestId": params["pageNumber"] + 1}],
                "extra": "kept",
            }

    captured = []

    def run(**kw):
        captured.append(kw["worker_fn"](runner.AsyncJob("j", "test")))
        return "j"

    monkeypatch.setattr(runner, "submit_async_job", run)
    runner.poll_qsc_async(
        Client(),
        lambda: {"id": "r"},
        lambda _: "/status",
        lambda _: "/status" if same_path else "/results",
        "test",
    )
    out = captured[0]
    assert out.ok
    if same_path:
        assert len(calls) == 1
    else:
        assert len(out.data["result"]["data"]) == 3
        assert out.data["result"]["extra"] == "kept"
        assert [p["pageNumber"] for path, p in calls if path == "/results"] == [0, 1, 2]


@pytest.mark.parametrize(
    "code, body, location, expected",
    [
        (201, {}, "", "unknown"),
        (200, {"standardRequestId": 5}, "", "unknown"),
        (202, {"standardRequestId": 5}, "", "unknown"),
        (201, {"standardRequestId": "bad"}, "", "unknown"),
        (201, {}, "/chipSoftware/standardRequests/5", "created"),
        (201, {"standardRequestId": 5}, "", "created"),
    ],
)
def test_create_sr_requires_201_and_valid_id_and_marks_missing_cr_unverified(  # noqa: PLR0917
    world,
    monkeypatch,
    code,
    body,
    location,
    expected,
):
    ws = pkg(world, "skills.write_skills")

    class Response:
        status = code

        def __init__(self):
            self.headers = {"Location": location}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(body).encode()

    monkeypatch.setattr(ws.net, "open_url", lambda *a, **kw: Response())
    out = ws._do_create_sr(FakeQsc(), "SP", [11])
    assert not out.ok
    assert out.data["submission_status"] == expected
    assert out.data["verification_status"] in ("unverified", "not_attempted")
    if expected == "unknown":
        assert "[created]" not in out.message


# ---- the request timeout (a Settings value, default 60) -----------------------------------------


class _Resp:
    status = 201

    def __init__(self, body: Any = None) -> None:
        self.headers = {"Location": "/chipSoftware/standardRequests/5"}
        self._body = body if body is not None else {"standardRequestId": 5}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *a):
        return json.dumps(self._body).encode()


def test_the_timeout_setting_defaults_to_60_like_the_case_manager(world) -> None:
    by_key = {s.key: s for s in world.host.manifest(NAME).settings}
    assert (by_key["timeout"].default, by_key["timeout"].min, by_key["timeout"].max) == (60, 5, 600)
    assert pkg(world, "config").read_timeout() == 60  # nothing saved: the default


def test_a_normal_request_waits_as_long_as_the_setting_and_a_change_applies_at_once(
    world, monkeypatch
) -> None:
    seen: list[float] = []
    mod = pkg(world, "qsc_client")
    monkeypatch.setattr(mod.net, "open_url", lambda req, timeout: (seen.append(timeout), _Resp({}))[1])
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    client = mod.QSCClient()  # one client, kept: it must follow the setting per request
    client.get("/tools")
    world.env.settings = {"timeout": 120}
    client.get("/tools")
    world.env.settings = {"timeout": 7}
    client.get("/tools")
    assert seen == [60, 120, 7]


@pytest.mark.parametrize(("setting", "expected"), [(None, 60), (30, 60), (60, 60), (150, 150), (600, 600)])
def test_creating_an_sr_waits_at_least_60_s_and_follows_a_longer_setting(
    world, monkeypatch, setting, expected
) -> None:
    ws = pkg(world, "skills.write_skills")
    seen: list[float] = []
    monkeypatch.setattr(ws.net, "open_url", lambda req, timeout: (seen.append(timeout), _Resp())[1])
    world.env.settings = {} if setting is None else {"timeout": setting}
    ws._do_create_sr(FakeQsc(), "SP", [11])
    assert seen == [expected], f"timeout setting {setting!r}"


@pytest.mark.parametrize(("setting", "expected"), [(None, 60), (20, 60), (240, 240)])
def test_a_diff_download_waits_at_least_60_s_and_follows_a_longer_setting(
    world, monkeypatch, tmp_path, setting, expected
) -> None:
    dd = pkg(world, "skills.diff_download")
    seen: list[float] = []

    class Body(_Resp):
        def read(self, n=-1):
            return b"" if seen and getattr(self, "done", False) else self._chunk()

        def _chunk(self):
            self.done = True
            return b"data"

    monkeypatch.setattr(dd.net, "open_url", lambda req, timeout: (seen.append(timeout), Body())[1])
    world.env.settings = {} if setting is None else {"timeout": setting}
    assert dd._download("https://example.invalid/x", str(tmp_path / "d.bin")) == 4
    assert seen == [expected]


# ---- the Test connection button ---------------------------------------------------------------


# ---- /qpm -------------------------------------------------------------------------------


def qpm(world, arg: str = "", lang: str = "en"):
    decl, handler = world.host.action_handler(NAME, "open_qpm")
    return asyncio.run(run_action(decl, handler, {}, arg=arg, lang=lang))


def test_every_subcommand_the_input_hint_offers_is_understood_by_open_qpm(world) -> None:
    """The hint is declared in extension.json, the meaning lives in code: keep them in step."""
    (entry,) = [e for e in world.host.ui_entries() if e["name"] == NAME]
    (command,) = entry["commands"]
    names = [s["name"] for s in command["subcommands"]]
    assert names == ["settings", "submit", "guide", "help"]
    for name in names:
        result = qpm(world, name)
        assert result.ok is True, name  # not "unknown option"
        assert result.open_panel or name == "help", name
    for s in command["subcommands"]:
        assert set(s["descriptions"]) == {"en", "zh-CN", "zh-TW"}, s["name"]


@pytest.mark.parametrize("lang", ["en", "zh-CN", "zh-TW"])
def test_qpm_help_lists_every_declared_subcommand_and_nothing_else(world, lang: str) -> None:
    """help is written by hand; the hint list comes from extension.json. They must agree."""
    (entry,) = [e for e in world.host.ui_entries() if e["name"] == NAME]
    declared = {s["name"] for s in entry["commands"][0]["subcommands"]}
    lines = qpm(world, "help", lang).message.splitlines()
    # the rows are a table: the command column is padded to a fixed width, so a row is
    # `/qpm <word><padding><text>`. The bare `/qpm` row has only padding before its text.
    rows = [line for line in lines if line.startswith("/qpm")]
    listed = {m.group(1) for line in rows if (m := re.match(r"^/qpm ([a-z][a-z0-9_-]*) ", line))}
    assert listed == declared
    assert len(rows) == len(declared) + 1  # one row per subcommand, plus the bare /qpm


def test_qpm_help_does_not_claim_the_mode_is_on(world) -> None:
    # /qpm help selects nothing, so it must not say "mode is on" / "已进入"
    for lang in ("en", "zh-CN", "zh-TW"):
        text = qpm(world, "help", lang).message
        assert "mode is on" not in text and "已进入" not in text and "已進入" not in text
    assert qpm(world, "help").open_panel == ""


def test_qpm_is_a_command_without_a_toolbar_button(world) -> None:
    (entry,) = [e for e in world.host.ui_entries() if e["name"] == NAME]
    (command,) = entry["commands"]
    assert (command["name"], command["action"]) == ("qpm", "open_qpm")
    assert set(command["descriptions"]) == {"en", "zh-CN", "zh-TW"}
    assert entry["actions"] == []  # no extra button next to the three panel buttons
    assert [b["id"] for b in world.host.settings_actions(NAME)] == ["test_connection"]


@pytest.mark.parametrize(
    ("arg", "panel"),
    [
        ("", "guide"),
        ("guide", "guide"),
        ("start", "guide"),
        ("settings", "settings"),
        ("SETTINGS", "settings"),
        ("  submit  ", "submit"),
    ],
)
def test_qpm_opens_the_panel_the_argument_names(world, arg: str, panel: str) -> None:
    result = qpm(world, arg)
    assert result.open_panel == panel and result.ok is True and result.message == ""


def test_qpm_opens_only_panels_the_front_end_really_has(world) -> None:
    source = (EXT / "web" / "index.js").read_text(encoding="utf-8")
    for arg in ("", "settings", "submit"):
        assert f'id: "{qpm(world, arg).open_panel}"' in source


@pytest.mark.parametrize("lang", ["en", "zh-CN", "zh-TW", ""])
def test_qpm_help_lists_every_form_and_opens_nothing(world, lang: str) -> None:
    for arg in ("help", "?"):
        result = qpm(world, arg, lang)
        assert result.open_panel == "" and result.ok is True
        for word in ("/qpm settings", "/qpm submit", "/qpm help"):
            assert word in result.message


def test_qpm_help_follows_the_ui_language(world) -> None:
    assert "Get started" in qpm(world, "help", "en").message
    assert "快速上手" in qpm(world, "help", "zh-CN").message
    assert "快速上手" in qpm(world, "help", "zh-TW").message


def test_qpm_with_an_unknown_argument_says_so_opens_nothing_and_shows_the_usage(world) -> None:
    result = qpm(world, "frobnicate")
    assert result.ok is False and result.open_panel == ""
    assert "frobnicate" in result.message and "/qpm settings" in result.message


def test_qpm_does_not_echo_a_long_argument(world) -> None:
    result = qpm(world, "x" * 500)
    assert "x" * 41 not in result.message and result.ok is False


def test_qpm_never_touches_qsc_or_the_key(world, qsc) -> None:
    world.store.set("ext." + NAME, "qsc_api_key", KEY)
    for arg in ("", "settings", "submit", "help", "nope"):
        qpm(world, arg)
    assert qsc.requests == []


def test_qpm_does_not_clash_with_a_built_in_chat_command() -> None:
    from qai.platform.user_extensions import RESERVED_COMMAND_NAMES

    assert "qpm" not in RESERVED_COMMAND_NAMES


def test_test_connection_is_a_settings_button_and_not_a_chat_box_action(world) -> None:
    buttons = world.host.settings_actions(NAME)
    assert [(b["id"], b["requires_saved"]) for b in buttons] == [("test_connection", True)]
    assert buttons[0]["labels"]["zh-CN"] == "测试连接" and buttons[0]["labels"]["zh-TW"] == "測試連線"
    (entry,) = [e for e in world.host.ui_entries() if e["name"] == NAME]
    assert entry["actions"] == []


def test_test_connection_without_a_key_says_so_in_each_language_and_calls_nothing(
    world, monkeypatch
) -> None:
    mod = pkg(world, "qsc_client")
    monkeypatch.setattr(mod.net, "open_url", lambda *a, **k: pytest.fail("no key: no request"))
    en = press(world, "test_connection", values={}).message
    assert "No QSC API key is saved" in en
    decl, handler = world.host.action_handler(NAME, "test_connection")
    zh = asyncio.run(run_action(decl, handler, {}, lang="zh-CN"))
    assert zh.ok is False and "还没有保存 QSC API key" in zh.message
    tw = asyncio.run(run_action(decl, handler, {}, lang="zh-TW"))
    assert "尚未儲存 QSC API key" in tw.message


def test_test_connection_with_a_working_key_is_one_light_read_with_one_attempt(
    world, monkeypatch
) -> None:
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    mod = pkg(world, "qsc_client")
    seen: list[tuple[str, float]] = []

    def answer(req, timeout):
        seen.append((req.full_url, timeout))
        return _Resp({"data": []})

    monkeypatch.setattr(mod.net, "open_url", answer)
    world.env.settings = {"timeout": 45}
    decl, handler = world.host.action_handler(NAME, "test_connection")
    out = asyncio.run(run_action(decl, handler, {}, lang="zh-CN"))
    assert out.ok is True and out.message == "连接正常：已保存的 API key 可用。" and out.prompt == ""
    assert len(seen) == 1 and "/tools" in seen[0][0] and "pageSize=1" in seen[0][0]
    assert seen[0][1] == 45, "it uses the saved timeout"
    assert KEY not in repr(out)


@pytest.mark.parametrize("status", [500, 502])
def test_test_connection_does_not_retry_on_a_server_error_and_shows_what_qsc_said(
    world, monkeypatch, status
) -> None:
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    mod = pkg(world, "qsc_client")
    calls: list[int] = []

    def boom(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(
            req.full_url, status, "x", {}, io.BytesIO(b'{"message": "Upstream down", "traceId": "T-9"}')
        )

    monkeypatch.setattr(mod.net, "open_url", boom)
    monkeypatch.setattr(mod.time, "sleep", lambda s: pytest.fail("a test must not back off"))
    out = press(world, "test_connection")
    assert out.ok is False and len(calls) == 1
    assert "Upstream down" in out.message and "T-9" in out.message
    assert KEY not in out.message


def test_test_connection_with_a_rejected_key_asks_for_a_new_one(world, monkeypatch) -> None:
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    mod = pkg(world, "qsc_client")

    def reject(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "x", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(mod.net, "open_url", reject)
    decl, handler = world.host.action_handler(NAME, "test_connection")
    zh = asyncio.run(run_action(decl, handler, {}, lang="zh-CN"))
    assert zh.ok is False and "无效或已过期" in zh.message
    assert "invalid or expired" in press(world, "test_connection").message


def test_test_connection_reports_a_network_failure_without_a_stack_trace(world, monkeypatch) -> None:
    world.store.set(f"ext.{NAME}", "qsc_api_key", KEY)
    mod = pkg(world, "qsc_client")

    def down(req, timeout):
        raise urllib.error.URLError("proxy refused")

    monkeypatch.setattr(mod.net, "open_url", down)
    out = press(world, "test_connection")
    assert out.ok is False and "The connection test failed." in out.message
    assert "Traceback" not in out.message

@pytest.mark.parametrize("ok, available", [(False, True), (True, False), (True, None)])
def test_diff_download_requires_success_and_explicit_all_available(
    world, monkeypatch, ok, available
):
    mod = pkg(world, "skills.diff_download")
    monkeypatch.setattr(
        mod,
        "release_diff",
        lambda **kw: SimpleNamespace(
            ok=ok,
            data={"target_build": "T", "diff": {"all_available": available}},
            message="status",
        ),
    )

    def forbidden(**kw):
        pytest.fail("download must not run")

    monkeypatch.setattr(mod, "download_diff", forbidden)
    assert mod.release_diff_download(5, "B", client=FakeQsc()).message == "status"


def test_async_pagination_cap_is_explicit(world, monkeypatch):
    runner = pkg(world, "async_runner")
    monkeypatch.setattr(runner, "_MAX_RESULT_ITEMS", 2)
    captured = []

    def run(**kw):
        captured.append(kw["worker_fn"](runner.AsyncJob("j", "test")))
        return "j"

    monkeypatch.setattr(runner, "submit_async_job", run)

    class Client:
        def get(self, path, params=None):
            if path == "/status":
                return {"status": "Complete"}
            return {"total": 9, "data": [{"changeRequestId": params["pageNumber"]}]}

    runner.poll_qsc_async(
        Client(), lambda: {"id": "r"}, lambda _: "/status", lambda _: "/results", "test"
    )
    out = captured[0]
    assert out.data["result"]["truncated"] is True
    assert len(out.data["result"]["data"]) == 2
    assert "truncated" in out.message


def test_each_poll_logs_status_and_key_names_at_info_and_the_body_only_at_debug(
    world, monkeypatch, caplog
):
    runner = pkg(world, "async_runner")
    captured = []

    def run(**kw):
        captured.append(kw["worker_fn"](runner.AsyncJob("j1", "test")))
        return "j1"

    monkeypatch.setattr(runner, "submit_async_job", run)
    monkeypatch.setattr(runner._stop, "wait", lambda _t=None: False)  # no real 30 s sleeps
    answers = iter(
        [
            {"status": "InProgress", "internalLink": "https://internal.corp.example/x"},
            {"status": "Complete", "data": []},
        ]
    )

    class Client:
        def get(self, path, params=None):
            return next(answers)

    ext_logger = f"qai.user_extension.{NAME}"
    with caplog.at_level(logging.DEBUG, logger=ext_logger):
        runner.poll_qsc_async(
            Client(), lambda: {"id": "r"}, lambda _: "/s", lambda _: "/s", "test", poll_interval=0
        )
    assert captured[0].ok
    lines = [(r.levelno, r.getMessage()) for r in caplog.records]
    info = [m for lvl, m in lines if lvl == logging.INFO and "poll #" in m]
    debug = [m for lvl, m in lines if lvl == logging.DEBUG and "body=" in m]
    assert len(info) == 2
    assert "status='inprogress'" in info[0] and "status='complete'" in info[1]
    assert "keys=[internalLink,status]" in info[0]
    assert all("internal.corp.example" not in line for line in info)  # values stay out of INFO
    assert len(debug) == 2 and "internal.corp.example" in debug[0]


def test_poll_body_log_is_one_bounded_line(world):
    runner = pkg(world, "async_runner")
    text = runner._body_for_log({"a": "x\ny\u0000" + "z" * 5000})
    assert len(text) <= runner._BODY_LOG_MAX and "\n" not in text and "\x00" not in text


def _run_job(runner, worker):
    """Run a real async job to its end and return the ext-logger INFO lines."""
    job_id = runner.submit_async_job("test job", worker)
    assert runner.wait_for_job(job_id, timeout=5) is not None
    # the end line is written by the job thread right after it publishes the result
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and runner.get_job_status(job_id)["state"] not in (
        "done",
        "failed",
    ):
        time.sleep(0.01)
    return job_id


@pytest.mark.parametrize(
    "result, expect",
    [
        ("ok", "outcome=ok polls=2"),
        ("timeout", "outcome=timeout"),
        ("stopped", "outcome=stopped"),
        ("failed", "outcome=failed"),
        ("raise", "outcome=error"),
    ],
)
def test_a_finished_job_logs_one_end_line_with_outcome_and_reason(
    world, caplog, result, expect
):
    runner = pkg(world, "async_runner")
    skill = pkg(world, "skills.st_skills").SkillResult
    messages = {
        "timeout": "The async job timed out (waited more than 1800s, polled 3 time(s)).",
        "stopped": "The job was stopped because the extension was reloaded or disabled.",
        "failed": "The async job failed: see https://internal.corp.example/x?k=1 for detail",
    }

    def worker(job):
        job.poll_count = 2
        if result == "raise":
            raise RuntimeError("boom at https://internal.corp.example/y")
        return skill(ok=result == "ok", message=messages.get(result, "fine"))

    with caplog.at_level(logging.INFO, logger=f"qai.user_extension.{NAME}"):
        job_id = _run_job(runner, worker)
        # the end line is logged after the state flips; give the thread a moment
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(
            "ended" in r.getMessage() for r in caplog.records
        ):
            time.sleep(0.01)
    ends = [r.getMessage() for r in caplog.records if f"job {job_id} ended" in r.getMessage()]
    assert len(ends) == 1 and expect in ends[0]
    if result == "ok":
        assert "reason=" not in ends[0]
    else:
        assert "reason=" in ends[0]
    assert "internal.corp.example" not in ends[0]  # URLs never reach the log


def test_the_end_line_reason_is_one_short_line(world):
    runner = pkg(world, "async_runner")
    text = runner._reason_for_log("a\nb\u0000 " + "z" * 5000)
    assert len(text) <= runner._REASON_LOG_MAX and "\n" not in text and "\x00" not in text


def test_the_qsc_request_id_is_logged_once_the_job_is_accepted(world, monkeypatch, caplog):
    runner = pkg(world, "async_runner")
    monkeypatch.setattr(runner._stop, "wait", lambda _t=None: False)

    class Client:
        def get(self, path, params=None):
            return {"status": "Complete", "data": []}

    with caplog.at_level(logging.INFO, logger=f"qai.user_extension.{NAME}"):
        job_id = runner.poll_qsc_async(
            Client(), lambda: {"requestId": "cdf48f06-bd61"}, lambda _: "/s", lambda _: "/s", "t"
        )
        assert runner.wait_for_job(job_id, timeout=5) is not None
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"async job {job_id} accepted requestId=cdf48f06-bd61" in text


def test_the_tool_line_carries_the_duration(world, monkeypatch, caplog):
    monkeypatch.setattr(
        pkg(world, "dispatcher"), "dispatch", lambda *a, **kw: SimpleNamespace(ok=True, message="m")
    )
    with caplog.at_level(logging.INFO, logger=f"qai.user_extension.{NAME}"):
        call(world, "qpm_query", intent="get_cr_detail", params={"cr_ids": [1]})
    lines = [r.getMessage() for r in caplog.records if "tool intent=" in r.getMessage()]
    assert len(lines) == 1
    assert "ok=True" in lines[0] and re.search(r"duration_ms=\d+", lines[0])


def test_unknown_image_status_blocks_even_with_not_fixed_row(world, monkeypatch):
    cr = pkg(world, "skills.cr_skills")
    monkeypatch.setattr(
        cr,
        "search_cr_in_build",
        lambda *a, **kw: SimpleNamespace(
            ok=True,
            data={
                "result": {
                    "data": [
                        {"changeRequestId": 11, "crStatus": "Not Fixed"},
                        {"changeRequestId": 11},
                    ]
                }
            },
            message="ok",
        ),
    )
    ws = pkg(world, "skills.write_skills")
    assert ws._search_fixed(FakeQsc(), [11], "B")[0] == {11: "Unknown"}


@pytest.mark.parametrize(
    "row, expected",
    [
        ({"crStatus": "Fixed", "status": "Not Fixed"}, "Fixed"),
        ({}, "Unknown"),
    ],
)
def test_search_display_and_ledger_use_same_status(world, monkeypatch, row, expected):
    cr = pkg(world, "skills.cr_skills")
    led = pkg(world, "ledger")
    monkeypatch.setattr(
        cr,
        "get_job_status",
        lambda _: {
            "state": "done",
            "elapsed_s": 1,
            "description": "search",
            "kind": "search_cr",
            "build_id": "B",
        },
    )
    monkeypatch.setattr(
        cr,
        "get_job_result",
        lambda _: SimpleNamespace(
            ok=True, data={"result": {"data": [{"changeRequestId": 11, **row}]}}
        ),
    )
    batch = []
    monkeypatch.setattr(led, "upsert_batch", lambda rows, **kw: batch.extend(rows))
    out = cr.check_async_job("j")
    assert f"[{expected}]" in out.message
    assert batch[0]["status"] == expected


def test_non_retry_post_network_failure_has_one_attempt(world, monkeypatch):
    mod = pkg(world, "qsc_client")
    calls = []

    def fail(*a, **kw):
        calls.append(1)
        raise urllib.error.URLError("simulated timeout")

    monkeypatch.setattr(mod.net, "open_url", fail)
    with pytest.raises(mod.QSCError):
        mod.QSCClient(api_key="fake-test-key").post("/write", retry=False)
    assert len(calls) == 1


@pytest.mark.parametrize("key", ["data", "changeRequests"])
def test_partial_search_is_incomplete_without_speculative_paging(world, monkeypatch, key):
    runner = pkg(world, "async_runner")
    cr = pkg(world, "skills.cr_skills")
    ws = pkg(world, "skills.write_skills")
    captured, calls = [], []

    def run(**kw):
        captured.append(kw["worker_fn"](runner.AsyncJob("j", "test")))
        return "j"

    class Client:
        def get(self, path, params=None):
            calls.append(path)
            return {
                "searchStatus": "Complete",
                "total": 2,
                key: [{"changeRequestId": 11, "crStatus": "Not Fixed"}],
            }

    monkeypatch.setattr(runner, "submit_async_job", run)
    runner.poll_qsc_async(
        Client(), lambda: {"id": "r"}, lambda _: "/search/r", lambda _: "/search/r", "search"
    )
    out = captured[0]
    assert calls == ["/search/r"]
    assert out.data["result"]["truncated"] is True
    assert out.data["result"]["incomplete"] is True
    monkeypatch.setattr(cr, "search_cr_in_build", lambda *a, **kw: out)
    assert ws._search_fixed(Client(), [11], "B")[1]
    assert cr._search_ledger_batch(out.data["result"], "B")[0]["status"] == "Unknown"


@pytest.mark.parametrize(
    "rows, requested, expected",
    [
        ([], None, False),
        ([("A", "SP_BUILD_DIFF_AVAILABLE")], ["A", "B"], False),
        ([("A", "SP_BUILD_DIFF_AVAILABLE"), ("A", "SP_BUILD_DIFF_AVAILABLE")], ["A"], False),
        ([("A", "SP_BUILD_DIFF_AVAILABLE"), ("A", "NOT_AVAILABLE")], ["A"], False),
        ([("A", "Unknown")], ["A"], False),
        ([("A", "SP_BUILD_DIFF_AVAILABLE")], ["A"], True),
        ([("A", "SP_BUILD_DIFF_AVAILABLE")], None, True),
    ],
)
def test_diff_status_requires_unique_requested_evidence(world, rows, requested, expected):
    cr = pkg(world, "skills.cr_skills")

    class Client:
        def post(self, *a, **kw):
            return {"softwareDistroList": [{"distroName": n, "status": s} for n, s in rows]}

    out = cr.get_diff_status("B", "T", requested, client=Client())
    assert out.data["all_available"] is expected
    if requested and not expected:
        assert out.data["availability_issues"]
        assert "Availability not confirmed" in out.message


@pytest.mark.parametrize(
    "statuses, expected",
    [
        (["Unknown", "Not Fixed"], "Unknown"),
        (["Queued", "Not Fixed"], "Queued"),
        # NotApplicable describes one image: it never hides what the other images say
        (["NotApplicable", "Not Fixed"], "Not Fixed"),
        (["NotApplicable", "Upon Request"], "Upon Request"),
        (["NotApplicable", "DefectFound"], "DefectFound"),
        (["NotApplicable", "Fixed"], "Fixed"),
        (["NotApplicable", "Fixed", "Not Fixed"], "Not Fixed"),
        (["NotApplicable", "NotApplicable"], "NotApplicable"),
        (["NotApplicable", "Queued"], "Queued"),
        (["NotApplicable", "strange"], "Unknown"),
        (["Fixed", "Not Fixed"], "Not Fixed"),
        (["Fixed", "Fixed"], "Fixed"),
        (["strange", "Fixed"], "Unknown"),
    ],
)
@pytest.mark.parametrize("reverse", [True, False])
def test_multi_image_verdict_shared_by_display_ledger_and_write(
    world, monkeypatch, statuses, expected, reverse
):
    cr = pkg(world, "skills.cr_skills")
    ws = pkg(world, "skills.write_skills")
    rows = [{"changeRequestId": 11, "crStatus": s} for s in statuses]
    if reverse:
        rows.reverse()
    raw = {"data": rows}
    assert cr.aggregate_cr_search_statuses(rows) == {11: expected}
    assert cr._interpret_cr_search_result(raw).count("CR 11") == 1
    assert f"[{expected}]" in cr._interpret_cr_search_result(raw)
    assert cr._search_ledger_batch(raw, "B") == [{"cr_id": 11, "build_id": "B", "status": expected}]
    monkeypatch.setattr(
        cr,
        "search_cr_in_build",
        lambda *a, **kw: SimpleNamespace(ok=True, data={"result": raw}, message="ok"),
    )
    assert ws._search_fixed(FakeQsc(), [11], "B") == ({11: expected}, "")


_MIXED_ROWS = [
    {"changeRequestId": 11, "crStatus": "Not Fixed", "softwareImageBuild": "LE.VM.1.0-1"},
    {"changeRequestId": 11, "crStatus": "NotApplicable", "softwareImageBuild": "CAMERA.1.0-2"},
    {"changeRequestId": 22, "crStatus": "Not Fixed", "softwareImageBuild": "MPSS.1.0-3"},
    {"changeRequestId": 22, "crStatus": "Not Fixed", "softwareImageBuild": "ADSP.1.0-4"},
]


def test_image_notes_list_who_says_what_only_where_images_disagree(world):
    cr = pkg(world, "skills.cr_skills")
    notes = cr.image_verdict_notes(_MIXED_ROWS)
    assert set(notes) == {11}  # CR 22: both images agree, nothing to explain
    assert "LE.VM.1.0-1=Not Fixed" in notes[11] and "CAMERA.1.0-2=NotApplicable" in notes[11]


def test_image_notes_are_capped_and_survive_rows_without_an_image_name(world):
    cr = pkg(world, "skills.cr_skills")
    rows = [{"changeRequestId": 5, "crStatus": "Fixed"}] + [
        {"changeRequestId": 5, "crStatus": "Not Fixed", "softwareImageBuild": f"IMG{i}"}
        for i in range(20)
    ]
    note = cr.image_verdict_notes(rows)[5]
    assert note.startswith("?=Fixed") and note.endswith("(+9 more)")


def test_search_output_shows_the_images_behind_a_mixed_verdict(world):
    cr = pkg(world, "skills.cr_skills")
    text = cr._interpret_cr_search_result({"data": _MIXED_ROWS})
    assert "CR 11 [Not Fixed]" in text and "CR 22 [Not Fixed]" in text
    assert text.count("per image:") == 1  # only CR 11
    assert "CAMERA.1.0-2=NotApplicable" in text


def test_a_cr_not_applicable_on_one_image_but_not_fixed_on_another_can_be_requested(
    world, qsc, monkeypatch
):
    """Vivo case 08830982: such CRs were silently left out of every request."""
    cr = pkg(world, "skills.cr_skills")
    monkeypatch.setattr(
        cr,
        "search_cr_in_build",
        lambda *a, **kw: SimpleNamespace(
            ok=True, data={"result": {"data": _MIXED_ROWS[:2]}}, message="ok"
        ),
    )
    out = check(world, kind="add_cr", cr_ids="11")
    assert out["ok"] and out["ready"], out["message"]
    assert "Images disagree" in out["summary"]
    assert "LE.VM.1.0-1=Not Fixed" in out["summary"]
    assert "CAMERA.1.0-2=NotApplicable" in out["summary"]


def test_a_cr_not_applicable_on_every_image_is_still_stopped(world, qsc, monkeypatch):
    cr = pkg(world, "skills.cr_skills")
    rows = [
        {"changeRequestId": 11, "crStatus": "NotApplicable", "softwareImageBuild": "A"},
        {"changeRequestId": 11, "crStatus": "NotApplicable", "softwareImageBuild": "B"},
    ]
    monkeypatch.setattr(
        cr,
        "search_cr_in_build",
        lambda *a, **kw: SimpleNamespace(ok=True, data={"result": {"data": rows}}, message="ok"),
    )
    out = check(world, kind="add_cr", cr_ids="11")
    assert not out["ok"] and not out["ready"] and "clear Not Fixed" in out["message"]
    assert qsc.added == []


def _done(rows):
    return SimpleNamespace(ok=True, data={"result": {"data": rows}}, message="ok")


def _row(cid, status="Upon Request", image="IMG"):
    return {"changeRequestId": cid, "crStatus": status, "softwareImageBuild": image}


def _fake_jobs(cr, monkeypatch, answer):
    """Replace the QSC job layer: ``answer(ids)`` is what the job for those CR ids finishes with."""
    jobs: dict[str, tuple[int, ...]] = {}
    started: list[tuple[int, ...]] = []

    def start(c, ids, build_id, description, **kw):
        jid = f"job{len(jobs)}"
        jobs[jid] = tuple(ids)
        started.append(tuple(ids))
        return jid

    monkeypatch.setattr(cr, "_start_search", start)
    monkeypatch.setattr(cr, "wait_for_job", lambda jid, timeout: answer(jobs[jid]))
    return started


def test_a_complete_search_that_left_crs_out_is_asked_again_for_those_crs(world, monkeypatch):
    """QSC 2026-12-14: 'Complete' with 5 of 16 CRs; the other 11 were fine when asked alone."""
    cr = pkg(world, "skills.cr_skills")

    def answer(ids):
        if len(ids) > 1:  # the batch: only CR 1 comes back
            return _done([_row(1, "Not Fixed")])
        return _done([_row(ids[0])])

    started = _fake_jobs(cr, monkeypatch, answer)
    out = cr.search_cr_in_build([1, 2, 3], "B", wait=True, client=object())

    assert started == [(1, 2, 3), (2,), (3,)]  # only the missing CRs are asked again
    assert out.ok
    assert "CR 1 [Not Fixed]" in out.message and "CR 2 [Upon Request]" in out.message
    assert "CR 3 [Upon Request]" in out.message
    assert "left out 2 of the 3 CRs" in out.message and "[no result]" not in out.message
    rows = out.data["result"]["data"]  # the write checks read this, so they see all three
    assert {r["changeRequestId"] for r in rows} == {1, 2, 3}


def test_a_cr_with_no_row_even_alone_is_named_and_never_read_as_not_fixed(world, monkeypatch):
    cr = pkg(world, "skills.cr_skills")

    def answer(ids):
        if ids == (3,):
            return _done([])  # QSC: Complete, 0 rows (what a non-existent CR also gets)
        return _done([_row(i, "Not Fixed") for i in ids if i != 3])

    _fake_jobs(cr, monkeypatch, answer)
    out = cr.search_cr_in_build([1, 3], "B", wait=True, client=object())

    assert out.ok
    assert "CR 1 [Not Fixed]" in out.message
    assert "[no result] CR 3" in out.message and "NOT a verdict" in out.message
    assert "CR 3 [" not in out.message  # no verdict line for it

    ws = pkg(world, "skills.write_skills")
    status_map, err = ws._search_fixed(FakeQsc(), [1, 3], "B")
    assert err == "" and status_map == {1: "Not Fixed"}  # CR 3 has no status -> the write stops


def test_a_search_that_answered_everything_is_not_repeated(world, monkeypatch):
    cr = pkg(world, "skills.cr_skills")
    started = _fake_jobs(cr, monkeypatch, lambda ids: _done([_row(i) for i in ids]))
    out = cr.search_cr_in_build([1, 2], "B", wait=True, client=object())
    assert started == [(1, 2)]
    assert "left out" not in out.message and "[no result]" not in out.message


def test_when_every_cr_is_missing_each_is_asked_for_alone(world, monkeypatch):
    cr = pkg(world, "skills.cr_skills")

    def answer(ids):
        return _done([] if len(ids) > 1 else [_row(ids[0], "Fixed")])

    started = _fake_jobs(cr, monkeypatch, answer)
    out = cr.search_cr_in_build([5, 6], "B", wait=True, client=object())
    assert started == [(5, 6), (5,), (6,)]
    assert "CR 5 [Fixed]" in out.message and "CR 6 [Fixed]" in out.message


def test_the_one_by_one_fallback_for_a_stuck_batch_also_names_crs_without_a_row(
    world, monkeypatch
):
    cr = pkg(world, "skills.cr_skills")
    stuck = SimpleNamespace(
        ok=False,
        data={"timed_out": True, "last_status": "Pending", "request_id": "rid"},
        message="pending",
    )

    def answer(ids):
        if len(ids) > 1:
            return stuck
        return _done([_row(ids[0], "Fixed")] if ids == (1,) else [])

    _fake_jobs(cr, monkeypatch, answer)
    out = cr.search_cr_in_build([1, 2], "B", wait=True, client=object())
    assert "CR 1 [Fixed]" in out.message
    assert "[no result] CR 2" in out.message


def test_an_unknown_status_value_is_shown_by_name_not_just_as_unknown(world):
    cr = pkg(world, "skills.cr_skills")
    rows = [
        {"changeRequestId": 11, "crStatus": "Pending Review", "softwareImageBuild": "A"},
        {"changeRequestId": 22, "softwareImageBuild": "B"},  # no status at all
        {"changeRequestId": 33, "crStatus": "Fixed", "softwareImageBuild": "C"},
    ]
    assert cr.unrecognised_cr_statuses(rows) == {11: ["Pending Review"], 22: ["<none>"]}
    text = cr._interpret_cr_search_result({"data": rows})
    assert "CR 11 [Unknown]" in text and "unrecognised crStatus 'Pending Review'" in text
    assert "unrecognised crStatus '<none>'" in text
    assert "QSC may have added a value" in text
    assert text.count("unrecognised crStatus") == 2  # CR 33 is fine


def test_the_write_check_names_the_unknown_status_value_that_stopped_it(world, qsc, monkeypatch):
    cr = pkg(world, "skills.cr_skills")
    rows = [{"changeRequestId": 11, "crStatus": "Pending Review", "softwareImageBuild": "A"}]
    monkeypatch.setattr(
        cr,
        "search_cr_in_build",
        lambda *a, **kw: SimpleNamespace(ok=True, data={"result": {"data": rows}}, message="ok"),
    )
    out = check(world, kind="add_cr", cr_ids="11")
    assert not out["ok"] and not out["ready"]
    assert "Unrecognised crStatus values" in out["message"]
    assert "CR 11: ['Pending Review']" in out["message"]
    assert qsc.added == []


class _SrList:
    """A QSC client that can list the user's SRs and read one back; counts what it was asked."""

    def __init__(self, listed=(), details=None, list_error=None):
        self.listed = list(listed)
        self.details = details or {}
        self.list_error = list_error
        self.paths: list[str] = []

    def get_all_pages(self, path, params=None, page_size=50, max_items=50):
        self.paths.append(path)
        if self.list_error:
            raise self.list_error
        return list(self.listed)

    def get(self, path, params=None):
        self.paths.append(path)
        return self.details[int(path.rsplit("/", 1)[1])]

    def _headers(self):
        return {}


def _sr(sid, product="SP"):
    return {"standardRequestId": sid, "softwareProduct": product, "status": "Active"}


def _detail(*cr_ids):
    return {"status": "Active", "changeRequests": [{"changeRequestNumber": c} for c in cr_ids]}


def _create_that_ends_unknown(world, monkeypatch, client, how="500", **kw):
    """Run the real _do_create_sr with a POST that ends in an unknown outcome; count the POSTs."""
    ws = pkg(world, "skills.write_skills")
    monkeypatch.setattr(pkg(world, "config"), "read_user_id", lambda: "jsmith")
    monkeypatch.setattr(ws, "_VERIFY_INITIAL_WAIT", 0)
    monkeypatch.setattr(ws, "_VERIFY_RETRY_WAIT", 0)
    posts: list[str] = []

    class Response:
        status = 200

        def __init__(self):
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def open_url(req, timeout=None):
        posts.append(req.get_method())
        if how == "500":
            raise urllib.error.HTTPError(
                req.full_url, 500, "x", {}, io.BytesIO(b'{"message":"Unexpected upstream error"}')
            )
        if how == "network":
            raise urllib.error.URLError("boom")
        return Response()  # 200 without a resource id

    monkeypatch.setattr(ws.net, "open_url", open_url)
    out = ws._do_create_sr(client, "SP", [11, 12], **kw)
    assert posts == ["POST"], "the create is sent exactly once, whatever the outcome"
    return out


@pytest.mark.parametrize("how", ["500", "network", "no_id"])
def test_a_create_with_an_unknown_outcome_finds_the_sr_it_may_have_made(world, monkeypatch, how):
    client = _SrList([_sr(1), _sr(7)], {7: _detail(11, 12)})
    out = _create_that_ends_unknown(world, monkeypatch, client, how, before_ids={1})
    assert not out.ok and out.data["submission_status"] == "found_after_error"
    assert out.data["found_sr_ids"] == [7]
    assert "SR 7" in out.message and "Do not submit again" in out.message
    assert not any(p == "/chipSoftware/standardRequests/1" for p in client.paths)  # old: not read


@pytest.mark.parametrize("how", ["500", "network", "no_id"])
def test_nothing_found_never_says_a_resubmit_is_safe(world, monkeypatch, how):
    client = _SrList([_sr(1)], {1: _detail(11, 12)})
    out = _create_that_ends_unknown(world, monkeypatch, client, how, before_ids={1})
    assert not out.ok and out.data["submission_status"] == "not_found_yet"
    assert out.data["found_sr_ids"] == []
    assert "can lag" in out.message and "Looked 3 time(s)" in out.message
    assert "safe" not in out.message.lower()
    assert "Nothing was resubmitted automatically" in out.message


def test_a_new_sr_for_other_crs_or_another_product_is_not_taken_for_this_one(world, monkeypatch):
    client = _SrList([_sr(1), _sr(8), _sr(9, "OTHER")], {8: _detail(11, 99), 9: _detail(11, 12)})
    out = _create_that_ends_unknown(world, monkeypatch, client, before_ids={1})
    assert out.data["submission_status"] == "not_found_yet"


def test_an_old_sr_with_the_same_crs_is_not_counted_as_new(world, monkeypatch):
    client = _SrList([_sr(1)], {1: _detail(11, 12)})
    out = _create_that_ends_unknown(world, monkeypatch, client, before_ids={1})
    assert out.data["submission_status"] == "not_found_yet"


def test_a_new_sr_whose_crs_cannot_be_read_is_still_reported(world, monkeypatch):
    client = _SrList([_sr(7)], {})  # reading SR 7 back raises KeyError
    out = _create_that_ends_unknown(world, monkeypatch, client, before_ids=set())
    assert out.data["submission_status"] == "found_after_error"
    assert out.data["found_sr_ids"] == [7]


@pytest.mark.parametrize("kw", [{}, {"before_ids": None}])
def test_without_a_list_taken_before_the_check_keeps_the_old_advice(world, monkeypatch, kw):
    client = _SrList([_sr(7)], {7: _detail(11, 12)})
    out = _create_that_ends_unknown(world, monkeypatch, client, **kw)
    assert out.data["submission_status"] == "unknown"
    assert "First check whether a new SR appeared" in out.message
    assert client.paths == []  # nothing was looked at


def test_a_list_that_cannot_be_read_degrades_without_raising(world, monkeypatch):
    client = _SrList(list_error=RuntimeError("down"))
    out = _create_that_ends_unknown(world, monkeypatch, client, before_ids={1})
    assert out.data["submission_status"] == "unknown"
    assert "First check whether a new SR appeared" in out.message


@pytest.mark.parametrize("long", [True, False])
def test_long_comments_are_named_as_a_suspected_cause_but_never_block(world, monkeypatch, long):
    client = _SrList([_sr(1)], {1: _detail(11, 12)})
    comments = "x" * (516 if long else 77)
    out = _create_that_ends_unknown(
        world, monkeypatch, client, before_ids={1}, comments=comments
    )
    assert ("516-character comment" in out.message) is long


def test_the_list_is_taken_at_the_check_stage_and_given_to_the_create(
    world, qsc, monkeypatch
) -> None:
    ws = pkg(world, "skills.write_skills")
    monkeypatch.setattr(ws, "_my_sr_snapshot", lambda client: {5, 6})
    seen: dict = {}

    def create(client, sp, ids, comments="", family=None, *, before_ids=None):
        seen["before_ids"] = before_ids
        return SimpleNamespace(ok=True, message="created", data=None)

    monkeypatch.setattr(ws, "_do_create_sr", create)
    out = route(
        world,
        "POST",
        "write/prepare",
        {"kind": "create_sr", "sp": "SP.1", "cr_ids": ["7"], "base_build": "BASE.1"},
    )
    assert out["ready"] and seen == {}  # taken now, nothing created yet
    assert confirm(world, out["token"])["ok"]
    assert seen["before_ids"] == {5, 6}


def _remember(world, cr_id, status, build="B"):
    """What an earlier search left in the ledger."""
    pkg(world, "ledger").upsert_judgment(cr_id, build, status)


def test_an_answer_that_changed_since_the_last_search_is_shown_not_silently_replaced(
    world, monkeypatch
):
    cr = pkg(world, "skills.cr_skills")
    _remember(world, 1, "Fixed")
    _fake_jobs(cr, monkeypatch, lambda ids: _done([_row(i, "Not Fixed") for i in ids]))
    out = cr.search_cr_in_build([1], "B", wait=True, client=object())
    assert "CR 1 [Not Fixed]" in out.message
    assert "[changed] CR 1 -> was Fixed when read on" in out.message
    assert "now Not Fixed" in out.message
    assert set(out.data["drift"]) == {1}
    assert pkg(world, "ledger").get_judgment(1, "B")["status"] == "Not Fixed"  # then it is updated
    assert "read 20" in out.message  # the header says when the search was read


def test_an_unchanged_answer_or_a_first_look_adds_no_change_note(world, monkeypatch):
    cr = pkg(world, "skills.cr_skills")
    _remember(world, 1, "Not Fixed")
    _fake_jobs(cr, monkeypatch, lambda ids: _done([_row(i, "Not Fixed") for i in ids]))
    out = cr.search_cr_in_build([1, 2], "B", wait=True, client=object())  # CR 2: never seen
    assert "[changed]" not in out.message and "drift" not in out.data


def test_a_verdict_that_was_still_queued_turning_definite_is_progress_not_a_change(
    world, monkeypatch
):
    cr = pkg(world, "skills.cr_skills")
    _remember(world, 1, "Queued")
    _fake_jobs(cr, monkeypatch, lambda ids: _done([_row(i, "Fixed") for i in ids]))
    out = cr.search_cr_in_build([1], "B", wait=True, client=object())
    assert "[changed]" not in out.message


def test_an_empty_answer_after_a_real_one_is_flagged_as_possibly_transient(world, monkeypatch):
    """4630036 had 3 rows on 12-04, 0 rows on 12-14, one row a few minutes later."""
    cr = pkg(world, "skills.cr_skills")
    _remember(world, 1, "Upon Request")
    _fake_jobs(cr, monkeypatch, lambda ids: _done([]))
    out = cr.search_cr_in_build([1], "B", wait=True, client=object())
    assert "[no result] CR 1" in out.message
    assert "QSC answered Upon Request on" in out.message and "returns no row now" in out.message
    assert pkg(world, "ledger").get_judgment(1, "B")["status"] == "Upon Request"  # not erased


def test_a_ledger_that_cannot_be_read_never_breaks_the_search(world, monkeypatch):
    cr = pkg(world, "skills.cr_skills")

    def broken(*a, **kw):
        raise RuntimeError("disk")

    monkeypatch.setattr(pkg(world, "ledger"), "query_judgments", broken)
    _fake_jobs(cr, monkeypatch, lambda ids: _done([_row(i, "Fixed") for i in ids]))
    out = cr.search_cr_in_build([1], "B", wait=True, client=object())
    assert out.ok and "CR 1 [Fixed]" in out.message and "[changed]" not in out.message


def test_the_write_confirmation_shows_answers_that_changed(world, qsc, monkeypatch):
    cr = pkg(world, "skills.cr_skills")
    rows = [_row(11, "Not Fixed")]
    monkeypatch.setattr(
        cr,
        "search_cr_in_build",
        lambda *a, **kw: SimpleNamespace(
            ok=True,
            data={
                "result": {"data": rows},
                "drift": {11: "was Fixed when read on 2026-12-04, now Not Fixed"},
            },
            message="ok",
        ),
    )
    out = check(world, kind="add_cr", cr_ids="11")
    assert out["ok"] and out["ready"], out["message"]
    assert "answer changed since an earlier check" in out["summary"]
    assert "CR 11: was Fixed when read on 2026-12-04, now Not Fixed" in out["summary"]


@pytest.mark.parametrize("extra", [False, True])
def test_create_sr_retains_rejected_readback_without_claiming_delivery(world, monkeypatch, extra):
    ws = pkg(world, "skills.write_skills")
    detail = {
        "status": "Rejected",
        "changeRequests": [{"changeRequestNumber": 11, "status": "Rejected"}],
    }
    if extra:
        detail["changeRequests"].append({"changeRequestNumber": 12, "status": "Accepted"})

    class Response:
        status = 201

        def __init__(self):
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"standardRequestId": 5}'

    class Client(FakeQsc):
        def get(self, *a, **kw):
            return detail

    monkeypatch.setattr(ws.net, "open_url", lambda *a, **kw: Response())
    out = ws._do_create_sr(Client(), "SP", [11])
    assert out.data["submission_status"] == "created"
    assert out.data["verification_status"] == ("unverified" if extra else "cr_list_matches")
    assert out.ok is not extra
    assert out.data["status"] == "Rejected"
    assert out.data["crs"][0]["status"] == "Rejected"
    assert out.data["read_back"] == detail
    assert "does not prove acceptance or delivery" in out.message
    assert "Rejected CRs do not negate SR creation" in out.message


@pytest.mark.parametrize("slow_stage", ["submit", "page"])
def test_async_deadline_includes_submit_and_checks_after_page(world, monkeypatch, slow_stage):
    runner = pkg(world, "async_runner")
    clock, captured, calls = [0.0], [], []
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])

    def run(**kw):
        captured.append(kw["worker_fn"](runner.AsyncJob("j", "test")))
        return "j"

    def submit():
        if slow_stage == "submit":
            clock[0] = 2.0
        return {"id": "r"}

    class Client:
        def get(self, path, params=None):
            calls.append((path, dict(params or {})))
            if path == "/status":
                return {"status": "Complete"}
            if params["pageNumber"] == 1:
                clock[0] = 2.0
            return {"total": 3, "data": [{"changeRequestId": params["pageNumber"]}]}

    monkeypatch.setattr(runner, "submit_async_job", run)
    runner.poll_qsc_async(
        Client(), submit, lambda _: "/status", lambda _: "/results", "test", max_wait=1
    )
    if slow_stage == "submit":
        assert not calls
        assert not captured[0].ok
        assert "timed out" in captured[0].message
    else:
        assert captured[0].data["result"]["incomplete"] is True
        assert len(calls) == 3


@pytest.mark.parametrize(
    "rows",
    [
        [{"changeRequestId": 2}],
        [{"area": "WLAN"}],
        [None],
        [{"changeRequestId": 1}, {"changeRequestId": 1}],
    ],
)
def test_cr_details_reject_wrong_missing_and_duplicate_ids(world, rows):
    class Client:
        def post(self, *a, **kw):
            return {"crDetails": rows}

    result = pkg(world, "skills.st_skills").get_cr_details([1], client=Client())
    assert not result.ok


def test_cr_details_only_show_actual_fields_and_do_not_substitute_area_for_subsystem(world):
    class Client:
        def post(self, *a, **kw):
            return {
                "crDetails": [
                    {
                        "changeRequestId": 1,
                        "area": "WLAN",
                        "status": "",
                        "severity": None,
                        "problemDescription": "full problem",
                    }
                ]
            }

    result = pkg(world, "skills.st_skills").get_cr_details([1], client=Client())
    assert result.ok
    assert result.data["crs"] == [
        {"changeRequestId": 1, "area": "WLAN", "problemDescription": "full problem"}
    ]
    for absent in ("Title:", "Status:", "Severity:", "Subsystem:", "not returned"):
        assert absent not in result.message


def test_cr_details_can_show_an_extra_field_if_it_is_really_returned(world):
    class Client:
        def post(self, *a, **kw):
            return {
                "crDetails": [{"changeRequestId": 1, "title": "real title", "status": "Accepted"}]
            }

    result = pkg(world, "skills.st_skills").get_cr_details([1], client=Client())
    assert (
        result.ok and "Title: real title" in result.message and "Status: Accepted" in result.message
    )


def test_cr_details_partial_batch_reports_missing_ids_not_missing_optional_fields(world):
    class Client:
        def post(self, *a, **kw):
            return {"crDetails": [{"changeRequestId": 1, "changeDescription": "change"}]}

    result = pkg(world, "skills.st_skills").get_cr_details([1, 2], client=Client())
    assert not result.ok and result.data["missing_cr_ids"] == [2]
    assert "CR 1" in result.message and "[2]" in result.message
    assert "not returned" not in result.message


def test_cr_display_instructions_require_original_values_without_extra_status_explanation(world):
    prompt = (EXT / "prompts" / "active.md").read_text(encoding="utf-8")
    assert "Preserve CR field values verbatim in their original language" in prompt
    assert "Translate only if the user explicitly requests" in prompt
    assert 'Do not append an unsolicited "About status"' in prompt
    description = world.sink.tools["qpm_query"][1]["function"]["description"]
    assert "verbatim in their original language" in description
    assert "Do not append an unsolicited" in description


def test_cr_detail_preserves_repeated_english_content_exactly(world):
    original = "If NR response recevied with other IE's then return status as Failure"
    change = "Removed adding status when unknown IE received along with NR IE"

    class Client:
        def post(self, *a, **kw):
            return {
                "crDetails": [
                    {
                        "changeRequestId": 3763068,
                        "problemDescription": original,
                        "problemScenario": original,
                        "changeDescription": change,
                    }
                ]
            }

    result = pkg(world, "skills.st_skills").get_cr_details([3763068], client=Client())
    assert result.ok
    assert result.message.count(original) == 2  # never substituted with 'same as above'
    assert change in result.message
    assert "Status:" not in result.message and "About status" not in result.message


# ---- ST records: get / list / create / update ----------------------------------------------


class StQsc(FakeQsc):
    def __init__(self) -> None:
        super().__init__()
        self.posts: list[tuple[str, dict, bool]] = []
        self.patches: list[tuple[str, dict, bool]] = []
        self.subject = "old"
        self.params: list[dict | None] = []

    def get(self, path, params=None):
        self.requests.append(("GET", path))
        self.params.append(params)
        if path == "/chipSoftware/serviceRequests":
            return {"total": 1, "data": [{"serviceRequestId": 7, "subject": "s"}]}
        if path.startswith("/chipSoftware/serviceRequests/"):
            return {"serviceRequestId": 7, "subject": self.subject, "softwareProduct": "SP"}
        return super().get(path, params)

    def post(self, path, body=None, params=None, *, retry=True):
        if path == "/chipSoftware/serviceRequests":
            self.posts.append((path, body, retry))
            return {"serviceRequestId": 9, **body}
        return super().post(path, body, params, retry=retry)

    def patch(self, path, body=None, *, retry=True):
        self.patches.append((path, body, retry))
        self.subject = body["subject"]
        return {"serviceRequestId": 7, **body}


@pytest.fixture
def stqsc(world, monkeypatch) -> StQsc:
    fake = StQsc()
    for mod in ("qsc_client", "skills.st_request_skills"):
        m = pkg(world, mod)
        if hasattr(m, "get_client"):
            monkeypatch.setattr(m, "get_client", lambda: fake)
    return fake


def test_get_and_list_st_are_read_only_and_filtered(world, stqsc) -> None:
    out = call(world, "qpm_query", intent="get_st", params={"st_id": 7})
    assert "ST **7**" in out and "old" in out
    out = call(world, "qpm_query", intent="list_sts", params={"sp": "SP", "subject": "Q"})
    assert "ST 7" in out
    assert stqsc.params[-1]["filter"] == "softwareProduct:SP,subject_cnt:Q"
    assert stqsc.posts == [] and stqsc.patches == []


@pytest.mark.parametrize("intent", ["prepare_create_st", "prepare_update_st", "create_st"])
def test_the_read_tool_cannot_reach_st_writes(world, intent) -> None:
    out = call(world, "qpm_query", intent=intent, params={"st_id": 7, "subject": "x"})
    assert out.startswith("ERROR") and "not available through this tool" in out


def test_chat_check_refuses_st_kinds_and_sends_nothing(world, stqsc) -> None:
    for kind in ("create_st", "update_st"):
        out = call(world, "qpm_check_write", kind=kind, st_id=7, subject="x", sp="SP")
        assert out.startswith("ERROR") and "qpm_draft_st" in out
    assert stqsc.posts == [] and stqsc.patches == []


def test_a_drafted_st_form_is_served_to_the_dialog_and_sends_nothing(world, stqsc) -> None:
    out = call(world, "qpm_draft_st", kind="create_st", sp="SP", base_build_tag="t", cr_ids=[1, 2])
    form_id = re.search(r"^form_id: (\S+)$", out, re.M).group(1)
    got = route(world, "GET", "forms/" + form_id)
    assert got["form"] == {"kind": "create_st", "sp": "SP", "base_build_tag": "t", "cr_ids": "1, 2"}
    assert stqsc.posts == [] and stqsc.patches == []
    again = call(world, "qpm_draft_st", form_id=form_id, kind="create_st", sp="SP2")
    assert f"form_id: {form_id}" in again


def test_an_unknown_form_id_is_refused(world, stqsc) -> None:
    with pytest.raises(ExtensionError):
        route(world, "GET", "forms/nope")


def test_the_dialog_confirms_create_st_exactly_once_without_retry(world, stqsc) -> None:
    body = {"kind": "create_st", "sp": "SP", "base_build_tag": "t", "cr_ids": "1 2"}
    out = route(world, "POST", "write/prepare", body)
    assert out["ready"] and stqsc.posts == []
    assert route(world, "POST", "write/confirm", {"token": out["token"]})["ok"]
    assert not route(world, "POST", "write/confirm", {"token": out["token"]})["ok"]
    assert stqsc.posts == [
        (
            "/chipSoftware/serviceRequests",
            {"softwareProduct": "SP", "baseBuildTag": "t", "changeRequests": [1, 2]},
            False,
        )
    ]


def test_the_dialog_rejects_an_insufficient_create_st(world, stqsc) -> None:
    out = route(world, "POST", "write/prepare", {"kind": "create_st", "sp": "SP"})
    assert not out["ready"] and stqsc.posts == []


def test_the_dialog_confirms_update_st_patching_only_the_subject(world, stqsc) -> None:
    out = route(world, "POST", "write/prepare", {"kind": "update_st", "st_id": "7", "subject": "new"})
    assert out["ready"] and stqsc.patches == []
    assert route(world, "POST", "write/confirm", {"token": out["token"]})["ok"]
    assert stqsc.patches == [("/chipSoftware/serviceRequests/7", {"subject": "new"}, False)]


def test_update_st_with_unchanged_subject_has_nothing_to_confirm(world, stqsc) -> None:
    out = route(world, "POST", "write/prepare", {"kind": "update_st", "st_id": "7", "subject": "old"})
    assert not out["ready"] and stqsc.patches == []