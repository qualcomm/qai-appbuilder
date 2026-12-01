# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLC0415, PLR0911, RUF001 - local imports isolate the extension package from the app; the fake API has one exit per route; Chinese expectations use full-width punctuation

"""Built-in ``qualcomm-case-manager``, loaded through the real extension host.

Nothing talks to Qualcomm: the Case API is replaced by a fake that records what it was asked.
These tests prove the SAFETY properties of the extension, not the Case service:

* no tool can create or change a case: writes happen only through the dialog's routes
  (check, then confirm), once, before the check expires, and are never retried;
* credentials are read live from the secret store and never appear in output or logs.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import sys
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qai.ext import RouteRequest
from qai.platform.user_extensions import UserExtensionHost, call_handler, module_name_for

ROOT = Path(__file__).resolve().parents[3]
EXT = ROOT / "factory" / "extensions" / "qualcomm-case-manager"
NAME = "qualcomm-case-manager"
SERVICE = "ext.qualcomm-case-manager"
USER, PASSWORD = "svc-account", "pa55-SECRET-word"
PROJECT, EMAIL = "a0B000000000001", "engineer@example.com"
PROXY = "http://u:proxy-pass@proxy.example:8080"
S3 = "https://bucket.s3.us-east-1.amazonaws.com/k?X-Amz-Signature=abc"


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


class FakeApi:
    """Replaces ``net.open_url``: answers the Case API and S3, records every request."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail: dict[tuple[str, str], Any] = {}
        self.case_number = "00012345"
        self.read_back = True

    def respond(self, content: Any, ok: bool = True, **extra: Any) -> bytes:
        return json.dumps(
            {"IsSuccess": ok, "Content": content, "RemainingAPICalls": 450, **extra}
        ).encode()

    def __call__(self, request, timeout):
        parsed = urllib.parse.urlsplit(request.full_url)
        method, path = request.get_method(), parsed.path
        data = request.data
        body = None
        if hasattr(data, "read"):
            body = "<stream>"
        elif data:
            body = json.loads(data)
        headers = {k.lower(): v for k, v in request.header_items()}
        self.calls.append(
            {
                "method": method,
                "url": request.full_url,
                "path": path,
                "body": body,
                "headers": headers,
            }
        )
        key = (method, path.split("/api", 1)[-1] if "/api" in path else "S3")
        if key in self.fail:
            err = self.fail[key]
            if isinstance(err, int):
                raise urllib.error.HTTPError(
                    request.full_url, err, "x", {}, io.BytesIO(b'{"Message":"nope"}')
                )
            raise err
        return _Response(self._route(method, path, body))

    def _route(self, method: str, path: str, body: Any) -> bytes:
        if "amazonaws.com" in path or path == "/k":
            return b""
        tail = path.split("/api", 1)[-1]
        if tail == "/customerprojects":
            return self.respond([{"CustomerProjectId": PROJECT, "CustomerProjectName": "P"}])
        if tail == "/ValidProblemAreas":
            return self.respond(
                [{"ProblemArea1": "Audio", "ProblemArea2": "Driver", "ProblemArea3": "Crash"}]
            )
        if tail == "/contacts":
            return self.respond([{"Email": EMAIL}])
        if tail == "/cases" and method == "GET":
            return self.respond([])
        if tail == "/cases" and method == "POST":
            return self.respond(self.case_number)
        if tail.startswith("/cases/") and tail.endswith("/comments"):
            return self.respond("ok")
        if tail.endswith("/attachments") and method == "POST":
            return self.respond({"FileKey": "FK1", "PreSignedURL": S3})
        if tail.endswith("/attachments") and method == "PUT":
            number = tail.split("/")[2]
            return self.respond(
                {
                    "Status": "Completed",
                    "AttachmentId": "ATT1",
                    "RelatedCaseNumber": number,
                    "FileKey": "FK1",
                }
            )
        if tail.startswith("/cases/") and method == "GET":
            number = tail.split("/")[2]
            if not self.read_back:
                raise urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO(b"{}"))
            return self.respond({"CaseDetail": {"CaseNumber": number}})
        raise AssertionError(f"unexpected request {method} {path}")

    def writes(self) -> list[dict[str, Any]]:
        return [
            c
            for c in self.calls
            if c["method"] in ("POST", "PUT") and not c["path"].endswith("/contacts")
        ]


class _Response:
    status = 200

    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


import urllib.parse  # noqa: E402  (used by FakeApi above)


@pytest.fixture
def world(tmp_path: Path, monkeypatch):
    scan = tmp_path / "extensions"
    scan.mkdir()
    builtin = tmp_path / "builtin"
    shutil.copytree(EXT, builtin / NAME, ignore=shutil.ignore_patterns("__pycache__"))
    prefix = module_name_for(NAME)
    before = {k for k in sys.modules if k == prefix or k.startswith(prefix + ".")}
    sink, store = Sink(), SecretStore()
    env = SimpleNamespace(settings={}, proxy=None, verify=True)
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
    api = FakeApi()
    net = sys.modules[f"{prefix}.net"]
    monkeypatch.setattr(net, "open_url", api)
    attach = tmp_path / "logs.zip"
    attach.write_bytes(b"x" * 10)
    try:
        yield SimpleNamespace(
            host=host,
            sink=sink,
            store=store,
            env=env,
            api=api,
            tmp=tmp_path,
            attach=attach,
            prefix=prefix,
        )
    finally:
        host.unload_all()
        for key in list(sys.modules):
            if (key == prefix or key.startswith(prefix + ".")) and key not in before:
                sys.modules.pop(key, None)


def _creds(w) -> None:
    w.store.set(SERVICE, "case_username", USER)
    w.store.set(SERVICE, "case_password", PASSWORD)


def _route(w, method: str, path: str, body: Any = None, query: dict | None = None) -> Any:
    found = w.host.route_handler(NAME, method, path)
    assert found is not None, "route not registered: " + path
    handler, params, _decl = found
    req = RouteRequest(
        method=method, path=path, params=params, query=query or {}, body=body, headers={}
    )
    return asyncio.run(call_handler(handler, req))


def _action(w, action_id: str, lang: str = "") -> Any:
    """Run an action the way the host does: look up its declaration + handler, validate, call."""
    from qai.platform.user_extensions import run_action

    found = w.host.action_handler(NAME, action_id)
    assert found is not None, "action not registered: " + action_id
    decl, handler = found
    return asyncio.run(run_action(decl, handler, {}, lang=lang))


def _fields(**over: str) -> dict[str, str]:
    base = {
        "subject": "Reboot after resume",
        "description": "Device reboots after standby.",
        "CustomerProjectId": PROJECT,
        "priority": "3 - Medium",
        "ProblemArea1": "Audio",
        "ProblemArea2": "Driver",
        "ProblemArea3": "Crash",
        "CaseType": "Bug/Issue",
        "ContactEmail": EMAIL,
        "AMSSDMSSBuildID": "BUILD.1.0",
    }
    base.update(over)
    return base


