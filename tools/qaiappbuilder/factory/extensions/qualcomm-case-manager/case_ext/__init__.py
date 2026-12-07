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

import json
from pathlib import Path
from typing import Any

from qai.ext import ActionCall, ActionResult, ExtensionContext, RouteRequest, RouteResponse, ToolCall

from . import config, confirm_gate, drafts, file_dialog, log, messages, ops, payload
from .errors import CaseError

_SECRET_USER = "case_username"
_SECRET_PASS = "case_password"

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
    "Save a case draft on THIS computer (nothing is sent). The draft may be INCOMPLETE: save "
    "what is known and leave the rest out; the user fills in the remaining fields in the "
    "Review & submit form, which has dropdowns for project, category, priority and case type. "
    "Do NOT interview the user in the chat for those. mode='new': `fields` may hold subject, "
    "description, ContactEmail, AMSSDMSSBuildID, CustomerTrackingNumber and, only when the "
    "user clearly stated them, CustomerProjectId, ProblemArea1/2/3, priority, CaseType, "
    "FieldTest, TelAFReleaseID, TestCase; project_type ('wireless-device' or 'other') only if "
    "known. mode='existing': case_number, comment (with contact_email) and/or attachments. "
    "attachments = absolute paths of files the user chose, each optionally {path, purpose}. "
    "Never fill in an example, a default or a guess: an empty field is correct. The result "
    "lists `missing` fields. Tell the user the draft is saved and to open Review & submit to "
    "complete and confirm it; you cannot submit it. Pass draft_id to replace a draft."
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
        "draft_id": {"type": "string"},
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


def _register_routes(ctx: ExtensionContext) -> None:
    def status(_req: RouteRequest) -> dict[str, Any]:
        # whether credentials are saved, never the credentials themselves
        return {"credentials_set": config.credentials_ok(), "username": config.read_username()}

    def save_credentials(req: RouteRequest) -> Any:
        body = _body(req)
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        lang = _lang(req)
        if username and (":" in username or "\n" in username or "\r" in username):
            return _error("The user name cannot contain a colon or a line break.", lang)
        try:
            if username:
                ctx.secrets.set(_SECRET_USER, username)
            if password:
                ctx.secrets.set(_SECRET_PASS, password)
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

    ctx.register_route("GET", "status", status)
    ctx.register_route("POST", "credentials", save_credentials)
    ctx.register_route("GET", "drafts", list_drafts)
    ctx.register_route("GET", "options", form_options)
    ctx.register_route("GET", "attachments/limits", attachment_limits)
    ctx.register_route("POST", "attachments/pick", pick_files)
    ctx.register_route("POST", "drafts/save", save_draft)
    ctx.register_route("POST", "drafts/delete", delete_draft)
    ctx.register_route("GET", "drafts/{draft_id}", get_draft)
    ctx.register_route("POST", "write/prepare", write_prepare)
    ctx.register_route("POST", "write/confirm", write_confirm)
    ctx.register_route("POST", "write/cancel", write_cancel)


def ctx_safe(exc: CaseError) -> dict[str, Any]:
    """Extra fields of an error that are safe to show (details are already redacted)."""
    return {"uncertain": exc.uncertain, "details": exc.details}


def test_connection(call: ActionCall) -> ActionResult:
    """The Settings button "Test connection": list the projects with the SAVED account.

    The result is one line (``message``) in the UI language (``call.lang``); a failure is
    ``ok=False`` with the service's own words, never the credentials.
    """
    lang = messages.pick(call.lang)
    try:
        result = ops.test_connection()
    except CaseError as exc:
        return ActionResult(message=_text_error(exc, lang), ok=False)
    text = messages.t(lang, "Connected; {projects} project(s) visible.", projects=result["projects"])
    calls = result.get("remaining_api_calls")
    if calls is not None:
        text += " " + messages.t(lang, "Remaining calls: {calls}.", calls=calls)
    return ActionResult(message=text, ok=True)


def activate(ctx: ExtensionContext) -> None:
    log.use(ctx.logger)

    def _secret(name: str) -> str:
        try:
            return ctx.secrets.get(name) or ""
        except Exception:  # noqa: BLE001 - no secret store: "not configured"
            return ""

    config.configure(
        username=lambda: _secret(_SECRET_USER),
        password=lambda: _secret(_SECRET_PASS),
        timeout=lambda: int(ctx.settings.get("timeout") or config.DEFAULT_TIMEOUT),
        proxy_url=ctx.proxy_url,
        ssl_verify=lambda: ctx.ssl_verify,
        data_dir=lambda: ctx.data_dir,
    )
    ctx.on_unload(config.reset)

    def case_query(call: ToolCall) -> str:
        args = call.arguments
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        try:
            result = ops.query(str(args.get("intent") or ""), params)
        except CaseError as exc:
            return "ERROR: " + json.dumps(exc.result(), ensure_ascii=False)
        log.info("tool intent=%s ok", args.get("intent"))
        return json.dumps(result, ensure_ascii=False)

    def case_save_draft(call: ToolCall) -> str:
        args = dict(call.arguments)
        draft_id = str(args.pop("draft_id", "") or "")
        try:
            draft = drafts.save(args, draft_id)
        except CaseError as exc:
            return f"ERROR: {exc}"
        log.info("draft saved mode=%s missing=%d", draft["mode"], len(draft["missing"]))
        gaps = ", ".join(draft["missing"]) or "none"
        return (
            f"Draft saved (id {draft['id']}). Nothing has been sent. Still to fill in by the "
            f"user in the form: {gaps}. Tell the user to open Review & submit to complete the "
            "draft (dropdowns are provided) and confirm there; do not ask for those fields in "
            "the chat, and you cannot submit it."
        )

    ctx.register_tool(
        "case_query", case_query, description=_QUERY_DESCRIPTION, parameters=_QUERY_SCHEMA
    )
    ctx.register_tool(
        "case_save_draft", case_save_draft, description=_DRAFT_DESCRIPTION, parameters=_DRAFT_SCHEMA
    )
    _register_routes(ctx)
    ctx.register_action("test_connection", test_connection)
    log.info("activated version=%s", ctx.version)
