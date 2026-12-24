# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Qualcomm Package Manager: query Qualcomm Software Center (QSC) from the chat.

Tools for the assistant:

* ``qpm_query``          read-only lookups (CRs, builds, releases, diffs, tools);
* ``qpm_download_diff``  also writes a package to a folder on this computer;
* ``qpm_check_write``    checks a "add CRs to an ST" / "create a Standard Request" request
                         against QSC and the baseline build. Changes nothing in QSC;
* ``qpm_submit_write``   sends the request the last check of THIS conversation approved.

Changing QSC is a two-step path in both doors. In the chat: the assistant checks, shows the
user the summary, and calls ``qpm_submit_write`` only after the user has answered "yes" in a
later message. In the "Submit SR" dialog: the user fills in the form, the dialog asks the
extension to check it (``POST write/prepare``) and only the user's click on Confirm sends
``POST write/confirm``. Either way a write needs a passed check first, runs once, is never
retried, and is refused if the check is older than the confirm gate's time limit.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body

from . import async_runner, config, confirm_gate, dispatcher, log
from .qsc_client import QSCAuthError, QSCClient, QSCError
from .skills.st_skills import _handle_qsc_error

_READ = frozenset({"read"})
_DOWNLOAD = frozenset({"download"})
_PREPARE = frozenset({"prepare"})  # the check step of a write (dialog route and qpm_check_write)

_SKILL_HINT = (
    "Before changing QSC, load the skill 'qualcomm-package-manager' and follow its flow. "
)
_QUERY_DESCRIPTION = (
    "Read-only lookups in Qualcomm Software Center (QSC). Pick an `intent` and pass its "
    "`params`. Intents: list_st_crs(st_id); get_cr_detail(cr_ids) = CR descriptions and "
    "subsystem details, not a workflow status lookup; get_st_build(st_id); "
    "get_download_link(st_id, build_id); list_my_srs(status, sp); get_sr_crs(sr_id); "
    "get_st(st_id) = ST record (subject, builds, owners); list_sts(sp, subject, max_items, page, "
    "filters, contains) = list STs; "
    "find_tool(tool_name, platform, version); check_license(feature_id, tool_name); "
    "search_cr(cr_ids, build_id, item_type) = is each CR already fixed in this build; item_type is "
    "auto (default: product build first, image build if QSC answers 404), ProductBuild, or "
    "ImageBuild (name like MPSS.DE.9.0-02004.5-KAANAPALI_GEN_PACK-1, no ST suffix); "
    "build_delta(old_build, new_build) = CRs between two builds; "
    "known_issues(st_id) or known_issues(sp_name, release_tag); "
    "check_released(st_id, cr_ids); diff_status(base_build, target_build); "
    "release_diff(st_id, base_build, cr_ids); ledger_summary(); ledger_query(cr_id, build_id). "
    "search_cr waits within this single tool call, polling QSC internally at intervals of at "
    "least 30 seconds, and returns only the final result or a failure/stop error (a few "
    "minutes at most: a batch QSC leaves Pending is retried one CR at a time; a CR that still "
    "does not finish comes back as Stuck with its requestId and is neither Fixed nor Not "
    "Fixed). Never poll search_cr with check_job or resubmit it. "
    "build_delta and known_issues still return a background job_id: call check_job(job_id) "
    "later instead of resubmitting. Use only IDs and build strings the user "
    "gave you or QSC returned. Returns text; report it faithfully and never guess a missing value. "
    "Display CR field values verbatim in their original language: do not translate, summarize "
    "or replace repeated descriptions with 'same as above'. Do not append an unsolicited "
    "explanation about missing status after a successful CR-detail lookup."
)

_DOWNLOAD_DESCRIPTION = (
    "Download a Diff package between a baseline build and the build that contains the given "
    "CRs, into a folder on THIS computer. Use it only when the user asked for a local copy AND "
    "named the destination folder. Without `save_dir` it only lists the files and their sizes."
)


def _obj(**props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props}