def _save_new(w, **over) -> str:
    handler = w.sink.handler_for("case_save_draft")
    out = asyncio.run(
        handler(
            SimpleNamespace(
                arguments={
                    "mode": "new",
                    "project_type": "other",
                    "fields": _fields(**over),
                    "attachments": [str(w.attach)],
                },
                conversation_id="c",
                tab_id="t",
                tool_name="case_save_draft",
            )
        )
    )
    assert out.startswith("Draft saved"), out
    return out.split("id ")[1].split(")")[0]


def _call_tool(w, name: str, **args: Any) -> str:
    handler = w.sink.handler_for(name)
    return asyncio.run(
        handler(SimpleNamespace(arguments=args, conversation_id="c", tab_id="t", tool_name=name))
    )


# -- structure -------------------------------------------------------------------------------


def test_loads_and_exposes_only_two_non_writing_tools(world) -> None:
    assert world.sink.tool_names() == {"case_query", "case_save_draft"}
    status = world.host.status(NAME)
    assert status.state == "loaded", status.error


def test_manifest_groups_are_read_and_edit() -> None:
    manifest = json.loads((EXT / "extension.json").read_text(encoding="utf-8"))
    assert {t["name"]: t["group"] for t in manifest["tools"]} == {
        "case_query": "read",
        "case_save_draft": "edit",
    }
    assert manifest["name"] == NAME == EXT.name


# -- no tool can write -------------------------------------------------------------------------


def test_every_query_intent_is_read_only(world) -> None:
    _creds(world)
    for intent, params in [
        ("projects", {}),
        ("problem_areas", {}),
        ("contacts", {"emails": [EMAIL]}),
        ("list_cases", {"tracking_number": "T1"}),
        ("get_case", {"case_number": "00012345"}),
        ("receipts", {}),
    ]:
        _call_tool(world, "case_query", intent=intent, params=params)
    assert world.api.writes() == []
    assert all(c["method"] in ("GET", "POST") for c in world.api.calls)
    assert all(c["path"].endswith("/contacts") or c["method"] == "GET" for c in world.api.calls)


def test_unknown_intent_cannot_be_used_to_write(world) -> None:
    _creds(world)
    out = _call_tool(world, "case_query", intent="create", params={"subject": "x"})
    assert out.startswith("ERROR")
    assert world.api.calls == []


def test_saving_a_draft_sends_nothing(world) -> None:
    _creds(world)
    _save_new(world)
    assert world.api.calls == []


# -- drafts are validated locally ---------------------------------------------------------------


def test_saving_accepts_an_incomplete_draft_and_reports_what_is_missing(world) -> None:
    out = _call_tool(
        world, "case_save_draft", mode="new", fields={"subject": "x", "description": "d"}
    )
    assert out.startswith("Draft saved") and "CustomerProjectId" in out
    assert "project_type" in out and "do not ask for those fields in the chat" in out
    draft_id = out.split("id ")[1].split(")")[0]
    found = _route(world, "GET", f"drafts/{draft_id}")
    assert found["fields"] == {"subject": "x", "description": "d"}
    assert {"CustomerProjectId", "priority", "CaseType", "ContactEmail"} <= set(found["missing"])
    assert world.api.calls == []


def test_saving_still_rejects_wrong_values(world) -> None:
    h = lambda **a: _call_tool(world, "case_save_draft", **a)  # noqa: E731
    base = {"mode": "new", "project_type": "other"}
    assert "Unsupported case field" in h(**base, fields=_fields(Bogus="1"))
    assert "mode" in h(mode="x")
    assert "project_type" in h(mode="new", project_type="weird", fields=_fields())
    assert "ContactEmail must contain" in h(**base, fields={"ContactEmail": "nope"})
    assert "absolute" in h(**base, fields=_fields(), attachments=["relative.zip"])
    assert "not an existing file" in h(
        **base, fields=_fields(), attachments=[str(world.tmp / "no.zip")]
    )
    assert "4,000" in h(mode="existing", case_number="00012345", comment="x" * 4001)
    assert "digit" in h(mode="existing", case_number="12-3", comment="c")


def test_check_is_where_the_strict_validation_happens(world) -> None:
    _creds(world)
    h = lambda **a: _call_tool(world, "case_save_draft", **a)  # noqa: E731
    base = {"mode": "new", "project_type": "other"}
    for fields, expected in [
        ({"subject": "x"}, "Missing required fields"),
        (_fields(CaseType="Whatever"), "documented value"),
        (_fields(AMSSDMSSBuildID="b" * 76), "75"),
    ]:
        draft_id = h(**base, fields=fields).split("id ")[1].split(")")[0]
        out = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
        assert not out["ready"] and expected in out["message"]
    assert world.api.writes() == []


def test_conditional_fields_are_reported_for_wireless_device(world) -> None:
    out = _call_tool(
        world,
        "case_save_draft",
        mode="new",
        project_type="wireless-device",
        fields=_fields(ProblemArea1="Modem Software"),
    )
    assert "FieldTest" in out
    out = _call_tool(
        world,
        "case_save_draft",
        mode="new",
        project_type="other",
        fields=_fields(ProblemArea1="Modem Software"),
    )
    assert "FieldTest" not in out and "Still to fill in by the user in the form: none" in out


def test_existing_case_draft_reports_what_it_lacks(world) -> None:
    h = lambda **a: _call_tool(world, "case_save_draft", **a)  # noqa: E731
    out = h(mode="existing", case_number="00012345")
    assert out.startswith("Draft saved") and "comment_or_attachments" in out
    out = h(mode="existing", case_number="00012345", comment="c")
    assert "contact_email" in out
    out = h(mode="existing", case_number="00012345", comment="c", contact_email=EMAIL)
    assert "Still to fill in by the user in the form: none" in out


# -- the form's routes ----------------------------------------------------------------------------


def test_options_route_lists_fixed_choices_without_an_account(world) -> None:
    out = _route(world, "GET", "options")
    assert out["loaded"] is False and out["projects"] == []
    assert out["priorities"] == [
        "1 - Crititcal",
        "2 - High",
        "3 - Medium",
        "4 - Low",
        "Escalate To TAM",
    ], "exactly the five values the document defines, in its order"
    assert out["case_types"] == [
        "General Query",
        "Bug/Issue",
        "Tuning/Optimization",
        "Feature Availability/Request",
    ]
    assert out["project_types"] == ["other", "wireless-device"]
    assert "not configured" in out["message"], "says why the lists are empty"
    assert world.api.calls == []


def test_options_route_builds_the_category_tree_and_caches_it(world) -> None:
    _creds(world)
    first = _route(world, "GET", "options")
    assert first["loaded"] and first["cached"] is False
    assert first["projects"] == [{"id": PROJECT, "name": "P"}]
    assert first["problem_areas"] == {"Audio": {"Driver": ["Crash"]}}
    calls = len(world.api.calls)
    again = _route(world, "GET", "options")
    assert again["cached"] is True and len(world.api.calls) == calls, "no extra API calls"
    assert _route(world, "GET", "options")["problem_areas"] == first["problem_areas"]
    refreshed = world.host.route_handler(NAME, "GET", "options")[0]
    req = RouteRequest(
        method="GET", path="options", params={}, query={"refresh": "1"}, body=None, headers={}
    )
    assert asyncio.run(call_handler(refreshed, req))["cached"] is False
    assert len(world.api.calls) > calls


