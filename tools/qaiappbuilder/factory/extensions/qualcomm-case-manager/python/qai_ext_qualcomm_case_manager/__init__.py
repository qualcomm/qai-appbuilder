# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: S105, PLR0915 - the names of secret-store keys, not secrets; one flat route table

"""Qualcomm Case Manager: prepare and file Qualcomm support cases from the chat.

Two tools, both for the assistant, neither of which writes to the Case system:

* ``case_query``       read-only lookups (projects, problem areas, contacts, cases);
* ``case_save_draft``  saves a draft on this computer only.

Creating a case, adding a comment and uploading attachments happen only in the
Review & submit dialog: the user opens a draft, the dialog asks the extension to check it
(``POST write/prepare``), shows the result, and only the user's click on Confirm
sends ``POST write/confirm``. The assistant cannot reach those routes.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from . import config, confirm_gate, drafts, file_dialog, log, messages, ops, payload, quota
from .errors import CaseError

_SECRET_USER = "case_username"
_SECRET_PASS = "case_password"

#: The newest draft the assistant saved that no dialog has opened yet. ModelBuilder cannot open
#: the window by itself, so the window asks for it when the user opens it.
_latest_draft = ""
#: Whether the app opens the window when a draft is saved (appbuilder only).
_opens_dialog = True

_DRAFT_OPENED = "The Review & submit window opens by itself on this draft"
_DRAFT_NOT_OPENED = (
    "Tell the user to click 'Review & submit' under the input box: it opens on this draft"
)


@dataclass
class RouteRequest:
    body: Any
    query: dict[str, str]
    params: dict[str, str]


@dataclass
class RouteResponse:
    body: Any
    status: int = 200


def _endpoint(handler: Any) -> Any:
    """A FastAPI endpoint around a handler. Plain ``def``: it blocks, so it runs in a thread."""

    def endpoint(request: Request, body: Any = Body(default=None)) -> Any:
        result = handler(RouteRequest(body, dict(request.query_params), dict(request.path_params)))
        if isinstance(result, RouteResponse):
            return JSONResponse(result.body, status_code=result.status)
        return result

    return endpoint

_QUERY_DESCRIPTION = (
    "Read-only lookups in the Qualcomm Case system. Pick an `intent` and pass `params`. "
    "Intents: projects() = customer projects the account may use; problem_areas() = valid "
    "ProblemArea1/2/3 combinations; contacts(emails) = check that contact e-mails are active; "
    "list_cases(start_date, end_date, tracking_number) = cases visible to the account "
    "(dates YYYY-MM-DD; filter by the customer's tracking number); get_case(case_number) = "
    "details, comments and attachments of one case (keep leading zeros); receipts() = local "
    "receipts of earlier writes, to reconcile an unknown outcome. Use only values the user "
    "gave you or the system returned. Report results faithfully; never invent a project id, "
    "problem area or case number. This tool cannot create or change anything."
)

_DRAFT_DESCRIPTION = (
    "Before saving, load the skill 'case-create' and follow it. "
    "Save a case draft on THIS computer (nothing is sent). The draft may be INCOMPLETE: save "
    "what is known and leave the rest out; the user completes it in the Review & submit form, "
    "which has dropdowns for project, category, priority and case type (the result of this "
    "tool says how the user gets there): do not ask the user for missing values first (no `question` "
    "popup), save at once. REQUIRED for a case: subject, "
    "description, CustomerProjectId, ProblemArea1/2/3, priority, CaseType, ContactEmail "
    "(a real address, never 'unknown'), AMSSDMSSBuildID and CustomerTrackingNumber (the "
    "extension sends None when it is empty: leave it out, never ask for it or invent it, pass it "
    "only when the user gave a real number); never "
    "suggest a required value may be left blank. Check a contact e-mail with "
    "case_query contacts before saving it. project_type is 'wireless-device' only for a "
    "Wireless Device project (Hawi/SM8975 device projects are); otherwise 'other'; ask if "
    "unsure, do not guess. mode='new': `fields` may hold subject, "
    "description, ContactEmail, AMSSDMSSBuildID and, only when the "
    "user clearly stated them, CustomerProjectId, ProblemArea1/2/3, priority, CaseType, "
    "FieldTest, TelAFReleaseID, TestCase; project_type ('wireless-device' or 'other') only if "
    "known. mode='existing': case_number, comment (with contact_email) and/or attachments (an "
    "existing-case draft opens the same window). "
    "attachments = absolute paths of files the user chose, each optionally {path, purpose}. "
    "Never fill in an example, a default or a guess: an empty field is correct. The result "
    "lists `missing` fields. Tell the user the draft is saved and how to reach the Review & submit "
    "window, as the result says; you cannot submit it. ALWAYS pass the draft_id returned by the "
    "previous save when you add to or change that draft (otherwise a second draft is created); "
    "set new_draft=true only when the user really wants another, separate draft. A project id "
    "or problem area that is not one of the account's real choices is rejected."
)

_QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "description": "Which lookup to run."},
        "params": {"type": "object", "description": "Arguments of that lookup."},
    },
    "required": ["intent"],
}

_DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": ["new", "existing"]},
        "project_type": {"type": "string", "enum": ["wireless-device", "other"]},
        "require_test_case": {"type": "boolean"},
        "fields": {"type": "object", "description": "Case fields (mode=new)."},
        "case_number": {"type": "string", "description": "Existing case, digits as a string."},
        "comment": {"type": "string", "description": "At most 4000 characters."},
        "contact_email": {"type": "string"},
        "attachments": {"type": "array", "items": {"type": ["string", "object"]}},
        "draft_id": {
            "type": "string",
            "description": "The id returned by the previous save. REQUIRED when updating a draft.",
        },
        "new_draft": {
            "type": "boolean",
            "description": "True only to force a separate new draft with the same subject.",
        },
    },
    "required": ["mode"],
}


def _body(req: RouteRequest) -> dict[str, Any]:
    return req.body if isinstance(req.body, dict) else {}


def _attachment_limits() -> dict[str, Any]:
    """What the dialog needs to know: how many files, and when to warn. No size limit."""
    return {
        "max_files": drafts.MAX_ATTACHMENTS,
        "big_mb": drafts.BIG_FILE_BYTES // (1024 * 1024),
    }


def _lang(req: RouteRequest) -> str:
    """The dialog's UI language: sent as ``lang`` in the body (POST) or query (GET)."""
    return messages.pick(_body(req).get("lang") or req.query.get("lang"))


