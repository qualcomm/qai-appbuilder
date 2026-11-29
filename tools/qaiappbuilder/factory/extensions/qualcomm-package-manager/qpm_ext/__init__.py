# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Qualcomm Package Manager: query Qualcomm Software Center (QSC) from the chat.

Three tools, split by what they may do:

* ``qpm_query``          read-only lookups (CRs, builds, releases, diffs, tools);
* ``qpm_download_diff``  also writes a package to a folder on this computer;
* ``qpm_prepare_write``  *prepares* adding CRs to a request or creating a Standard
  Request. It changes nothing in QSC.

Submitting a prepared write is deliberately **not** a tool. It is a button, so it
runs only when the user clicks it, in the conversation that prepared it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from qai.ext import ActionCall, ActionResult, ExtensionContext, ToolCall

from . import async_runner, config, confirm_gate, dispatcher, log

_READ = frozenset({"read"})
_DOWNLOAD = frozenset({"download"})
_PREPARE = frozenset({"prepare"})

_QUERY_DESCRIPTION = (
    "Read-only lookups in Qualcomm Software Center (QSC). Pick an `intent` and pass its "
    "`params`. Intents: list_st_crs(st_id); get_cr_detail(cr_ids); get_st_build(st_id); "
    "get_download_link(st_id, build_id); list_my_srs(status, sp); get_sr_crs(sr_id); "
    "find_tool(tool_name, platform, version); check_license(feature_id, tool_name); "
    "search_cr(cr_ids, build_id) = is each CR already fixed in this build; "
    "build_delta(old_build, new_build) = CRs between two builds; "
    "known_issues(st_id) or known_issues(sp_name, release_tag); "
    "check_released(st_id, cr_ids); diff_status(base_build, target_build); "
    "release_diff(st_id, base_build, cr_ids); ledger_summary(); ledger_query(cr_id, build_id). "
    "search_cr, build_delta and known_issues run in the background and return a job_id: call "
    "check_job(job_id) later instead of resubmitting. Use only IDs and build strings the user "
    "gave you or QSC returned. Returns text; report it faithfully and never guess a missing value."
)

_DOWNLOAD_DESCRIPTION = (
    "Download a Diff package between a baseline build and the build that contains the given "
    "CRs, into a folder on THIS computer. Use it only when the user asked for a local copy AND "
    "named the destination folder. Without `save_dir` it only lists the files and their sizes."
)