def test_options_failure_keeps_the_fixed_lists_and_shows_the_service_text(world) -> None:
    _creds(world)
    world.api.fail[("GET", "/customerprojects")] = 500
    out = _route(world, "GET", "options")
    assert out["loaded"] is False and out["priorities"] and "HTTP 500" in out["message"]


def test_the_form_saves_edits_to_an_existing_draft_and_can_delete_it(world) -> None:
    saved = _route(world, "POST", "drafts/save", {"mode": "new", "fields": {"subject": "first"}})
    assert saved["ok"] and saved["draft"]["id"] and "ContactEmail" in saved["draft"]["missing"]
    draft_id = saved["draft"]["id"]
    again = _route(
        world,
        "POST",
        "drafts/save",
        {
            "id": draft_id,
            "mode": "new",
            "project_type": "other",
            "fields": _fields(subject="second"),
            "lang": "zh-CN",
        },
    )
    assert again["ok"] and again["draft"]["id"] == draft_id
    assert again["draft"]["missing"] == []
    assert _route(world, "GET", f"drafts/{draft_id}")["fields"]["subject"] == "second"
    assert len(_route(world, "GET", "drafts")["drafts"]) == 1
    bad = _route(
        world, "POST", "drafts/save", {"mode": "new", "fields": {"Bogus": "1"}, "lang": "zh-CN"}
    )
    assert not bad["ok"] and "不支持的 case 字段" in bad["message"]
    assert _route(world, "POST", "drafts/delete", {"id": draft_id})["ok"]
    assert _route(world, "GET", "drafts")["drafts"] == []
    assert _route(world, "POST", "drafts/delete", {"id": draft_id})["ok"], "idempotent"
    assert not _route(world, "POST", "drafts/delete", {"id": "../x"})["ok"], "no path tricks"


# -- the draft list: pages, status, names, templates ---------------------------------------------


def _draft(world, subject: str, **extra) -> str:
    out = _route(
        world,
        "POST",
        "drafts/save",
        {"mode": "new", "project_type": "other", "fields": _fields(subject=subject), **extra},
    )
    assert out["ok"], out
    return out["draft"]["id"]


def test_the_list_pages_through_every_draft_newest_first(world) -> None:
    ids = []
    for i in range(25):
        ids.append(_draft(world, f"case {i:02d}"))
    drafts_dir = next(world.tmp.rglob("drafts"))  # fix the order explicitly, not by the clock
    for i, draft_id in enumerate(ids):
        os.utime(drafts_dir / f"{draft_id}.json", (1_000_000 + i, 1_000_000 + i))
    first = _route(world, "GET", "drafts", query={"offset": "0", "limit": "10"})
    assert first["total"] == 25 and first["has_more"] and len(first["drafts"]) == 10
    assert first["drafts"][0]["title"] == "case 24", "newest change first"
    assert first["counts"] == {"all": 25, "unsubmitted": 25, "submitted": 0}
    second = _route(world, "GET", "drafts", query={"offset": "10", "limit": "10"})
    last = _route(world, "GET", "drafts", query={"offset": "20", "limit": "10"})
    assert len(second["drafts"]) == 10 and len(last["drafts"]) == 5 and not last["has_more"]
    seen = [d["id"] for page in (first, second, last) for d in page["drafts"]]
    assert sorted(seen) == sorted(ids), "no draft is hidden or repeated"
    assert all(d["updated_at"] > 0 for d in first["drafts"])
    bad = _route(world, "GET", "drafts", query={"offset": "x", "limit": "-3"})
    assert len(bad["drafts"]) == 1, "bad numbers fall back; a page is never empty by accident"
    assert len(_route(world, "GET", "drafts", query={"limit": "999"})["drafts"]) == 25


def test_the_list_filters_by_status_and_by_text(world) -> None:
    _creds(world)
    a = _draft(world, "alpha crash", label="Modem template")
    _draft(world, "beta reboot")
    out = _route(world, "POST", "write/prepare", {"draft_id": a})
    assert _route(world, "POST", "write/confirm", {"token": out["token"]})["ok"]
    everything = _route(world, "GET", "drafts")
    status = {d["title"]: d["status"] for d in everything["drafts"]}
    assert status == {"alpha crash": "submitted", "beta reboot": "unsubmitted"}
    submitted = next(d for d in everything["drafts"] if d["id"] == a)
    assert submitted["case"], "the case number the receipt names"
    assert everything["counts"] == {"all": 2, "unsubmitted": 1, "submitted": 1}
    only = _route(world, "GET", "drafts", query={"status": "submitted"})
    assert [d["id"] for d in only["drafts"]] == [a] and only["total"] == 1
    assert only["counts"]["all"] == 2, "the tabs keep their numbers while filtered"
    assert _route(world, "GET", "drafts", query={"q": "MODEM"})["total"] == 1, "name, any case"
    assert _route(world, "GET", "drafts", query={"q": submitted["case"]})["total"] == 1
    assert _route(world, "GET", "drafts", query={"q": "nothing like it"})["drafts"] == []


def test_a_failed_submit_leaves_the_draft_unsubmitted_and_it_can_be_sent_again(world) -> None:
    """Submitted means one thing: a case number came back. Any failure keeps the draft."""
    _creds(world)
    draft_id = _draft(world, "will fail")
    for failure in (500, 400, TimeoutError("boom")):
        world.api.fail[("POST", "/cases")] = failure
        out = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
        assert out["ready"], "a failed attempt never blocks the next check"
        assert not _route(world, "POST", "write/confirm", {"token": out["token"]})["ok"]
        listed = _route(world, "GET", "drafts")
        assert listed["drafts"][0]["status"] == "unsubmitted" and listed["drafts"][0]["case"] == ""
        assert listed["counts"] == {"all": 1, "unsubmitted": 1, "submitted": 0}
        assert _route(world, "GET", f"drafts/{draft_id}")["status"] == "unsubmitted"
    receipts = list((world.tmp / "receipts").rglob("*-create-*.json")) or list(
        next(world.tmp.rglob("receipts")).glob("*-create-*.json")
    )
    assert len(receipts) == 3, "every attempt keeps its own receipt for the record"
    del world.api.fail[("POST", "/cases")]
    out = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    done = _route(world, "POST", "write/confirm", {"token": out["token"]})
    assert done["ok"] and done["case_number"] == "00012345" and not done["draft_deleted"]
    assert _route(world, "GET", f"drafts/{draft_id}")["status"] == "submitted"
    assert _route(world, "GET", "drafts")["drafts"][0]["case"] == "00012345"


def test_a_response_without_a_case_number_is_not_a_submit(world) -> None:
    _creds(world)
    draft_id = _draft(world, "no number")
    original = world.api._route

    def no_number(method, path, body):
        if method == "POST" and path.endswith("/cases"):
            return world.api.respond(None)
        return original(method, path, body)

    world.api._route = no_number
    out = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    done = _route(world, "POST", "write/confirm", {"token": out["token"]})
    assert not done["ok"] and done["case_number"] == ""
    assert _route(world, "GET", f"drafts/{draft_id}")["status"] == "unsubmitted"