def _error(message: str, lang: str, status: int = 400, code: str = "case.error") -> RouteResponse:
    return RouteResponse(
        body={
            "type": "ExtensionRouteError",
            "code": code,
            "message": messages.t(lang, message),
        },
        status=status,
    )


def _text_error(exc: CaseError, lang: str) -> str:
    """The error text for the dialogs: our sentence, translated, plus what the service said.

    The service's own words (``Internal Error``, a server message) are shown as received.
    """
    parts = [f"{key}: {value}" for key, value in exc.details.items() if key != "known_result"]
    return exc.render(lang) + (" [" + "; ".join(parts) + "]" if parts else "")


def _router_factory(secrets: Any) -> APIRouter:
    """The routes behind the dialogs (frontend/index.js)."""
    def status(_req: RouteRequest) -> dict[str, Any]:
        # whether credentials are saved, never the credentials themselves
        return {
            "credentials_set": config.credentials_ok(),
            "username": config.read_username(),
            "quota": quota.snapshot(),
        }

    def save_credentials(req: RouteRequest) -> Any:
        body = _body(req)
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        lang = _lang(req)
        if username and (":" in username or "\n" in username or "\r" in username):
            return _error("The user name cannot contain a colon or a line break.", lang)
        try:
            if body.get("clear"):
                for name in (_SECRET_USER, _SECRET_PASS):
                    if secrets.exists(name):
                        secrets.delete(name)
            if username:
                secrets.set(_SECRET_USER, username)
            if password:
                secrets.set(_SECRET_PASS, password)
        except Exception:  # noqa: BLE001 - e.g. no secret store; never echo the values
            log.warning("setup: the credentials could not be stored")
            return _error("The credentials could not be stored.", lang, 500)
        # Only the fact that the stored account changed is logged: never a value, and no
        # hint about which parts were given.
        log.info("setup: the stored account was updated")
        return {"credentials_set": config.credentials_ok(), "username": config.read_username()}

    def _number(req: RouteRequest, name: str, default: int) -> int:
        try:
            return int(req.query.get(name, default))
        except (TypeError, ValueError):
            return default

    def _with_status(draft: dict[str, Any]) -> dict[str, Any]:
        info = ops.draft_status(draft["id"])
        return {**draft, "status": info["status"], "submitted_case": info["case"]}

    def list_drafts(req: RouteRequest) -> dict[str, Any]:
        """A page of drafts: ``offset``/``limit``, ``status`` (all, unsubmitted, submitted)
        and ``q`` (a text in the name, subject or case number)."""
        return ops.list_drafts(
            offset=_number(req, "offset", 0),
            limit=_number(req, "limit", 10),
            status=str(req.query.get("status") or "all"),
            query=str(req.query.get("q") or ""),
        )

    def form_options(req: RouteRequest) -> Any:
        """Choices for the form's dropdowns. Fixed lists need no account; projects and
        categories come from the account (cached), and a failure leaves the fixed ones."""
        fixed = {
            "priorities": list(payload.PRIORITY_CHOICES),
            "case_types": list(payload.CASE_TYPE_CHOICES),
            "project_types": sorted(payload.PROJECT_TYPES),
        }
        try:
            live = ops.form_options(refresh=req.query.get("refresh") == "1")
        except CaseError as exc:
            return {
                **fixed,
                "projects": [],
                "problem_areas": {},
                "loaded": False,
                "message": _text_error(exc, _lang(req)),
            }
        return {**fixed, **live, "loaded": True, "message": ""}

    def pick_files(req: RouteRequest) -> Any:
        """Open the system file dialog and describe what the user picked.

        The files stay where they are: only their path and size come back. An empty file is
        returned with ``problem`` set, so the dialog can say why it was not added. There is no
        size limit; ``big`` only marks a file whose upload may take a while.
        """
        lang = _lang(req)
        limits = _attachment_limits()
        try:
            chosen = file_dialog.pick_files(
                title=messages.t(lang, "Choose the files to attach"),
                initial_dir=str(Path.home()),
            )
        except file_dialog.DialogBusyError:
            return {
                "ok": False,
                "available": True,
                "files": [],
                **limits,
                "message": messages.t(lang, "A file dialog is already open."),
            }
        except file_dialog.DialogUnavailableError as exc:
            log.warning("file dialog unavailable: %s", type(exc).__name__)
            return {
                "ok": False,
                "available": False,
                "files": [],
                **limits,
                "message": messages.t(
                    lang, "The file dialog could not be opened. Paste the file paths instead."
                ),
            }
        files = []
        for path in chosen:
            try:
                item = drafts.describe(path)
                drafts.check_sizes([item])
                files.append({**item, "problem": ""})
            except CaseError as exc:
                files.append(
                    {
                        "path": path,
                        "name": Path(path).name,
                        "size": 0,
                        "big": False,
                        "problem": exc.render(lang),
                    }
                )
        return {"ok": True, "available": True, "files": files, "message": "", **limits}

    def attachment_limits(_req: RouteRequest) -> dict[str, Any]:
        return {"available": file_dialog.available(), **_attachment_limits()}

    def save_draft(req: RouteRequest) -> Any:
        """Save the form as the user filled it in. Incomplete is fine; wrong values are not."""
        body = _body(req)
        try:
            draft = drafts.save(
                {k: v for k, v in body.items() if k not in ("id", "lang")},
                str(body.get("id") or ""),
            )
        except CaseError as exc:
            return {"ok": False, "message": _text_error(exc, _lang(req))}
        return {"ok": True, "message": "", "draft": _with_status(draft)}

    def delete_draft(req: RouteRequest) -> Any:
        try:
            drafts.delete(str(_body(req).get("id") or ""))
        except CaseError as exc:
            return {"ok": False, "message": _text_error(exc, _lang(req))}
        return {"ok": True, "message": ""}

    def get_draft(req: RouteRequest) -> Any:
        try:
            draft = drafts.load(req.params.get("draft_id", ""))
            return _with_status(drafts.with_missing(draft))
        except CaseError as exc:
            return RouteResponse(
                body={
                    "type": "ExtensionRouteError",
                    "code": "case.draft_not_found",
                    "message": _text_error(exc, _lang(req)),
                },
                status=404,
            )

    def write_prepare(req: RouteRequest) -> Any:
        lang = _lang(req)
        try:
            result = ops.prepare(str(_body(req).get("draft_id") or ""))
        except CaseError as exc:
            return {
                "ok": False,
                "ready": False,
                "message": _text_error(exc, lang),
                **ctx_safe(exc),
            }
        return {
            "ok": True,
            "ready": True,
            "message": "",
            **result,
            "operation": messages.text(result["operation"], lang),
            "summary": messages.text(result["summary"], lang),
        }

    def write_confirm(req: RouteRequest) -> Any:
        lang = _lang(req)
        token = str(_body(req).get("token") or "")
        if not token:
            return _error("Check the draft first.", lang)
        result = confirm_gate.execute(token)
        data = result.data if isinstance(result.data, dict) else {}
        return {
            "ok": result.ok,
            "message": messages.text(result.message, lang),
            "draft_deleted": bool(data.get("draft_deleted")),
            "case_number": str(data.get("case_number") or ""),
        }

    def write_cancel(req: RouteRequest) -> Any:
        token = str(_body(req).get("token") or "")
        if not token:
            return {"ok": True, "message": ""}
        result = confirm_gate.cancel(token)
        return {"ok": result.ok, "message": messages.text(result.message, _lang(req))}

    def latest_draft(_req: RouteRequest) -> dict[str, Any]:
        """The draft saved since the window last asked (ModelBuilder); handed out once."""
        global _latest_draft
        draft_id, _latest_draft = _latest_draft, ""
        return {"draft_id": draft_id}

    def test(req: RouteRequest) -> dict[str, Any]:
        ok, text = _test_saved_account(_lang(req))
        return {"ok": ok, "message": text}

    router = APIRouter()
    for method, path, handler in (
        ("GET", "status", status),
        ("POST", "credentials", save_credentials),
        ("POST", "test", test),
        ("GET", "drafts", list_drafts),
        ("GET", "drafts-latest", latest_draft),
        ("GET", "options", form_options),
        ("GET", "attachments/limits", attachment_limits),
        ("POST", "attachments/pick", pick_files),
        ("POST", "drafts/save", save_draft),
        ("POST", "drafts/delete", delete_draft),
        ("GET", "drafts/{draft_id}", get_draft),
        ("POST", "write/prepare", write_prepare),
        ("POST", "write/confirm", write_confirm),
        ("POST", "write/cancel", write_cancel),
    ):
        router.add_api_route("/" + path, _endpoint(handler), methods=[method])
    return router


