# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Qualcomm Package Manager: query Qualcomm Software Center (QSC) from the chat.

Two tools, both for the assistant:

* ``qpm_query``          read-only lookups (CRs, builds, releases, diffs, tools);
* ``qpm_download_diff``  also writes a package to a folder on this computer.

Changing QSC (adding CRs to a request, creating a Standard Request) is **not** a tool.
It lives in the "Submit SR" dialog: the user fills in the form, the dialog asks the
extension to check it (``POST write/prepare``), shows the result, and only the user's
click on Confirm sends ``POST write/confirm``. The assistant cannot reach those routes,
so it can neither submit nor confirm anything.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from qai.ext import (
    ExtensionContext,
    ExtensionError,
    RouteRequest,
    ToolCall,
)

from . import async_runner, config, confirm_gate, dispatcher, log

_READ = frozenset({"read"})
_DOWNLOAD = frozenset({"download"})
_PREPARE = frozenset({"prepare"})  # reachable only from the Submit SR dialog's route

_QUERY_DESCRIPTION = (
    "Read-only lookups in Qualcomm Software Center (QSC). Pick an `intent` and pass its "
    "`params`. Intents: list_st_crs(st_id); get_cr_detail(cr_ids) = CR descriptions and "
    "subsystem details, not a workflow status lookup; get_st_build(st_id); "
    "get_download_link(st_id, build_id); list_my_srs(status, sp); get_sr_crs(sr_id); "
    "find_tool(tool_name, platform, version); check_license(feature_id, tool_name); "
    "search_cr(cr_ids, build_id) = is each CR already fixed in this build; "
    "build_delta(old_build, new_build) = CRs between two builds; "
    "known_issues(st_id) or known_issues(sp_name, release_tag); "
    "check_released(st_id, cr_ids); diff_status(base_build, target_build); "
    "release_diff(st_id, base_build, cr_ids); ledger_summary(); ledger_query(cr_id, build_id). "
    "search_cr waits within this single tool call, polling QSC internally at intervals of at "
    "least 30 seconds, and returns only the final result or a failure/timeout/stop error "
    "(30-minute cooperative budget). Never poll search_cr with check_job or resubmit it. "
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
    result = dispatcher.dispatch(
        intent, allowed_groups=groups, conversation_id=conversation_id, **params
    )
    log.info("tool intent=%s ok=%s", dispatcher.resolve_intent(intent), bool(result.ok))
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
# A QSC user id ends up in a filter (`requester:<id>,status:...`), so it may not hold , : or spaces.
_USER_ID_RE = re.compile(r"[A-Za-z0-9_.@+-]{1,100}")


def _body(req: RouteRequest) -> dict[str, Any]:
    return req.body if isinstance(req.body, dict) else {}


def _cr_numbers(raw: Any, limit: int) -> list[int]:
    """CR numbers typed by the user: a list, or text split on commas / spaces / lines."""
    items = re.split(r"[\s,;]+", raw) if isinstance(raw, str) else raw
    if not isinstance(items, list):
        raise ExtensionError("Enter the CR numbers.")
    numbers: list[int] = []
    for item in items:
        word = str(item).strip()
        if not word:
            continue
        if not _NUMBER_RE.fullmatch(word):
            raise ExtensionError(f"'{word[:20]}' is not a CR number.")
        if int(word) not in numbers:
            numbers.append(int(word))
    if not numbers:
        raise ExtensionError("Enter at least one CR number.")
    if len(numbers) > limit:
        raise ExtensionError(f"At most {limit} CRs at a time; {len(numbers)} were entered.")
    return numbers


def _line(body: dict[str, Any], key: str, label: str, limit: int = 200) -> str:
    value = str(body.get(key) or "").strip()
    if not value:
        raise ExtensionError(f"Enter {label}.")
    if len(value) > limit or "\n" in value:
        raise ExtensionError(f"{label[:1].upper()}{label[1:]} is not valid.")
    return value


def _write_params(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The intent and the validated parameters for a form the user submitted."""
    kind = str(body.get("kind") or "")
    base_build = _line(body, "base_build", "the baseline build")
    if kind == "add_cr":
        if (
            "st_id" in body
            and "sr_id" in body
            and str(body["st_id"]).strip() != str(body["sr_id"]).strip()
        ):
            raise ExtensionError("Conflicting st_id and legacy sr_id.")
        st_id = _line(body, "st_id" if "st_id" in body else "sr_id", "the ST number", 12)
        if not _NUMBER_RE.fullmatch(st_id):
            raise ExtensionError("The ST number must be digits only (not a Standard Request ID).")
        return "prepare_add_cr", {
            "st_id": int(st_id),
            "cr_ids": _cr_numbers(body.get("cr_ids"), _ADD_CR_MAX),
            "base_build": base_build,
        }
    if kind == "create_sr":
        params: dict[str, Any] = {
            "sp": _line(body, "sp", "the software product"),
            "cr_ids": _cr_numbers(body.get("cr_ids"), _CREATE_SR_MAX),
            "base_build": base_build,
        }
        comments = str(body.get("comments") or "").strip()
        if len(comments) > _COMMENTS_MAX:
            raise ExtensionError(f"The comments are too long ({_COMMENTS_MAX} characters at most).")
        if comments:
            params["comments"] = comments
        family = str(body.get("family") or "").strip()
        if family:
            params["family"] = _line(body, "family", "the product family")
        return "prepare_create_sr", params
    raise ExtensionError("Choose what to submit: add CRs to an SR, or create an SR.")


def _register_routes(ctx: ExtensionContext) -> None:
    """The routes behind the front-end dialogs (web/index.js).

    ``write/*`` is how QSC gets changed. Only the Submit SR dialog calls it, so a write
    always starts from the user's own click; no tool of the assistant leads here.
    """

    def status(_req: RouteRequest) -> dict[str, Any]:
        # Whether a key is saved, never the key itself. The user id is not a secret.
        return {"api_key_set": config.api_key_ok(), "user_id": config.read_user_id()}

    def save_key(req: RouteRequest) -> dict[str, Any]:
        key = str(_body(req).get("api_key") or "").strip()
        if not key:
            raise ExtensionError("Enter the QSC API key.")
        try:
            ctx.secrets.set("qsc_api_key", key)
        except Exception:  # noqa: BLE001 - e.g. no secret store; never echo the key
            log.warning("setup: the API key could not be stored")
            raise ExtensionError("The API key could not be stored.") from None
        log.info("setup: the API key was saved")
        return {"api_key_set": True}

    def save_user(req: RouteRequest) -> dict[str, Any]:
        """Save (or, when empty, clear) the user id used to list the user's own requests."""
        value = str(_body(req).get("user_id") or "").strip()
        if value and not _USER_ID_RE.fullmatch(value):
            raise ExtensionError(
                "The user ID may only contain letters, digits and . _ @ + - (no spaces)."
            )
        try:
            if value:
                ctx.secrets.set("qsc_user_id", value)
            else:
                ctx.secrets.delete("qsc_user_id")
        except Exception:  # noqa: BLE001 - e.g. no secret store
            log.warning("setup: the user ID could not be stored")
            raise ExtensionError("The user ID could not be stored.") from None
        log.info("setup: the user ID was %s", "saved" if value else "cleared")
        return {"user_id": value}

    def write_prepare(req: RouteRequest) -> dict[str, Any]:
        """Check the form against QSC and register the write. Changes nothing in QSC."""
        intent, params = _write_params(_body(req))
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

    def write_confirm(req: RouteRequest) -> dict[str, Any]:
        token = str(_body(req).get("token") or "")
        if not token:
            raise ExtensionError("Check the request first.")
        result = confirm_gate.execute(token)
        return {"ok": bool(result.ok), "message": _text(result)}

    def write_cancel(req: RouteRequest) -> dict[str, Any]:
        token = str(_body(req).get("token") or "")
        if not token:
            return {"ok": True, "message": ""}
        result = confirm_gate.cancel(token)
        return {"ok": bool(result.ok), "message": _text(result)}

    ctx.register_route("GET", "status", status)
    ctx.register_route("POST", "key", save_key)
    ctx.register_route("POST", "user", save_user)
    ctx.register_route("POST", "write/prepare", write_prepare)
    ctx.register_route("POST", "write/confirm", write_confirm)
    ctx.register_route("POST", "write/cancel", write_cancel)


def activate(ctx: ExtensionContext) -> None:
    log.use(ctx.logger)

    def _secret(name: str) -> str:
        try:
            return ctx.secrets.get(name) or ""
        except Exception:  # noqa: BLE001 - no secret store: treated as "not configured"
            return ""

    config.configure(
        api_key=lambda: _secret("qsc_api_key"),
        user_id=lambda: _secret("qsc_user_id"),
        timeout=lambda: int(ctx.settings.get("timeout") or config.DEFAULT_TIMEOUT),
        proxy_url=ctx.proxy_url,
        ssl_verify=lambda: ctx.ssl_verify,
        data_dir=lambda: ctx.data_dir,
    )
    async_runner.restart()
    ctx.on_unload(_unload)

    # -- tools -----------------------------------------------------------------

    def qpm_query(call: ToolCall) -> str:
        args = call.arguments
        return _run(
            str(args.get("intent") or ""), _as_dict(args.get("params")), _READ, call.conversation_id
        )

    def qpm_download_diff(call: ToolCall) -> str:
        args = dict(call.arguments)
        try:
            args["save_dir"] = _download_dir(args.get("save_dir"))
        except ValueError as exc:
            return f"ERROR: {exc}"
        return _run("release_diff_download", args, _DOWNLOAD, call.conversation_id)

    ctx.register_tool(
        "qpm_query", qpm_query, description=_QUERY_DESCRIPTION, parameters=_QUERY_SCHEMA
    )
    ctx.register_tool(
        "qpm_download_diff",
        qpm_download_diff,
        description=_DOWNLOAD_DESCRIPTION,
        parameters=_DOWNLOAD_SCHEMA,
    )
    _register_routes(ctx)
    log.info("activated version=%s", ctx.version)


def _unload() -> None:
    async_runner.shutdown()
    config.reset()