def test_a_submitted_draft_is_refused_a_second_time_with_the_case_number(world) -> None:
    _creds(world)
    draft_id = _draft(world, "once")
    first = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    second = _route(world, "POST", "write/prepare", {"draft_id": draft_id})  # checked twice
    assert _route(world, "POST", "write/confirm", {"token": first["token"]})["ok"]
    cases = len([c for c in world.api.writes() if c["path"].endswith("/cases")])
    again = _route(world, "POST", "write/prepare", {"draft_id": draft_id, "lang": "zh-CN"})
    assert not again["ready"] and "00012345" in again["message"] and "已经提交" in again["message"]
    stale = _route(world, "POST", "write/confirm", {"token": second["token"]})
    assert not stale["ok"], "the other, earlier check cannot make a second case"
    assert len([c for c in world.api.writes() if c["path"].endswith("/cases")]) == cases


def test_an_update_to_an_existing_case_leaves_no_draft(world) -> None:
    _creds(world)
    out = _call_tool(
        world,
        "case_save_draft",
        mode="existing",
        case_number="00012345",
        comment="More logs.",
        contact_email=EMAIL,
        attachments=[str(world.attach)],
    )
    draft_id = out.split("id ")[1].split(")")[0]
    r = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    done = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert done["ok"] and done["draft_deleted"] is True and done["case_number"] == "00012345"
    assert _route(world, "GET", "drafts")["drafts"] == [], "nothing is kept"
    gone = world.host.route_handler(NAME, "GET", f"drafts/{draft_id}")
    handler, params, _decl = gone
    req = RouteRequest(method="GET", path="x", params=params, query={}, body=None, headers={})
    assert asyncio.run(call_handler(handler, req)).status == 404


def test_a_failed_update_keeps_the_draft_with_only_what_is_left_to_do(world) -> None:
    """The comment went through but the file did not: retrying must not post the comment twice."""
    _creds(world)
    world.api.fail[("PUT", "/cases/00012345/attachments")] = 500
    out = _call_tool(
        world,
        "case_save_draft",
        mode="existing",
        case_number="00012345",
        comment="Evidence below.",
        contact_email=EMAIL,
        attachments=[str(world.attach)],
    )
    draft_id = out.split("id ")[1].split(")")[0]
    r = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    done = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert not done["ok"] and not done["draft_deleted"] and "FAILED" in done["message"]
    kept = _route(world, "GET", f"drafts/{draft_id}")
    assert kept["comment"] == "", "the comment is already posted"
    assert [a["path"] for a in kept["attachments"]] == [str(world.attach)]
    del world.api.fail[("PUT", "/cases/00012345/attachments")]
    comments_before = len([c for c in world.api.writes() if c["path"].endswith("/comments")])
    r = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    assert r["ready"], r
    done = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert done["ok"] and done["draft_deleted"]
    comments_after = len([c for c in world.api.writes() if c["path"].endswith("/comments")])
    assert comments_after == comments_before == 1, "the comment was posted exactly once"


def test_the_list_tells_a_new_case_draft_from_a_leftover_update(world) -> None:
    _creds(world)
    new_id = _draft(world, "a new case")
    out = _call_tool(
        world,
        "case_save_draft",
        mode="existing",
        case_number="00012345",
        comment="Will not go.",
        contact_email=EMAIL,
    )
    update_id = out.split("id ")[1].split(")")[0]
    kinds = {d["id"]: d for d in _route(world, "GET", "drafts")["drafts"]}
    assert kinds[new_id]["mode"] == "new" and kinds[new_id]["target_case"] == ""
    assert kinds[update_id]["mode"] == "existing"
    assert kinds[update_id]["target_case"] == "00012345", "which case the update is for"
    found = _route(world, "GET", "drafts", query={"q": "00012345"})
    assert [d["id"] for d in found["drafts"]] == [update_id], "searchable by the target case"


def test_a_failed_comment_keeps_the_draft_untouched(world) -> None:
    _creds(world)
    world.api.fail[("POST", "/cases/00012345/comments")] = 500
    out = _call_tool(
        world,
        "case_save_draft",
        mode="existing",
        case_number="00012345",
        comment="Will not go.",
        contact_email=EMAIL,
    )
    draft_id = out.split("id ")[1].split(")")[0]
    r = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    done = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert not done["ok"] and not done["draft_deleted"]
    assert _route(world, "GET", f"drafts/{draft_id}")["comment"] == "Will not go."


def test_a_name_identifies_a_draft_and_survives_the_assistant_resaving_it(world) -> None:
    saved = _route(
        world, "POST", "drafts/save", {"mode": "new", "label": "  Modem   template ", "fields": {}}
    )
    draft_id = saved["draft"]["id"]
    assert saved["draft"]["label"] == "Modem template", "whitespace is tidied"
    handler = world.sink.handler_for("case_save_draft")
    args = {"mode": "new", "draft_id": draft_id, "fields": {"subject": "from the assistant"}}
    call = SimpleNamespace(arguments=args, conversation_id="c", tab_id="t")
    asyncio.run(handler(call))
    kept = _route(world, "GET", f"drafts/{draft_id}")
    assert kept["label"] == "Modem template" and kept["fields"]["subject"] == "from the assistant"
    too_long = _route(
        world, "POST", "drafts/save", {"mode": "new", "label": "x" * 61, "lang": "zh-CN"}
    )
    assert not too_long["ok"] and "最多 60 个字符" in too_long["message"]


def test_the_form_cannot_write_to_the_service(world) -> None:
    _creds(world)
    _route(
        world, "POST", "drafts/save", {"mode": "new", "fields": _fields(), "project_type": "other"}
    )
    _route(world, "GET", "options")
    assert world.api.writes() == []


# -- the write gate ------------------------------------------------------------------------------


def test_check_then_confirm_creates_case_and_uploads_once(world) -> None:
    _creds(world)
    draft_id = _save_new(world)
    r = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    assert r["ready"] and r["token"] and "Reboot after resume" in r["summary"]
    assert world.api.writes() == [], "Check must not write"
    done = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert done["ok"], done
    assert (
        "00012345" in done["message"]
        and "confirmed" in done["message"]
        and "attached" in done["message"]
    )
    created = [c for c in world.api.writes() if c["path"].endswith("/cases")]
    assert len(created) == 1 and created[0]["body"]["subject"] == "Reboot after resume"
    s3 = [c for c in world.api.calls if c["url"].startswith("https://bucket.s3")]
    assert len(s3) == 1 and "authorization" not in s3[0]["headers"]


def test_a_token_runs_once(world) -> None:
    _creds(world)
    r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world)})
    assert _route(world, "POST", "write/confirm", {"token": r["token"]})["ok"]
    n = len(world.api.writes())
    again = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert not again["ok"] and "already submitted" in again["message"]
    assert len(world.api.writes()) == n


def test_cancelled_and_unknown_tokens_do_not_run(world) -> None:
    _creds(world)
    r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world)})
    assert _route(world, "POST", "write/cancel", {"token": r["token"]})["ok"]
    assert not _route(world, "POST", "write/confirm", {"token": r["token"]})["ok"]
    assert not _route(world, "POST", "write/confirm", {"token": "f" * 32})["ok"]
    assert world.api.writes() == []