def ctx_safe(exc: CaseError) -> dict[str, Any]:
    """Extra fields of an error that are safe to show (details are already redacted)."""
    return {"uncertain": exc.uncertain, "details": exc.details}


def test_connection(call: Any) -> Any:
    """appbuilder's Settings button "Test connection" (Settings > Extensions)."""
    from qai.ext import ActionResult  # noqa: PLC0415 - appbuilder only

    ok, text = _test_saved_account(messages.pick(call.lang))
    return ActionResult(message=text, ok=ok)


def _test_saved_account(lang: str) -> tuple[bool, str]:
    """List the projects with the SAVED account, as ``(ok, one line in the UI language)``.

    A failure carries the service's own words, never the credentials.
    """
    try:
        result = ops.test_connection()
    except CaseError as exc:
        return False, _text_error(exc, lang)
    text = messages.t(lang, "Connected; {projects} project(s) visible.", projects=result["projects"])
    calls = result.get("remaining_api_calls")
    if calls is not None:
        text += " " + messages.t(lang, "Remaining calls: {calls}.", calls=calls)
    return True, text


# /case [submit|guide|settings|help]: the panel each word opens (the ids registered in frontend/index.js)
_CASE_PANELS = {"": "submit", "submit": "submit", "guide": "guide", "settings": "settings"}
_CASE_USAGE = (
    "/case            Open Review & submit (your case drafts)\n"
    "/case guide      Open Get started\n"
    "/case settings   Open Settings (the Case API account)\n"
    "/case help       Show this text\n"
    "After the panel opens this tab is in Case Manager mode: just describe the problem and the "
    "assistant prepares a draft for you to check."
)