_PREPARE_DESCRIPTION = (
    "PREPARE a change to QSC; it does not submit anything. intent `prepare_add_cr` "
    "(sr_id, cr_ids, base_build) adds CRs to an existing request; intent `prepare_create_sr` "
    "(sp, cr_ids, base_build, comments) creates a Standard Request. A baseline `base_build` "
    "is required and every CR must be `Not Fixed` there. After it returns, show the user the "
    "COMPLETE summary and tell them to click the Confirm button; you cannot confirm for them."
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
_PREPARE_SCHEMA = {
    **_obj(
        intent={"type": "string", "enum": ["prepare_add_cr", "prepare_create_sr"]},
        params={"type": "object"},
    ),
    "required": ["intent", "params"],
}

_BLOCKING = ("wait",)  # would hold the chat for up to ten minutes


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _text(result: Any) -> str:
    """The tool result: the message, with failures marked so the model does not gloss over them."""
    message = str(getattr(result, "message", result) or "")
    return message if getattr(result, "ok", True) else f"ERROR: {message}"


def _run(intent: str, params: dict[str, Any], groups: frozenset[str], conversation_id: str) -> str:
    for key in _BLOCKING:
        params.pop(key, None)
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


_HELP_PROMPT = (
    "Explain, briefly and in the user's language, what the Qualcomm Package Manager extension "
    "can do, then offer to start. {state}\n\n"
    "Cover: (1) look up a CR and its status; (2) the CRs and the latest builds of an ST, with "
    "download links; (3) my Standard Requests and the per-CR delivery status of one; "
    "(4) find a CR in a build, compare two builds, known issues of a version (these run in the "
    "background); (5) check or download a Diff between two releases; (6) find a tool or check "
    "its license; (7) prepare adding CRs to a request or creating a Standard Request: nothing "
    "is written until the user clicks the Confirm QSC write button. Also say: it cannot create "
    "a CR or publish a release. Do not call any tool for this answer."
)

_GUIDE_PROMPT = (
    "Show the user this quick-start guide. Translate the text into the user's language but keep "
    "the steps, the menu names (Settings, API Keys, Generate) and the diagram's shape. "
    "Do not call any tool. {state}\n\n"
    "Quick start\n\n"
    "```\n"
    "[1 Get a key on the QSC site] -> [2 Save it here: Set up button] -> [3 Ask a question]\n"
    "                                                                          |\n"
    "                                    +-- read-only lookups: answered at once\n"
    "                                    +-- changes to QSC: I prepare, you click Confirm\n"
    "```\n\n"
    "Step 1. Get your QSC API key (once, about 2 minutes)\n"
    "  1. Log in to Qualcomm Software Center with your Qualcomm account.\n"
    "  2. Click your username in the top menu, choose Settings, open the API Keys tab.\n"
    "  3. Click Generate, then the copy icon next to the key.\n"
    "  Notes: a new key replaces the old one; a key expires after 6 months. Official steps: "
    "https://api-docs.qualcomm.com/qualcomm-software-center/getting-started\n\n"
    "Step 2. Save it here\n"
    "  Click the Set up button under the chat box and paste the key. It is stored encrypted and "
    "never shown again. Never paste the key into the chat. Optional: in this extension's card "
    "under Settings, enter your QSC user ID (only needed to list your own Standard Requests).\n\n"
    "Step 3. Ask, or click an example button\n"
    "  Examples: 'Show CR 12345', 'Latest builds of ST 67890', 'Is the Diff between two releases "
    "ready?'. The What can it do? button lists everything.\n\n"
    "Changing QSC (adding CRs to a request, creating a Standard Request): I only prepare it and "
    "show a summary. Nothing is sent until you click Confirm QSC write (valid for 5 minutes); "
    "Cancel QSC write drops it.\n\n"
    "If a request fails with 401 or 403: the key is wrong or expired, or the account has no QSC "
    "API access. Generate a new key and run Set up again."
)

_EXAMPLES: dict[str, str] = {
    "example_cr": (
        "I want to look up a change request (CR) in QSC. Ask me for the CR number, then show "
        "its details and status."
    ),
    "example_build": (
        "I want the latest builds of a service ticket (ST) with their download links. Ask me for "
        "the ST number, then look it up."
    ),
    "example_diff": (
        "I want the Diff between two releases. Ask me for the software product and the two "
        "release tags, check whether the Diff is ready, and only download it if I ask."
    ),
}


def _register_onboarding(ctx: ExtensionContext) -> None:
    """Buttons that get a new user going: guide, set up the key, help, examples."""
    # -- buttons: set up the key, explain, and start from an example ---------------

    def setup(call: ActionCall) -> ActionResult:
        key = str(call.values.get("api_key") or "").strip()
        if not key:
            return ActionResult(message="Enter the QSC API key.", ok=False)
        try:
            ctx.secrets.set("qsc_api_key", key)
        except Exception:  # noqa: BLE001 - e.g. no secret store; never echo the key
            log.warning("setup: the API key could not be stored")
            return ActionResult(message="The API key could not be stored.", ok=False)
        log.info("setup: the API key was saved")
        return ActionResult(message="The QSC API key is saved (stored encrypted).")

    def help_(_call: ActionCall) -> ActionResult:
        state = (
            "The QSC API key is set."
            if config.api_key_ok()
            else "The QSC API key is NOT set yet: tell the user to click the Set up button."
        )
        return ActionResult(prompt=_HELP_PROMPT.format(state=state))

    def example(prompt: str):
        def handler(_call: ActionCall) -> ActionResult:
            return ActionResult(prompt=prompt)

        return handler

    def guide(_call: ActionCall) -> ActionResult:
        state = (
            "Status: an API key is already saved, so the user can start at Step 3."
            if config.api_key_ok()
            else "Status: NO API key is saved yet, so the user must start at Step 1."
        )
        return ActionResult(prompt=_GUIDE_PROMPT.format(state=state))

    ctx.register_action("guide", guide)
    ctx.register_action("setup", setup)
    ctx.register_action("help", help_)
    for action_id, prompt in _EXAMPLES.items():
        ctx.register_action(action_id, example(prompt))


def activate(ctx: ExtensionContext) -> None:
    log.use(ctx.logger)

    def _secret(name: str) -> str:
        try:
            return ctx.secrets.get(name) or ""
        except Exception:  # noqa: BLE001 - no secret store: treated as "not configured"
            return ""

    config.configure(
        api_key=lambda: _secret("qsc_api_key"),
        user_id=lambda: str(ctx.settings.get("qsc_user_id") or ""),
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

    def qpm_prepare_write(call: ToolCall) -> str:
        args = call.arguments
        return _run(
            str(args.get("intent") or ""),
            _as_dict(args.get("params")),
            _PREPARE,
            call.conversation_id,
        )

    ctx.register_tool(
        "qpm_query", qpm_query, description=_QUERY_DESCRIPTION, parameters=_QUERY_SCHEMA
    )
    ctx.register_tool(
        "qpm_download_diff",
        qpm_download_diff,
        description=_DOWNLOAD_DESCRIPTION,
        parameters=_DOWNLOAD_SCHEMA,
    )
    ctx.register_tool(
        "qpm_prepare_write",
        qpm_prepare_write,
        description=_PREPARE_DESCRIPTION,
        parameters=_PREPARE_SCHEMA,
    )

    # -- buttons: the only way a prepared write is run or dropped ---------------

    def _pending(call: ActionCall) -> tuple[confirm_gate.ConfirmContext | None, str]:
        found = confirm_gate.pending_for(call.conversation_id)
        if not found:
            return None, (
                "Nothing is waiting for confirmation in this conversation (it may have "
                "expired after 5 minutes). Ask the assistant to prepare it again."
            )
        if len(found) > 1:
            # Never guess which one the user meant: an irreversible write.
            return None, (
                f"{len(found)} writes are waiting in this conversation. Cancel them and "
                "ask for exactly one, so there is no doubt which one runs."
            )
        return found[0], ""

    def confirm_write(call: ActionCall) -> ActionResult:
        pending, problem = _pending(call)
        if pending is None:
            return ActionResult(message=problem, ok=False)
        result = confirm_gate.execute(pending.token, conversation_id=call.conversation_id)
        # The outcome goes back to the assistant as the next message so it can report it
        # faithfully (submitted / visible in QSC / unverified) instead of the user guessing.
        return ActionResult(
            message=_text(result)[:300],
            ok=bool(result.ok),
            prompt=(
                "I confirmed the QSC write you prepared. Result from QSC:\n\n"
                f"{_text(result)}\n\nTell me plainly what happened: submitted, visible in "
                "QSC, or still unverified. Do not resubmit it."
            ),
        )

    def cancel_write(call: ActionCall) -> ActionResult:
        pending, problem = _pending(call)
        if pending is None:
            return ActionResult(message=problem, ok=False)
        result = confirm_gate.cancel(pending.token, conversation_id=call.conversation_id)
        return ActionResult(message=_text(result), ok=bool(result.ok))

    ctx.register_action("confirm_write", confirm_write)
    ctx.register_action("cancel_write", cancel_write)

    _register_onboarding(ctx)
    log.info("activated version=%s", ctx.version)


def _unload() -> None:
    async_runner.shutdown()
    config.reset()