def test_an_expired_token_is_refused(world, monkeypatch) -> None:
    _creds(world)
    r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world)})
    gate = sys.modules[f"{world.prefix}.confirm_gate"]
    real = time.time
    monkeypatch.setattr(gate.time, "time", lambda: real() + gate.CONFIRM_TTL + 5)
    out = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert not out["ok"] and "expired" in out["message"]
    assert world.api.writes() == []


def test_a_failed_write_is_not_retried_and_reports_unknown(world) -> None:
    _creds(world)
    world.api.fail[("POST", "/cases")] = TimeoutError("boom https://x/?sig=1")
    draft_id = _save_new(world)
    r = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    out = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert not out["ok"] and "UNKNOWN" in out["message"] and "sig=1" not in out["message"]
    assert (
        len([c for c in world.api.calls if c["method"] == "POST" and c["path"].endswith("/cases")])
        == 1
    )
    # nothing was created, so the draft is still unsubmitted and may be checked again
    again = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    assert again["ready"]
    assert _route(world, "GET", f"drafts/{draft_id}")["status"] == "unsubmitted"


def test_rejected_write_says_nothing_was_created(world) -> None:
    _creds(world)
    world.api.fail[("POST", "/cases")] = 400
    r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world)})
    out = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert not out["ok"] and "Nothing was created" in out["message"]


def test_case_is_kept_when_read_back_or_attachment_fails(world) -> None:
    _creds(world)
    world.api.read_back = False
    world.api.fail[("PUT", "/cases/00012345/attachments")] = 500
    r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world)})
    out = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert "00012345" in out["message"] and "NOT verified" in out["message"]
    assert "FAILED" in out["message"] and not out["ok"]
    assert len([c for c in world.api.writes() if c["path"].endswith("/cases")]) == 1


def test_check_stops_on_invalid_routing_or_duplicate_tracking(world) -> None:
    _creds(world)
    bad = _save_new(world, CustomerProjectId="NOPE")
    out = _route(world, "POST", "write/prepare", {"draft_id": bad})
    assert not out["ready"] and "not an active project" in out["message"]
    world.api.respond_cases = None
    original = world.api._route

    def with_dup(method, path, body):
        if path.endswith("/cases") and method == "GET":
            return world.api.respond([{"CaseNumber": "00000009", "CustomerTrackingNumber": "T-1"}])
        return original(method, path, body)

    world.api._route = with_dup
    dup = _save_new(world, CustomerTrackingNumber="T-1")
    out = _route(world, "POST", "write/prepare", {"draft_id": dup})
    assert not out["ready"] and "00000009" in out["message"]


def test_comment_and_attachment_to_an_existing_case(world) -> None:
    _creds(world)
    out = _call_tool(
        world,
        "case_save_draft",
        mode="existing",
        case_number="00012345",
        comment="More logs attached.",
        contact_email=EMAIL,
        attachments=[str(world.attach)],
    )
    draft_id = out.split("id ")[1].split(")")[0]
    r = _route(world, "POST", "write/prepare", {"draft_id": draft_id})
    assert r["ready"] and "Update case 00012345" in r["operation"]
    done = _route(world, "POST", "write/confirm", {"token": r["token"]})
    assert done["ok"], done
    comments = [c for c in world.api.writes() if c["path"].endswith("/comments")]
    assert len(comments) == 1 and comments[0]["body"]["Comment"] == "More logs attached."
    assert not [c for c in world.api.writes() if c["path"].endswith("/cases")]


# -- messages are shown in the dialog's language ------------------------------------------------


def _internal_error_api(world, body: bytes = b'{"code": "01", "reason": "Internal Error"}'):
    def boom(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 500, "x", {}, io.BytesIO(body))

    sys.modules[f"{world.prefix}.net"].open_url = boom


def test_a_500_is_explained_in_the_ui_language_and_the_services_words_are_kept(world) -> None:
    _creds(world)
    _internal_error_api(world)
    zh = _action(world, "test_connection", "zh-CN").message
    assert "服务返回了内部错误" in zh and "QCCASE_API_USER" in zh
    assert "Internal Error" in zh, "what the service said is shown as received"
    assert "The service returned an internal error" not in zh
    tw = _action(world, "test_connection", "zh-TW").message
    assert "服務回傳了內部錯誤" in tw
    en = _action(world, "test_connection", "en").message
    assert "The service returned an internal error" in en
    # no language sent: English, never an error
    assert "internal error" in _action(world, "test_connection").message


def test_language_comes_from_the_query_on_get_routes(world) -> None:
    found = world.host.route_handler(NAME, "GET", "drafts/" + "0" * 32)
    handler, params, _decl = found
    req = RouteRequest(
        method="GET",
        path="drafts/" + "0" * 32,
        params=params,
        query={"lang": "zh-CN"},
        body=None,
        headers={},
    )
    out = asyncio.run(call_handler(handler, req))
    assert out.status == 404 and out.body["message"] == "找不到这份草稿。"


def test_check_and_confirm_messages_follow_the_language(world) -> None:
    _creds(world)
    r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world), "lang": "zh-CN"})
    assert r["operation"] == "创建 case" and "新建 case：Reboot after resume" in r["summary"]
    assert "已核对" in r["summary"] and "描述：" in r["summary"]
    assert "ProblemArea1: Audio" in r["summary"], "API field names stay as they are"
    done = _route(world, "POST", "write/confirm", {"token": r["token"], "lang": "zh-CN"})
    assert "已创建 case：00012345" in done["message"] and "已从服务端回读" in done["message"]
    assert "logs.zip：已上传并挂接" in done["message"]
    again = _route(world, "POST", "write/confirm", {"token": r["token"], "lang": "zh-CN"})
    assert again["message"] == "这个操作已经提交过，没有再次执行。"


def test_a_failed_write_is_explained_in_chinese_with_the_service_text(world) -> None:
    _creds(world)
    world.api.fail[("POST", "/cases")] = 400
    r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world), "lang": "zh-TW"})
    out = _route(world, "POST", "write/confirm", {"token": r["token"], "lang": "zh-TW"})
    assert "建立 case失敗" in out["message"] and "沒有建立或修改任何內容" in out["message"]
    assert "nope" in out["message"], "the service's own message is kept verbatim"


def test_validation_errors_are_translated_with_their_values(world) -> None:
    for payload, expected in [
        ({"mode": "x"}, "mode 必须是 'new' 或 'existing'。"),
    ]:
        err = None
        try:
            sys.modules[f"{world.prefix}.drafts"].normalize(payload)
        except sys.modules[f"{world.prefix}.errors"].CaseError as exc:
            err = exc
        assert err is not None and err.render("zh-CN") == expected
        assert str(err) == "mode must be 'new' or 'existing'.", "the model and logs get English"
    errors = sys.modules[f"{world.prefix}.errors"]
    err = errors.CaseError("Missing required fields: {fields}", fields="a, b")
    assert (
        err.render("zh-CN") == "缺少必填字段：a, b" and str(err) == "Missing required fields: a, b"
    )


def test_tools_keep_answering_the_model_in_english(world) -> None:
    out = _call_tool(world, "case_save_draft", mode="x")
    assert out == "ERROR: mode must be 'new' or 'existing'."
    out = _call_tool(world, "case_query", intent="projects")
    assert "not configured" in out and "未" not in out