def open_case(call: Any) -> Any:
    """``/case [submit|guide|settings|help]``: select Case Manager and open one panel.

    Selecting it (done by the app for ``open_panel``) also adds this extension's prompt to the
    turns that follow. Nothing here touches the Case API; the argument is only compared.
    """
    from qai.ext import ActionResult  # noqa: PLC0415 - appbuilder only

    lang = messages.pick(call.lang)
    arg = call.arg.strip().lower()
    if arg in ("help", "?"):
        return ActionResult(message=messages.t(lang, _CASE_USAGE))
    panel = _CASE_PANELS.get(arg)
    if panel is None:
        # do not echo free text back at length; the usage list is the useful part
        shown = arg[:40]
        text = messages.t(lang, "Unknown option: {arg}", arg=shown)
        return ActionResult(message=f"{text}\n{messages.t(lang, _CASE_USAGE)}", ok=False)
    return ActionResult(open_panel=panel)


def _data_dir(ctx: Any) -> Path:
    """``<data>/ext_data/<name>``; what an older version kept elsewhere is copied over once."""
    new = ctx.data_root / "ext_data" / ctx.name
    old = ctx.data_root / "extensions-data" / ctx.name
    marker = new / ".copied-from-extensions-data"
    if old.is_dir() and not marker.exists():
        try:
            for source in old.rglob("*"):
                target = new / source.relative_to(old)
                if source.is_file() and not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
            marker.touch()
        except OSError:
            log.warning("the data of the previous version could not be copied")
    return new