_INTENT_PARAMS = {
    "intent": {"type": "string", "description": "Which operation to run."},
    "params": {
        "type": "object",
        "description": "Arguments of that operation, as described in the tool description.",
    },
}

_QUERY_SCHEMA = {**_obj(**_INTENT_PARAMS), "required": ["intent"]}
_DOWNLOAD_SCHEMA = _obj(
    st_id={"type": "integer", "description": "The ST (service request) id."},
    base_build={"type": "string", "description": "The user's current baseline product build."},
    cr_ids={"type": "array", "items": {"type": "integer"}, "description": "CRs to look for."},
    distro_names={"type": "array", "items": {"type": "string"}},
    save_dir={"type": "string", "description": "Folder the user named. Omit to only list files."},
)
_DOWNLOAD_SCHEMA["required"] = ["st_id", "base_build"]
_BLOCKING = ("wait",)  # model-controlled blocking is forbidden except for search_cr


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _text(result: Any) -> str:
    """The tool result: the message, with failures marked so the model does not gloss over them."""
    message = str(getattr(result, "message", result) or "")
    return message if getattr(result, "ok", True) else f"ERROR: {message}"


def _run(intent: str, params: dict[str, Any], groups: frozenset[str], conversation_id: str) -> str:
    for key in _BLOCKING:
        params.pop(key, None)
    if dispatcher.resolve_intent(intent) == "search_cr":
        # The tool owns polling, not the model; aliases and explicit false cannot bypass it.
        params["wait"] = True
    started = time.monotonic()
    result = dispatcher.dispatch(
        intent, allowed_groups=groups, conversation_id=conversation_id, **params
    )
    log.info(
        "tool intent=%s ok=%s duration_ms=%d",
        dispatcher.resolve_intent(intent),
        bool(result.ok),
        round((time.monotonic() - started) * 1000),
    )
    return _text(result)


def _download_dir(raw: Any) -> str | None:
    """Where a download may be written: an existing absolute folder, nothing else."""
    if not raw:
        return None
    path = Path(str(raw)).expanduser()
    if not path.is_absolute():
        raise ValueError("save_dir must be an absolute folder path")
    if path.exists() and not path.is_dir():
        raise ValueError("save_dir is not a folder")
    return str(path)


_ADD_CR_MAX = 30  # QSC limit per request when adding CRs
_CREATE_SR_MAX = 20  # QSC limit per Standard Request
_COMMENTS_MAX = 2000
_NUMBER_RE = re.compile(r"\d{1,12}")


class FormError(Exception):
    """A form value the user has to fix; the message is shown in the dialog."""


def _cr_numbers(raw: Any, limit: int) -> list[int]:
    """CR numbers typed by the user: a list, or text split on commas / spaces / lines."""
    items = re.split(r"[\s,;]+", raw) if isinstance(raw, str) else raw
    if not isinstance(items, list):
        raise FormError("Enter the CR numbers.")
    numbers: list[int] = []
    for item in items:
        word = str(item).strip()
        if not word:
            continue
        if not _NUMBER_RE.fullmatch(word):
            raise FormError(f"'{word[:20]}' is not a CR number.")
        if int(word) not in numbers:
            numbers.append(int(word))
    if not numbers:
        raise FormError("Enter at least one CR number.")
    if len(numbers) > limit:
        raise FormError(f"At most {limit} CRs at a time; {len(numbers)} were entered.")
    return numbers


def _line(body: dict[str, Any], key: str, label: str, limit: int = 200) -> str:
    value = str(body.get(key) or "").strip()
    if not value:
        raise FormError(f"Enter {label}.")
    if len(value) > limit or "\n" in value:
        raise FormError(f"{label[:1].upper()}{label[1:]} is not valid.")
    return value


_ST_SUBJECT_MAX = 500
_ST_OPTIONAL = (
    ("sp", "the software product"),
    ("base_build", "the base build"),
    ("base_build_tag", "the base build tag"),
    ("base_build_spf", "the base SPF"),
    ("base_build_spf_tag", "the base SPF tag"),
    ("subject", "the subject"),
    ("customer_case_id", "the customer case ID"),
)