def test_every_message_has_both_chinese_translations(world) -> None:
    """Each sentence the code can raise has a zh-CN and a zh-TW entry with the same placeholders."""
    import ast
    import re

    pkg = EXT / "case_ext"
    messages = sys.modules[f"{world.prefix}.messages"]
    catalog = sys.modules[f"{world.prefix}.catalog"].CATALOG

    def literal(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = literal(node.left), literal(node.right)
            return left + right if left is not None and right is not None else None
        return None

    used: set[str] = set()
    for path in pkg.glob("*.py"):
        if path.name in ("catalog.py", "messages.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                if name in ("CaseError", "Msg") and node.args and literal(node.args[0]):
                    used.add(literal(node.args[0]))
    # sentences passed through variables (Msg(guidance), Msg(what), Msg(tail), notes ...)
    client_mod = sys.modules[f"{world.prefix}.client"]
    used |= {
        client_mod.INTERNAL_ERROR_READ,
        "Creating the case",
        "Adding the comment",
        "Check the fields and conditional requirements.",
        "The service account credentials were rejected.",
        "The account lacks the API role or access to the project.",
        "Quota exceeded: stop and follow the server's recovery guidance.",
        "Check the server state before writing again.",
        "The outcome is UNKNOWN: check the case on the server before trying again.",
        "Nothing was created or changed.",
        "Checked: project, problem area combination, contact, tracking number.",
        "Checked: the case exists and the contact is active.",
    }
    gate = sys.modules[f"{world.prefix}.confirm_gate"]
    used |= set(gate._REFUSALS.values())
    missing = sorted(
        s for s in used if not all(catalog.get(s, {}).get(lang) for lang in ("zh-CN", "zh-TW"))
    )
    assert not missing, "untranslated: " + "; ".join(missing)
    holes = lambda s: sorted(re.findall(r"\{(\w+)\}", s))  # noqa: E731
    for source, entry in catalog.items():
        for lang in ("zh-CN", "zh-TW"):
            assert holes(entry[lang]) == holes(source), f"placeholders differ in {lang}: {source}"
    assert messages.pick("zh-HK") == "zh-TW" and messages.pick("zh_CN") == "zh-CN"
    assert messages.pick("en-US") == "en" and messages.pick(None) == "en"


# -- attachments: the system file dialog (no size limit, at most 10 files)


@pytest.fixture
def dialog(world, monkeypatch):
    """Replace the real (modal, blocking) file dialog with a scripted one."""
    fd = sys.modules[f"{world.prefix}.file_dialog"]
    state = SimpleNamespace(chosen=[], error=None, calls=0)

    def fake(title="", initial_dir=""):
        state.calls += 1
        if state.error:
            raise state.error
        return list(state.chosen)

    monkeypatch.setattr(fd, "pick_files", fake)
    return state


def _file(world, name: str, size: int):
    path = world.tmp / name
    with path.open("wb") as stream:
        stream.truncate(size)  # a sparse file: a "big" file without writing its bytes
    return str(path)


def test_the_dialog_returns_paths_and_sizes_and_copies_nothing(world, dialog) -> None:
    a, b = _file(world, "a.log", 1234), _file(world, "b.zip", 5 * 1024 * 1024)
    dialog.chosen = [a, b]
    out = _route(world, "POST", "attachments/pick", {"lang": "zh-CN"})
    assert out["ok"] and out["available"]
    assert [(f["name"], f["size"], f["problem"]) for f in out["files"]] == [
        ("a.log", 1234, ""),
        ("b.zip", 5 * 1024 * 1024, ""),
    ]
    assert out["files"][0]["path"] == a, "the original path, not a copy"
    assert out["max_files"] == 10 and out["big_mb"] == 100
    assert "max_file_mb" not in out and "max_total_mb" not in out, "no size limit is advertised"
    assert not list(world.tmp.rglob("*.copy")) and world.api.calls == []


def test_cancelling_the_dialog_adds_nothing(world, dialog) -> None:
    dialog.chosen = []
    out = _route(world, "POST", "attachments/pick", {})
    assert out["ok"] and out["files"] == []


def test_a_huge_file_is_accepted_and_only_an_empty_one_is_refused(world, dialog) -> None:
    huge = _file(world, "huge.bin", 5 * 1024 * 1024 * 1024)  # 5 GB (sparse)
    empty = _file(world, "empty.txt", 0)
    fine = _file(world, "ok.txt", 10)
    dialog.chosen = [huge, empty, fine]
    files = {
        f["name"]: f for f in _route(world, "POST", "attachments/pick", {"lang": "zh-CN"})["files"]
    }
    assert files["huge.bin"]["problem"] == "" and files["huge.bin"]["size"] == 5 * 1024**3
    assert files["huge.bin"]["big"] is True, "only warned about, never refused"
    assert "空文件" in files["empty.txt"]["problem"]
    assert files["ok.txt"]["problem"] == ""
    en = {f["name"]: f for f in _route(world, "POST", "attachments/pick", {"lang": "en"})["files"]}
    assert "is empty" in en["empty.txt"]["problem"]


def test_a_big_file_is_flagged_so_the_dialog_can_warn(world, dialog) -> None:
    dialog.chosen = [_file(world, "mid.bin", 150 * 1024 * 1024), _file(world, "small.bin", 1024)]
    files = {f["name"]: f for f in _route(world, "POST", "attachments/pick", {})["files"]}
    assert files["mid.bin"]["big"] is True and files["small.bin"]["big"] is False


def test_when_the_dialog_cannot_open_the_user_is_told_to_paste_paths(world, dialog) -> None:
    fd = sys.modules[f"{world.prefix}.file_dialog"]
    dialog.error = fd.DialogUnavailableError("no desktop")
    out = _route(world, "POST", "attachments/pick", {"lang": "zh-CN"})
    assert out["ok"] is False and out["available"] is False and out["files"] == []
    assert "粘贴文件的完整路径" in out["message"]
    dialog.error = fd.DialogBusyError("open")
    out = _route(world, "POST", "attachments/pick", {"lang": "zh-CN"})
    assert out["ok"] is False and out["available"] is True and "已经有一个" in out["message"]


def test_the_limits_route_and_the_dialog_availability(world) -> None:
    out = _route(world, "GET", "attachments/limits")
    assert out["max_files"] == 10 and out["big_mb"] == 100
    assert "max_file_mb" not in out and "max_total_mb" not in out
    assert out["available"] is (sys.platform == "win32")


def test_saving_has_no_size_limit_but_refuses_empty_files_too_many_files_and_duplicates(
    world,
) -> None:
    def save(paths):
        return _route(
            world,
            "POST",
            "drafts/save",
            {"mode": "new", "fields": {}, "attachments": paths, "lang": "zh-CN"},
        )

    # many large files: 3 x 2 GB = 6 GB, far past the old 500 MB / 1 GB limits
    big = [_file(world, f"p{i}.bin", 2 * 1024**3) for i in range(3)]
    out = save(big)
    assert out["ok"] and len(out["draft"]["attachments"]) == 3
    assert [a["size"] for a in out["draft"]["attachments"]] == [2 * 1024**3] * 3
    assert not save([_file(world, "z.bin", 0)])["ok"], "an empty file has nothing to send"
    same = _file(world, "dup.txt", 5)
    out = save([same, same.upper() if sys.platform == "win32" else same])
    assert out["ok"] and len(out["draft"]["attachments"]) == 1, "the same file is attached once"

    # the number of files stays capped at 10
    ten = [_file(world, f"n{i}.txt", 1) for i in range(10)]
    assert save(ten)["ok"]
    over = save([*ten, _file(world, "n10.txt", 1)])
    assert not over["ok"] and "最多 10 个路径" in over["message"]


def test_the_upload_is_not_blocked_by_size_either(world) -> None:
    """A big file reaches S3 through the same streaming path; its size is never compared."""
    _creds(world)
    path = world.tmp / "large.bin"
    with path.open("wb") as stream:
        stream.truncate(3 * 1024**3)  # 3 GB sparse
    draft = _route(
        world,
        "POST",
        "drafts/save",
        {"mode": "new", "project_type": "other", "fields": _fields(), "attachments": [str(path)]},
    )["draft"]
    prepared = _route(world, "POST", "write/prepare", {"draft_id": draft["id"]})
    assert prepared["ready"], prepared["message"]
    assert "3221225472 bytes" in prepared["summary"]
    # the real S3 PUT would stream 3 GB; replace only that transfer and look at what it was given
    client_mod = sys.modules[f"{world.prefix}.client"]
    seen = {}

    def fake_upload(self, url, file_path, content_type):
        seen["size"] = Path(file_path).stat().st_size

    client_mod.CaseClient.upload_bytes = fake_upload
    done = _route(world, "POST", "write/confirm", {"token": prepared["token"]})
    assert done["ok"], done["message"]
    assert seen["size"] == 3 * 1024**3 and "attached" in done["message"]


def test_a_file_that_grew_after_the_check_is_not_uploaded(world) -> None:
    _creds(world)
    path = world.tmp / "grow.log"
    path.write_bytes(b"x" * 10)
    draft = _route(
        world,
        "POST",
        "drafts/save",
        {"mode": "new", "project_type": "other", "fields": _fields(), "attachments": [str(path)]},
    )["draft"]
    prepared = _route(world, "POST", "write/prepare", {"draft_id": draft["id"], "lang": "zh-CN"})
    assert prepared["ready"]
    path.write_bytes(b"x" * 99)  # changed between Check and Confirm
    done = _route(world, "POST", "write/confirm", {"token": prepared["token"], "lang": "zh-CN"})
    assert "已创建 case" in done["message"], "the case itself is still created"
    assert "在检查之后发生了变化" in done["message"] and not done["ok"]
    assert not [c for c in world.api.calls if c["url"].startswith("https://bucket.s3")], (
        "nothing sent"
    )
    assert not [c for c in world.api.calls if c["path"].endswith("/attachments")]


def test_a_file_that_vanished_after_the_check_is_reported_not_crashed(world) -> None:
    _creds(world)
    path = world.tmp / "gone.log"
    path.write_bytes(b"x" * 10)
    draft = _route(
        world,
        "POST",
        "drafts/save",
        {"mode": "new", "project_type": "other", "fields": _fields(), "attachments": [str(path)]},
    )["draft"]
    prepared = _route(world, "POST", "write/prepare", {"draft_id": draft["id"]})
    path.unlink()
    done = _route(world, "POST", "write/confirm", {"token": prepared["token"]})
    assert "Case created" in done["message"] or "00012345" in done["message"]
    # reported against the file, the case is kept, and nothing was sent to S3 for it
    assert not done["ok"] and "gone.log" in done["message"]
    assert "skipped" in done["message"] and "not an existing file" in done["message"]
    assert not [c for c in world.api.calls if c["url"].startswith("https://bucket.s3")]


def test_a_big_upload_gets_a_longer_idle_timeout_than_ordinary_calls(world) -> None:
    _creds(world)
    seen: list[float] = []
    net = sys.modules[f"{world.prefix}.net"]
    original = net.open_url

    def spy(request, timeout):
        seen.append((request.full_url, timeout))
        return original(request, timeout)

    net.open_url = spy
    client = sys.modules[f"{world.prefix}.client"].CaseClient()
    client.upload_bytes(S3, world.attach, "application/octet-stream")
    client.api("GET", "/customerprojects")
    s3 = [t for u, t in seen if u.startswith("https://bucket.s3")]
    api = [t for u, t in seen if "/customerprojects" in u]
    assert s3 == [300] and api == [client.timeout], (
        "the S3 PUT waits longer; API calls keep the setting"
    )


def test_the_dialog_module_reads_the_explorer_selection_formats(world) -> None:
    fd = sys.modules[f"{world.prefix}.file_dialog"]
    assert fd.parse_selection("C:\\logs\\a.zip\0\0") == ["C:\\logs\\a.zip"]
    assert fd.parse_selection("C:\\logs\0a.zip\0b b.txt\0\0") == [
        str(Path("C:\\logs") / "a.zip"),
        str(Path("C:\\logs") / "b b.txt"),
    ]
    assert fd.parse_selection("\0\0") == [] and fd.parse_selection("") == []


# -- credentials and secrecy ----------------------------------------------------------------------


def test_unconfigured_account_gives_a_clear_error(world) -> None:
    out = _call_tool(world, "case_query", intent="projects")
    assert out.startswith("ERROR") and "Settings" in out
    assert world.api.calls == []


def test_credentials_route_is_write_only_and_applies_live(world) -> None:
    assert _route(world, "GET", "status") == {"credentials_set": False, "username": ""}
    r = _route(world, "POST", "credentials", {"username": USER, "password": PASSWORD})
    assert r == {"credentials_set": True, "username": USER}
    assert PASSWORD not in json.dumps(_route(world, "GET", "status"))
    _call_tool(world, "case_query", intent="projects")
    auth = world.api.calls[-1]["headers"]["authorization"]
    assert auth.startswith("Basic ")
    # a change in the store is used on the next call without a reload
    world.store.set(SERVICE, "case_username", "other")
    _call_tool(world, "case_query", intent="projects")
    assert world.api.calls[-1]["headers"]["authorization"] != auth


def test_username_with_colon_is_refused(world) -> None:
    out = _route(world, "POST", "credentials", {"username": "a:b", "password": "x"})
    assert getattr(out, "status", 200) == 400


def test_test_connection_shows_what_the_service_said_on_a_500(world) -> None:
    _creds(world)
    body = b'{"errorResponse":{"errorCode":500,"errorMessage":"Upstream down","traceId":"T-9"}}'

    def boom(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 500, "x", {}, io.BytesIO(body))

    sys.modules[f"{world.prefix}.net"].open_url = boom
    out = _action(world, "test_connection")
    assert out.ok is False
    assert "HTTP 500" in out.message and "Upstream down" in out.message
    assert "T-9" in out.message
    assert "before writing" not in out.message, "a read must not talk about writes"
    assert PASSWORD not in out.message


def test_non_json_error_body_is_shown_as_a_short_snippet(world) -> None:
    _creds(world)

    def boom(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 502, "x", {}, io.BytesIO(b"<html>Bad Gateway</html>")
        )

    sys.modules[f"{world.prefix}.net"].open_url = boom
    out = _action(world, "test_connection")
    assert "502" in out.message and "Bad Gateway" in out.message


def test_test_connection_is_a_settings_button_with_a_registered_handler(world) -> None:
    buttons = world.host.settings_actions(NAME)
    assert [(b["id"], b["requires_saved"]) for b in buttons] == [("test_connection", True)]
    assert buttons[0]["labels"]["zh-CN"] == "测试连接" and buttons[0]["labels"]["en"] == "Test connection"
    assert world.host.route_handler(NAME, "POST", "credentials/test") is None, "the old route is gone"
    # and it is only in the settings form, not in the chat box's action bar
    (entry,) = [e for e in world.host.ui_entries() if e["name"] == NAME]
    assert entry["actions"] == []


def test_test_connection_reports_one_line_in_each_language(world) -> None:
    _creds(world)
    en = _action(world, "test_connection", "en")
    assert en.ok is True and en.message.startswith("Connected; 1 project(s) visible.")
    assert _action(world, "test_connection", "zh-CN").message.startswith("连接正常，可见 1 个项目。")
    assert _action(world, "test_connection", "zh-TW").message.startswith("連線正常，可見 1 個專案。")
    assert "\n" not in en.message
    assert en.prompt == "", "a settings button has no conversation to send a prompt to"


def test_test_connection_without_an_account_is_a_clear_error(world) -> None:
    out = _action(world, "test_connection", "en")
    assert out.ok is False and "not configured" in out.message


def test_test_connection_uses_the_saved_timeout(world) -> None:
    _creds(world)
    seen: list[float] = []
    net = sys.modules[f"{world.prefix}.net"]
    original = net.open_url

    def spy(request, timeout):
        seen.append(timeout)
        return original(request, timeout)

    net.open_url = spy
    world.env.settings = {"timeout": 33}
    _action(world, "test_connection")
    assert seen == [33]


def test_secrets_never_reach_output_or_logs(world, caplog) -> None:
    _creds(world)
    world.env.proxy = PROXY
    world.api.fail[("GET", "/customerprojects")] = 401
    with caplog.at_level(logging.DEBUG):
        out = _call_tool(world, "case_query", intent="projects")
        r = _route(world, "POST", "write/prepare", {"draft_id": _save_new(world)})
        _route(world, "POST", "write/cancel", {"token": r.get("token", "")})
        _route(world, "POST", "credentials", {"username": USER, "password": PASSWORD})
    import base64

    token = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    blob = out + json.dumps(r) + caplog.text
    for secret in (PASSWORD, token, "proxy-pass", "X-Amz-Signature"):
        assert secret not in blob


def test_host_is_fixed_https_and_redirects_are_not_followed(world) -> None:
    _creds(world)
    _call_tool(world, "case_query", intent="projects")
    assert world.api.calls[0]["url"].startswith(
        "https://apigwx-op.qualcomm.com/dvc/v1/sf/caseapi/v1/api/"
    )
    net = sys.modules[f"{world.prefix}.net"]
    handler = [h for h in net.build_opener().handlers if type(h).__name__ == "_NoRedirect"]
    assert handler and handler[0].redirect_request(None, None, 302, "", {}, "https://evil/") is None


def test_real_open_url_refuses_non_https(world, monkeypatch) -> None:
    net = sys.modules[f"{world.prefix}.net"]
    monkeypatch.undo()  # the real function, not the fake

    # open_url() reads only ``request.full_url`` before it decides, so a plain object that carries
    # that attribute is enough. No urllib Request is built for a plain-HTTP address: it would be
    # an insecure-transport finding for Semgrep, and this repo's CI gate does not honour inline
    # ``nosemgrep`` comments (see .semgrepignore), and nothing here may touch the network.
    def asked_for(url: str) -> SimpleNamespace:
        return SimpleNamespace(full_url=url)

    for refused in ("http://example.com/", "HTTP://example.com/", "ftp://example.com/", "//x/", ""):
        with pytest.raises(ValueError, match="only https"):
            net.open_url(asked_for(refused), 5)

    # the control: an https address is not refused for its scheme. The connection is replaced by a
    # recorder, so the test still sends nothing.
    seen = []

    class FakeOpener:
        def open(self, request, timeout):
            seen.append((request.full_url, timeout))
            return "response"

    monkeypatch.setattr(net, "build_opener", FakeOpener)
    assert net.open_url(asked_for("https://example.com/"), 5) == "response"
    assert seen == [("https://example.com/", 5)]


def test_upload_url_must_be_a_signed_s3_url(world) -> None:
    _creds(world)
    client_mod = sys.modules[f"{world.prefix}.client"]
    c = client_mod.CaseClient()
    from_errors = sys.modules[f"{world.prefix}.errors"].CaseError
    for bad in (
        "http://bucket.s3.amazonaws.com/k?X-Amz-Signature=a",
        "https://evil.example.com/k?X-Amz-Signature=a",
        "https://bucket.s3.amazonaws.com/k",
        "https://bucket.s3.amazonaws.com:8443/k?X-Amz-Signature=a",
        "https://u:p@bucket.s3.amazonaws.com/k?X-Amz-Signature=a",
        None,
    ):
        with pytest.raises(from_errors):
            c.upload_bytes(bad, world.attach, "application/octet-stream")


def test_local_validation_helpers() -> None:
    mod_path = EXT / "case_ext"
    sys.path.insert(0, str(EXT))
    try:
        import importlib

        payload = importlib.import_module("case_ext.payload")
        errors = importlib.import_module("case_ext.errors")
    finally:
        sys.path.remove(str(EXT))
        for k in [k for k in sys.modules if k == "case_ext" or k.startswith("case_ext.")]:
            sys.modules.pop(k, None)
    assert payload.case_number("00012345") == "00012345"
    for bad in ("", "12a", 12345, None):
        with pytest.raises(errors.CaseError):
            payload.case_number(bad)
    with pytest.raises(errors.CaseError):
        payload.email_address("not-an-email")
    # a comment is counted in UTF-16 units: an emoji is two
    assert payload.check_comment("a" * 3998 + "ok")
    with pytest.raises(errors.CaseError):
        payload.check_comment("😀" * 2001)
    red = errors.redact(
        {"Authorization": "Basic abc", "m": "Basic QWxhZGRpbg== https://s3/x?Signature=1 pw"},
        ("pw",),
    )
    assert (
        "QWxhZGRpbg" not in json.dumps(red)
        and "Signature" not in json.dumps(red)
        and red["Authorization"] == "<redacted>"
    )
    assert mod_path.is_dir()


def test_priority_choices_are_the_documents_and_both_top_spellings_pass_the_check(world) -> None:
    payload = sys.modules[f"{world.prefix}.payload"]
    # every offered choice is accepted by the validator
    assert set(payload.PRIORITY_CHOICES) <= payload.PRIORITIES
    # the reference skill accepts both spellings of the top level; so does this one
    for top in ("1 - Crititcal", "1 - Critical"):
        assert payload.validate_payload(_fields(priority=top), "other")["priority"] == top
    # an en dash (the table's typography) or a made-up level is not a documented value
    for bad in ("1 \u2013 Crititcal", "5 - Lowest", "high"):
        with pytest.raises(sys.modules[f"{world.prefix}.errors"].CaseError):
            payload.validate_payload(_fields(priority=bad), "other")