def _settings(ctx: Any) -> dict[str, Any]:
    """The non-secret settings, read on every use so a change applies at once."""
    if getattr(ctx, "host_name", None) == "x_appbuilder":
        return ctx.host_settings()
    path = ctx.data_root / "config" / "extensions" / f"{ctx.name}.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    function = {"name": name, "description": description, "parameters": parameters}
    return {"type": "function", "function": function}


def _in_thread(run: Any) -> Any:
    async def handler(call: Any) -> str:
        return await asyncio.to_thread(run, call)

    return handler


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    global _opens_dialog
    log.use(ctx.logger)
    _opens_dialog = getattr(ctx, "host_name", None) == "x_appbuilder"
    secrets = ctx.secret_store()
    data_dir = _data_dir(ctx)

    def _secret(name: str) -> str:
        try:
            return secrets.get(name) or ""
        except Exception:  # noqa: BLE001 - not saved yet: "not configured"
            return ""

    config.configure(
        username=lambda: _secret(_SECRET_USER),
        password=lambda: _secret(_SECRET_PASS),
        timeout=lambda: int(_settings(ctx).get("timeout") or config.DEFAULT_TIMEOUT),
        proxy_url=ctx.proxy_url,
        ssl_verify=lambda: ctx.ssl_verify,
        data_dir=lambda: data_dir,
    )

    def case_query(call: Any) -> str:
        args = call.arguments
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        try:
            result = ops.query(str(args.get("intent") or ""), params)
        except CaseError as exc:
            return "ERROR: " + json.dumps(exc.result(), ensure_ascii=False)
        log.info("tool intent=%s ok", args.get("intent"))
        return json.dumps(result, ensure_ascii=False)

    def case_save_draft(call: Any) -> str:
        global _latest_draft
        args = dict(call.arguments)
        draft_id = str(args.pop("draft_id", "") or "")
        new_draft = bool(args.pop("new_draft", False))
        reused = False
        try:
            ops.check_choices(args.get("fields"))
            if not draft_id and not new_draft and args.get("mode") == "new":
                fields = args.get("fields")
                subject = fields.get("subject") or fields.get("Subject") if isinstance(fields, dict) else ""
                draft_id = ops.find_reusable(str(subject or ""))
                reused = bool(draft_id)
            draft = drafts.save(args, draft_id)
        except CaseError as exc:
            # a value that is wrong (not an e-mail address, a bad type ...) is refused, not stored:
            # the assistant must tell the user and ask again, never retry with a made-up value
            return (
                f"ERROR: {exc} The draft was NOT saved. Tell the user what is wrong and ask "
                "for a corrected value with the `question` tool; never make a value up."
            )
        _latest_draft = draft["id"]
        log.info("draft saved mode=%s missing=%d", draft["mode"], len(draft["missing"]))
        gaps = ", ".join(draft["missing"]) or "none"
        note = (
            "An earlier draft with the same subject was UPDATED, not duplicated. "
            if reused
            else ""
        )
        return (
            f"{note}Draft saved.\ndraft_id: {draft['id']}\n"
            "Pass this draft_id on EVERY later save of this draft; without it a new draft is created. "
            f"Nothing has been sent. Still missing: {gaps}. "
            f"{_DRAFT_OPENED if _opens_dialog else _DRAFT_NOT_OPENED}: do not ask the user for "
            "the missing values; tell them what is still empty and that they complete it there, "
            "then Check and Confirm. You cannot submit it."
        )

    ctx.register_chat_tool(
        "case_query", _in_thread(case_query),
        schema=_tool("case_query", _QUERY_DESCRIPTION, _QUERY_SCHEMA),
    )
    ctx.register_chat_tool(
        "case_save_draft", _in_thread(case_save_draft),
        schema=_tool("case_save_draft", _DRAFT_DESCRIPTION, _DRAFT_SCHEMA),
    )
    ctx.register_router(
        lambda _services, _ctx: _router_factory(secrets), prefix=f"/api/ext/{ctx.name}"
    )
    if _opens_dialog:  # appbuilder only: the Settings page button and the /case command
        ctx.register_action("test_connection", test_connection)
        ctx.register_action("open_case", open_case)
    return ("case_query", "case_save_draft")


def on_shutdown(ctx: Any) -> None:
    config.reset()