def _create_st_params(body: dict[str, Any]) -> dict[str, Any]:
    """Validated parameters to create an ST (all optional; the skill checks the combination)."""
    params: dict[str, Any] = {}
    for key, label in _ST_OPTIONAL:
        if str(body.get(key) or "").strip():
            params[key] = _line(body, key, label, _ST_SUBJECT_MAX if key == "subject" else 200)
    if body.get("cr_ids") not in (None, "", []):
        params["cr_ids"] = _cr_numbers(body.get("cr_ids"), _ADD_CR_MAX)
    return params


def _write_params(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The intent and the validated parameters for a form the user submitted."""
    kind = str(body.get("kind") or "")
    if kind == "create_st":
        return "prepare_create_st", _create_st_params(body)
    if kind == "update_st":
        st_id = _line(body, "st_id", "the ST number", 12)
        if not _NUMBER_RE.fullmatch(st_id):
            raise FormError("The ST number must be digits only.")
        return "prepare_update_st", {
            "st_id": int(st_id),
            "subject": _line(body, "subject", "the new subject", _ST_SUBJECT_MAX),
        }
    base_build = _line(body, "base_build", "the baseline build")
    item_type = str(body.get("item_type") or "auto").strip()
    if item_type not in ("auto", "ProductBuild", "ImageBuild"):
        raise FormError("item_type must be auto, ProductBuild or ImageBuild.")
    if kind == "add_cr":
        if (
            "st_id" in body
            and "sr_id" in body
            and str(body["st_id"]).strip() != str(body["sr_id"]).strip()
        ):
            raise FormError("Conflicting st_id and legacy sr_id.")
        st_id = _line(body, "st_id" if "st_id" in body else "sr_id", "the ST number", 12)
        if not _NUMBER_RE.fullmatch(st_id):
            raise FormError("The ST number must be digits only (not a Standard Request ID).")
        return "prepare_add_cr", {
            "st_id": int(st_id),
            "cr_ids": _cr_numbers(body.get("cr_ids"), _ADD_CR_MAX),
            "base_build": base_build,
            "item_type": item_type,
        }
    if kind == "create_sr":
        params: dict[str, Any] = {
            "sp": _line(body, "sp", "the software product"),
            "cr_ids": _cr_numbers(body.get("cr_ids"), _CREATE_SR_MAX),
            "base_build": base_build,
            "item_type": item_type,
        }
        comments = str(body.get("comments") or "").strip()
        if len(comments) > _COMMENTS_MAX:
            raise FormError(f"The comments are too long ({_COMMENTS_MAX} characters at most).")
        if comments:
            params["comments"] = comments
        family = str(body.get("family") or "").strip()
        if family:
            params["family"] = _line(body, "family", "the product family")
        return "prepare_create_sr", params
    raise FormError("Choose what to submit: add CRs to an SR, or create an SR.")


_CHECK_DESCRIPTION = (
    _SKILL_HINT +
    "Check a request to change QSC BEFORE anything is sent. Changes nothing in QSC. "
    "kind=add_cr: add CRs to an existing ST (needs st_id, cr_ids, base_build). "
    "kind=create_sr: create a Standard Request (needs sp, cr_ids, base_build; optional "
    "comments, family). (ST create / update are NOT done here: use qpm_draft_st.) "
    "Use only values the user gave you; if one is missing, ask the user "
    "and do not call this tool. st_id is the ST number, never a Standard Request ID. "
    "Every CR must be Not Fixed or Upon Request in the baseline build. "
    "On success the result is a summary: "
    "show it to the user and ask them to answer yes to submit. On failure report the reasons "
    "word for word and ask what to change. Do not call qpm_submit_write in the same turn."
)

_SUBMIT_DESCRIPTION = (
    _SKILL_HINT +
    "Send to QSC the request that the LAST qpm_check_write of this conversation approved. "
    "Call it only after the user, in a message AFTER you showed them the check summary, "
    "clearly said to submit (e.g. yes / confirm). Never call it in the same turn as the "
    "check, never on your own initiative, and never because the user's first message asked "
    "for the change. It is sent once and never retried: on an unknown outcome tell the user to "
    "check QSC before trying again. Pass the user's confirming words in `user_reply`."
)

_CHECK_SCHEMA = _obj(
    kind={"type": "string", "enum": ["add_cr", "create_sr"]},
    st_id={"type": "integer", "description": "add_cr: the ST number (digits)."},
    sp={"type": "string", "description": "create_sr: the software product."},
    family={"type": "string", "description": "create_sr: optional product family."},
    cr_ids={"type": "array", "items": {"type": "integer"}, "description": "The CR numbers."},
    base_build={"type": "string", "description": "The baseline build the CRs are checked in."},
    comments={"type": "string", "description": "create_sr: optional comments."},
    item_type={
        "type": "string",
        "enum": ["auto", "ProductBuild", "ImageBuild"],
        "description": "Type of base_build. Default auto: ProductBuild, then ImageBuild on 404.",
    },
)
_CHECK_SCHEMA["required"] = ["kind", "cr_ids", "base_build"]
_SUBMIT_SCHEMA = _obj(
    user_reply={"type": "string", "description": "The user's own words that confirm submitting."}
)
_SUBMIT_SCHEMA["required"] = ["user_reply"]

#: conversation id -> the token of its last passed check. Only the newest check counts: a new
#: check cancels the earlier one, so "submit" can never run something the user did not see last.
_pending_by_conversation: dict[str, str] = {}
#: The newest form saved by ``qpm_draft_st`` that no dialog has loaded yet. ModelBuilder cannot
#: open the dialog by itself, so the dialog asks for it when the user opens it.
_latest_draft = ""
#: Whether the app opens the dialog when a form is saved (appbuilder only).
_opens_dialog = True


_DRAFT_KINDS = ("create_st", "update_st")
_DRAFT_MAX = 50  # drafts kept in memory; the oldest is dropped first
_drafts: dict[str, dict[str, Any]] = {}

_DRAFT_DESCRIPTION = (
    _SKILL_HINT +
    "Save a Service Task (ST) form for the user; it pre-fills the 'Request CR delivery' "
    "window. Nothing is sent to QSC: the user checks the values in the window and "
    "clicks Check, then Confirm there; you cannot submit it. kind=create_st: create an ST "
    "(fields: sp, base_build, base_build_tag, base_build_spf, base_build_spf_tag, subject, "
    "customer_case_id, cr_ids). kind=update_st: change the subject of an ST (st_id, subject). "
    "ST = Service Task = QSC Service Request; this is NOT a Standard Request (SR). Adding CRs to an "
    "EXISTING ST is NOT done here: use qpm_check_write kind=add_cr. Call this at once "
    "when the user wants to create a new ST or change an ST subject: do not ask for the fields first. The form may be "
    "INCOMPLETE: save what the user said and leave the rest out; never guess or "
    "invent a value. When you change a form you saved earlier, pass its form_id. Afterwards "
    "pass on what the result says about the window."
)
_DRAFT_SCHEMA = _obj(
    kind={"type": "string", "enum": list(_DRAFT_KINDS)},
    form_id={"type": "string", "description": "The id of the earlier save, when updating it."},
    st_id={"type": "integer", "description": "update_st: the ST number."},
    subject={"type": "string"},
    sp={"type": "string", "description": "create_st: the software product."},
    base_build={"type": "string"},
    base_build_tag={"type": "string"},
    base_build_spf={"type": "string"},
    base_build_spf_tag={"type": "string"},
    customer_case_id={"type": "string"},
    cr_ids={"type": "array", "items": {"type": "integer"}},
)
_DRAFT_SCHEMA["required"] = ["kind"]
_DRAFT_FIELDS = (
    "st_id",
    "subject",
    "sp",
    "base_build",
    "base_build_tag",
    "base_build_spf",
    "base_build_spf_tag",
    "customer_case_id",
)


_DRAFT_OPENED = (
    "The Request CR delivery window has opened with this form: tell the user to review it "
    "there, click Check and then Confirm."
)
_DRAFT_NOT_OPENED = (
    "Tell the user to click 'Request CR delivery' under the input box: it loads this form. "
    "There they review it, click Check and then Confirm."
)


def _conversation_id(call: Any) -> str:
    value = getattr(call, "conversation_id", "")
    return str(getattr(value, "value", value) or "")


def _draft_st(call: Any) -> str:
    """``qpm_draft_st``: keep an ST form in memory for the dialog."""
    global _latest_draft  # noqa: PLW0603
    args = dict(call.arguments)
    kind = str(args.get("kind") or "")
    if kind not in _DRAFT_KINDS:
        return "ERROR: kind must be create_st or update_st."
    form: dict[str, Any] = {"kind": kind}
    for key in _DRAFT_FIELDS:
        value = str(args.get(key) or "").strip()
        if value:
            form[key] = value[:_ST_SUBJECT_MAX]
    raw = args.get("cr_ids")
    if raw not in (None, "", []):
        try:
            form["cr_ids"] = ", ".join(str(n) for n in _cr_numbers(raw, _ADD_CR_MAX))
        except FormError as exc:
            return f"ERROR: {exc}"
    form_id = str(args.get("form_id") or "")
    if form_id not in _drafts:
        form_id = uuid.uuid4().hex[:16]
    _drafts[form_id] = form
    _latest_draft = form_id
    while len(_drafts) > _DRAFT_MAX:
        _drafts.pop(next(iter(_drafts)))
    log.info("st form saved kind=%s", kind)
    shown = ", ".join(f"{k}={v}" for k, v in form.items() if k != "kind") or "(empty)"
    return (
        f"Saved the {kind} form: {shown}\n"
        "Nothing has been sent to QSC. "
        + (_DRAFT_OPENED if _opens_dialog else _DRAFT_NOT_OPENED)
        + "\n"
        f"form_id: {form_id}"
    )


def _check_write(call: Any) -> str:
    """``qpm_check_write``: validate, check against QSC, register the write. Sends nothing."""
    conversation = _conversation_id(call)
    if str(call.arguments.get("kind") or "") in _DRAFT_KINDS:
        return (
            "ERROR: ST changes are confirmed by the user in the Request CR delivery window. "
            "Call qpm_draft_st instead."
        )
    try:
        intent, params = _write_params(dict(call.arguments))
    except FormError as exc:
        return f"ERROR: {exc}"
    previous = _pending_by_conversation.pop(conversation, "")
    if previous:
        confirm_gate.cancel(previous, conversation_id=conversation)
    result = dispatcher.dispatch(
        intent, allowed_groups=_PREPARE, conversation_id=conversation, **params
    )
    token = str((result.data or {}).get("confirm_token") or "") if result.ok else ""
    log.info("chat write check intent=%s ok=%s ready=%s", intent, bool(result.ok), bool(token))
    if not token:
        return _text(result)
    _pending_by_conversation[conversation] = token
    return (
        f"{_text(result)}\n\nCHECK PASSED. Nothing has been sent to QSC. Show the summary to "
        "the user and ask whether to submit. Call qpm_submit_write only after they answer yes."
    )


def _submit_write(call: Any) -> str:
    """``qpm_submit_write``: run the last passed check of this conversation, once."""
    conversation = _conversation_id(call)
    if not str(call.arguments.get("user_reply") or "").strip():
        return "ERROR: Ask the user to confirm first; pass their words in user_reply."
    token = _pending_by_conversation.pop(conversation, "")
    if not token:
        return "ERROR: There is no checked request to submit. Run qpm_check_write first."
    log.info("chat write submit")
    return _text(confirm_gate.execute(token, conversation_id=conversation))


_BODY = Body(default=None)


def _invalid(message: str) -> dict[str, Any]:
    return {"ok": False, "invalid": True, "message": message}


def _router_factory(_services: Any, _ctx: Any) -> APIRouter:
    """The routes behind the front-end dialogs (frontend/index.js).

    ``write/*`` is how QSC gets changed. Only the Request CR delivery dialog calls it, so a
    write always starts from the user's own click; no tool of the assistant leads here.
    Plain ``def`` handlers: they block, so FastAPI runs them in worker threads.
    """
    router = APIRouter()

    def status() -> dict[str, Any]:
        # Whether a key is saved, never the key itself. The user id is not a secret.
        return {"api_key_set": config.api_key_ok(), "user_id": config.read_user_id()}

    # The key, the user ID and the timeout are saved by the app's own config route
    # (``PUT /api/extensions/<name>/config``), not by a route of this extension.

    def write_prepare(body: dict[str, Any] | None = _BODY) -> dict[str, Any]:
        """Check the form against QSC and register the write. Changes nothing in QSC."""
        try:
            intent, params = _write_params(body or {})
        except FormError as exc:
            return {**_invalid(str(exc)), "ready": False}
        result = dispatcher.dispatch(intent, allowed_groups=_PREPARE, **params)
        token = str((result.data or {}).get("confirm_token") or "") if result.ok else ""
        log.info("write check intent=%s ok=%s ready=%s", intent, bool(result.ok), bool(token))
        pending = confirm_gate.get_context(token) if token else None
        return {
            "ok": bool(result.ok),
            "message": _text(result),
            # `ready` is true only when there is something to confirm
            "ready": pending is not None,
            "token": token,
            "operation": pending.operation if pending else "",
            "summary": pending.summary if pending else "",
            "expires_in": pending.remaining_seconds if pending else 0,
        }

    def write_confirm(body: dict[str, Any] | None = _BODY) -> dict[str, Any]:
        token = str((body or {}).get("token") or "")
        if not token:
            return _invalid("Check the request first.")
        result = confirm_gate.execute(token)
        return {"ok": bool(result.ok), "message": _text(result)}

    def write_cancel(body: dict[str, Any] | None = _BODY) -> dict[str, Any]:
        token = str((body or {}).get("token") or "")
        if not token:
            return {"ok": True, "message": ""}
        result = confirm_gate.cancel(token)
        return {"ok": bool(result.ok), "message": _text(result)}

    def get_form(form_id: str) -> dict[str, Any]:
        """The ST form the assistant saved, for the dialog to pre-fill."""
        form = _drafts.get(form_id)
        if form is None:
            return _invalid("This form no longer exists. Ask the assistant to save it again.")
        return {"form": dict(form)}

    def latest_form() -> dict[str, Any]:
        """The form saved since the dialog last asked (ModelBuilder); handed out once."""
        global _latest_draft
        form, _latest_draft = _drafts.get(_latest_draft), ""
        return {"form": dict(form) if form else None}

    def test(body: dict[str, Any] | None = _BODY) -> dict[str, Any]:
        ok, message = _test_saved_key(str((body or {}).get("lang") or ""))
        return {"ok": ok, "message": message}

    router.add_api_route("/status", status, methods=["GET"])
    router.add_api_route("/forms-latest", latest_form, methods=["GET"])
    router.add_api_route("/forms/{form_id}", get_form, methods=["GET"])
    router.add_api_route("/write/prepare", write_prepare, methods=["POST"])
    router.add_api_route("/write/confirm", write_confirm, methods=["POST"])
    router.add_api_route("/write/cancel", write_cancel, methods=["POST"])
    router.add_api_route("/test", test, methods=["POST"])
    return router


# What the Test connection button says itself, per UI language. What QSC says is shown as received.
_TEST_TEXT = {
    "ok": {
        "en": "Connected: the saved API key works.",
        "zh-CN": "连接正常：已保存的 API key 可用。",
        "zh-TW": "連線正常：已儲存的 API key 可用。",
    },
    "no_key": {
        "en": "No QSC API key is saved yet. Enter it above, save, then test again.",
        "zh-CN": "还没有保存 QSC API key。请先在上面填写并保存，再测试。",
        "zh-TW": "尚未儲存 QSC API key。請先在上方填寫並儲存，再測試。",
    },
    "auth": {
        "en": "The QSC API key is invalid or expired. Generate a new one in QSC and save it here.",
        "zh-CN": "QSC API key 无效或已过期。请在 QSC 重新生成并保存到这里。",
        "zh-TW": "QSC API key 無效或已到期。請在 QSC 重新產生並儲存到這裡。",
    },
    "failed": {
        "en": "The connection test failed.",
        "zh-CN": "连接测试失败。",
        "zh-TW": "連線測試失敗。",
    },
}


def _test_text(key: str, lang: str) -> str:
    texts = _TEST_TEXT[key]
    text = str(lang or "").strip().lower().replace("_", "-")
    if text.startswith(("zh-tw", "zh-hk", "zh-mo", "zh-hant")):
        return texts["zh-TW"]
    return texts["zh-CN"] if text.startswith("zh") else texts["en"]


def test_connection(call: Any) -> Any:
    """appbuilder's Settings button "Test connection" (Settings > Extensions)."""
    from qai.ext import ActionResult  # noqa: PLC0415 - appbuilder only

    ok, message = _test_saved_key(call.lang)
    return ActionResult(message=message, ok=ok)


def _test_saved_key(lang: str) -> tuple[bool, str]:
    """One light read of QSC with the SAVED key, as ``(ok, one line in the UI language)``.

    One attempt, no back-off (a test that waits through retries feels broken). A failure
    carries QSC's own words and traceId, never the key.
    """
    if not config.api_key_ok():
        return False, _test_text("no_key", lang)
    try:
        QSCClient(max_retries=0).get("/tools", {"pageSize": 1})
    except QSCAuthError as exc:
        log.info("setup: the connection test failed (%s)", type(exc).__name__)
        return False, _test_text("auth", lang)
    except QSCError as exc:
        log.info("setup: the connection test failed (%s)", type(exc).__name__)
        detail = _handle_qsc_error(exc).message
        return False, f"{_test_text('failed', lang)} {detail}"
    log.info("setup: the connection test passed")
    return True, _test_text("ok", lang)


# ---- the /qpm slash command ----------------------------------------------------------------

#: What follows ``/qpm`` -> the front-end panel it opens (``frontend/index.js``).
_QPM_PANELS = {
    "": "guide",
    "guide": "guide",
    "start": "guide",
    "settings": "settings",
    "submit": "submit",
}

_QPM_TEXT = {
    "usage": {
        "en": (
            "/qpm            open Get started\n"
            "/qpm settings   open Settings (API key, user ID)\n"
            "/qpm guide     open Get started (same as /qpm)\n"
            "/qpm submit     open Request CR delivery\n"
            "/qpm help       show this list\n"
            "Opening a panel turns Package Manager mode on for this tab; then just ask "
            "about CRs, builds and releases."
        ),
        "zh-CN": (
            "/qpm            打开“快速上手”\n"
            "/qpm settings   打开设置（API key、用户 ID）\n"
            "/qpm guide      打开“快速上手”（同 /qpm）\n"
            "/qpm submit     打开“Request CR delivery”\n"
            "/qpm help       显示这份说明\n"
            "打开面板后，这个标签页即进入 Package Manager 模式：直接问 CR、构建、发布即可。"
        ),
        "zh-TW": (
            "/qpm            開啟「快速上手」\n"
            "/qpm settings   開啟設定（API key、使用者 ID）\n"
            "/qpm guide      開啟「快速上手」（同 /qpm）\n"
            "/qpm submit     開啟「Request CR delivery」\n"
            "/qpm help       顯示這份說明\n"
            "開啟面板後，這個標籤頁即進入 Package Manager 模式：直接詢問 CR、建置、發佈即可。"
        ),
    },
    "unknown": {
        "en": "Unknown option: {arg}",
        "zh-CN": "不认识的参数：{arg}",
        "zh-TW": "不認識的參數：{arg}",
    },
}


def _qpm_text(key: str, lang: str) -> str:
    texts = _QPM_TEXT[key]
    text = str(lang or "").strip().lower().replace("_", "-")
    if text.startswith(("zh-tw", "zh-hk", "zh-mo", "zh-hant")):
        return texts["zh-TW"]
    return texts["zh-CN"] if text.startswith("zh") else texts["en"]


def open_qpm(call: Any) -> Any:
    """``/qpm [guide|settings|submit|help]``: select Package Manager and open one panel.

    Selecting it (done by the app for ``open_panel``) also adds this extension's prompt to the
    turns that follow. Nothing here touches QSC; the argument is only compared, never executed.
    """
    from qai.ext import ActionResult  # noqa: PLC0415 - appbuilder only

    arg = call.arg.strip().lower()
    if arg in ("help", "?"):
        return ActionResult(message=_qpm_text("usage", call.lang))
    panel = _QPM_PANELS.get(arg)
    if panel is None:
        # Do not echo free text back at length; the usage list is the useful part.
        shown = arg[:40]
        text = _qpm_text("unknown", call.lang).format(arg=shown)
        return ActionResult(message=f"{text}\n{_qpm_text('usage', call.lang)}", ok=False)
    return ActionResult(open_panel=panel)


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


def _tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    function = {"name": name, "description": description, "parameters": parameters}
    return {"type": "function", "function": function}


def _in_thread(run: Any) -> Any:
    """A tool handler: ``run`` blocks, so it gets a worker thread. Stop ends its waiting."""

    async def handler(call: Any) -> str:
        cancelled = threading.Event()
        async_runner.current_cancel.set(cancelled)  # to_thread copies the context
        try:
            return await asyncio.to_thread(run, call)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    return handler


def _query(call: Any) -> str:
    args = call.arguments
    intent = str(args.get("intent") or "")
    return _run(intent, _as_dict(args.get("params")), _READ, _conversation_id(call))


def _download(call: Any) -> str:
    args = dict(call.arguments)
    try:
        args["save_dir"] = _download_dir(args.get("save_dir"))
    except ValueError as exc:
        return f"ERROR: {exc}"
    return _run("release_diff_download", args, _DOWNLOAD, _conversation_id(call))


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    global _opens_dialog  # noqa: PLW0603
    log.use(ctx.logger)
    _opens_dialog = getattr(ctx, "host_name", None) == "x_appbuilder"
    secrets = ctx.secret_store()
    data_dir = _data_dir(ctx)

    def _api_key() -> str:
        try:
            return secrets.get("qsc_api_key") or ""
        except Exception:  # noqa: BLE001 - not saved yet: treated as "not configured"
            return ""

    config.configure(
        api_key=_api_key,
        user_id=lambda: str(_settings(ctx).get("qsc_user_id") or ""),
        timeout=lambda: int(_settings(ctx).get("timeout") or config.DEFAULT_TIMEOUT),
        proxy_url=ctx.proxy_url,
        ssl_verify=lambda: ctx.ssl_verify,
        data_dir=lambda: data_dir,
    )
    async_runner.restart()

    tools = (
        ("qpm_query", _query, _QUERY_DESCRIPTION, _QUERY_SCHEMA),
        ("qpm_download_diff", _download, _DOWNLOAD_DESCRIPTION, _DOWNLOAD_SCHEMA),
        ("qpm_check_write", _check_write, _CHECK_DESCRIPTION, _CHECK_SCHEMA),
        ("qpm_draft_st", _draft_st, _DRAFT_DESCRIPTION, _DRAFT_SCHEMA),
        ("qpm_submit_write", _submit_write, _SUBMIT_DESCRIPTION, _SUBMIT_SCHEMA),
    )
    for name, run, description, parameters in tools:
        ctx.register_chat_tool(name, _in_thread(run), schema=_tool(name, description, parameters))
    ctx.register_router(_router_factory, prefix=f"/api/ext/{ctx.name}")
    if _opens_dialog:  # appbuilder only: the Settings page button and the /qpm command
        ctx.register_action("test_connection", test_connection)
        ctx.register_action("open_qpm", open_qpm)
    return tuple(name for name, *_ in tools)


def on_shutdown(ctx: Any) -> None:
    async_runner.shutdown()
    config.reset()
