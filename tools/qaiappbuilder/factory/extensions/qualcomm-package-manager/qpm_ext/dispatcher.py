# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: BLE001, PLR2004 - ported runtime: HTTP status codes and small limits read better inline; a skill turns any failure into an ok=False result

"""
dispatcher.py - intent -> skill routing
=======================================

The single entry point of the QPM runtime. The extension's tools pass an intent and its
parameters in; the dispatcher routes them to the matching skill function.

Design
------
- one handler function per intent
- a handler extracts the arguments, calls the skill and formats the return value
- every return value is a SkillResult; the caller shows ``.message``
- natural language is never parsed here: the model picks the intent

Intents
-------
  ST / build lookups (read-only, synchronous):
    list_st_crs        - S01 the CR list of an ST
    get_cr_detail      - S02 CR details
    get_st_build       - S03 the latest builds of an ST
    get_download_link  - S04 download links of a build

  SR lookups (read-only, synchronous):
    list_my_srs        - S05 my SRs
    get_sr_crs         - S06 per-CR delivery status of an SR

  Tools (read-only, synchronous):
    find_tool          - S07 tool download
    check_license      - S17 tool feature license

  CR analysis (read-only, asynchronous):
    search_cr          - S08 is a CR already in a build
    build_delta        - S09 CR differences between two builds
    known_issues       - S10 known issues of a version
    check_job          - the state / result of an async job

  Release and Diff (read-only):
    check_released, release_diff, diff_status, release_diff_download (writes files)

  Writes (two stages, confirmed by the user in the Submit SR dialog):
    prepare_add_cr     - S11 prepare adding CRs to an SR
    confirm_add_cr     - S11 run it
    prepare_create_sr  - S12 prepare creating a Standard Request
    confirm_create_sr  - S12 run it
    cancel_op          - drop a pending write

Which door an intent may use (read / download / prepare / confirm) is decided by the
groups defined below; ``dispatch`` enforces it when ``allowed_groups`` is given.
"""

from __future__ import annotations

from . import confirm_gate as cg, ledger as _ledger, log
from .config import read_user_id
from .skills.cr_skills import (
    check_async_job,
    check_released,
    get_build_delta,
    get_diff_status,
    get_known_issues,
    release_diff,
    resolve_known_issues_params,
    search_cr_in_build,
)
from .skills.diff_download import release_diff_download
from .skills.sr_skills import get_my_srs, get_sr_cr_status
from .skills.st_request_skills import get_st, list_sts, prepare_create_st, prepare_update_st
from .skills.st_skills import (
    SkillResult,
    get_cr_details,
    get_download_links,
    get_st_crs,
    get_st_latest_build,
)
from .skills.tool_skills import check_tool_license, find_and_download_tool
from .skills.write_skills import (
    confirm_add_cr_to_sr,
    confirm_create_sr,
    prepare_add_cr_to_sr,
    prepare_create_sr,
)


# ------------------------------------------------------------------------------
# Error helpers
# ------------------------------------------------------------------------------
def _err(msg: str) -> SkillResult:
    return SkillResult(ok=False, message=msg)


def _missing(param: str, intent: str) -> SkillResult:
    return _err(
        f"`{intent}` is missing the required parameter `{param}`. Provide it and try again."
    )


def _cr_id_list(raw) -> list[int]:
    """CR ids from one integer / string or from a list of them."""
    if isinstance(raw, (int, str)):
        return [int(raw)]
    return [int(x) for x in raw]


def _dry_run_result(intent: str, description: str) -> SkillResult:
    """The common return value of a write intent in dry-run mode."""
    return SkillResult(
        ok=True,
        data={"dry_run": True, "intent": intent},
        message=f"[DRY-RUN] `{intent}`\n\n{description}",
    )


# ------------------------------------------------------------------------------
# Intent handlers
# ------------------------------------------------------------------------------
def _handle_list_st_crs(kwargs: dict) -> SkillResult:
    """S01: list the CRs of an ST. Required: st_id."""
    st_id = kwargs.get("st_id")
    if not st_id:
        return _missing("st_id", "list_st_crs")
    return get_st_crs(
        st_id=int(st_id),
        max_items=int(kwargs.get("max_items", 200)),
    )


def _handle_get_cr_detail(kwargs: dict) -> SkillResult:
    """S02: CR details. Required: cr_ids (a list or one integer)."""
    raw = kwargs.get("cr_ids") or kwargs.get("cr_id")
    if not raw:
        return _missing("cr_ids", "get_cr_detail")
    cr_ids = _cr_id_list(raw)
    return get_cr_details(cr_ids=cr_ids)


def _handle_get_st_build(kwargs: dict) -> SkillResult:
    """S03: the latest builds of an ST. Required: st_id."""
    st_id = kwargs.get("st_id")
    if not st_id:
        return _missing("st_id", "get_st_build")
    return get_st_latest_build(
        st_id=int(st_id),
        count=int(kwargs.get("count", 5)),
    )


def _handle_get_download_link(kwargs: dict) -> SkillResult:
    """S04: download links of a build. Required: st_id or build_id."""
    st_id = kwargs.get("st_id")
    build_id = kwargs.get("build_id")
    if not st_id and not build_id:
        return _err("Getting download links needs an st_id or a build_id.")
    return get_download_links(
        st_id=int(st_id) if st_id else None,
        build_id=build_id,
    )


def _handle_list_my_srs(kwargs: dict) -> SkillResult:
    """S05: list the SRs of the user saved in the Settings dialog. Optional: status, sp."""
    configured_user_id = read_user_id()
    requested_user_id = kwargs.get("user_id")
    if requested_user_id and not configured_user_id:
        return _err(
            "No QSC user ID is saved. Ask the user to click the Settings button under the chat "
            "box and enter their QSC user ID there; SRs of other users are never listed. Do not "
            "guess the ID."
        )
    if requested_user_id and str(requested_user_id).casefold() != configured_user_id.casefold():
        return _err("Only the SRs of the user saved in the Settings dialog can be listed.")
    return get_my_srs(
        user_id=configured_user_id or None,
        status=kwargs.get("status"),
        sp=kwargs.get("sp"),
        max_items=int(kwargs.get("max_items", 50)),
    )


def _handle_get_sr_crs(kwargs: dict) -> SkillResult:
    """S06: per-CR delivery status of an SR. Required: sr_id."""
    sr_id = kwargs.get("sr_id")
    if not sr_id:
        return _missing("sr_id", "get_sr_crs")
    return get_sr_cr_status(sr_id=int(sr_id))


def _handle_find_tool(kwargs: dict) -> SkillResult:
    """S07: find a tool and get its download links. Required: tool_name."""
    tool_name = kwargs.get("tool_name") or kwargs.get("name")
    if not tool_name:
        return _missing("tool_name", "find_tool")
    return find_and_download_tool(
        name=tool_name,
        platform=kwargs.get("platform") or kwargs.get("os"),
        version=kwargs.get("version"),
        architecture=kwargs.get("architecture") or kwargs.get("arch"),
        branch=kwargs.get("branch"),
        latest_only=str(kwargs.get("latest_only", "true")).lower() != "false",
    )


def _handle_check_license(kwargs: dict) -> SkillResult:
    """S17: check a tool feature license. Required: feature_id and one of tool_id / tool_name."""
    feature_id = kwargs.get("feature_id")
    if not feature_id:
        return _missing("feature_id", "check_license")
    return check_tool_license(
        feature_id=feature_id,
        tool_id=kwargs.get("tool_id"),
        tool_name=kwargs.get("tool_name") or kwargs.get("name"),
    )


def _handle_search_cr(kwargs: dict) -> SkillResult:
    """S08: is a CR already in a build (async). Required: cr_ids, build_id."""
    raw = kwargs.get("cr_ids") or kwargs.get("cr_id")
    build_id = kwargs.get("build_id")
    if not raw:
        return _missing("cr_ids", "search_cr")
    if not build_id:
        return _missing("build_id", "search_cr")
    cr_ids = _cr_id_list(raw)
    wait = str(kwargs.get("wait", "false")).lower() == "true"
    return search_cr_in_build(
        cr_ids=cr_ids,
        build_id=build_id,
        wait=wait,
        item_type=kwargs.get("item_type") or "auto",
    )


def _handle_check_released(kwargs: dict) -> SkillResult:
    """S13: were the CRs released with the ST (sync).

    Required: st_id. Optional: cr_ids (omitted = list every released CR).
    """
    st_id = kwargs.get("st_id")
    if not st_id:
        return _missing("st_id", "check_released")
    raw = kwargs.get("cr_ids") or kwargs.get("cr_id")
    if raw is None or raw == "":
        cr_ids = None
    elif isinstance(raw, (int, str)):
        cr_ids = [int(x) for x in str(raw).replace(",", " ").split()]
    else:
        cr_ids = [int(x) for x in raw]
    return check_released(st_id=int(st_id), cr_ids=cr_ids)


def _handle_release_diff(kwargs: dict) -> SkillResult:
    """S14: released -> look at the Diff.

    Required: st_id, base_build. Optional: cr_ids, distro_names.
    """
    st_id = kwargs.get("st_id")
    base = kwargs.get("base_build")
    if not st_id:
        return _missing("st_id", "release_diff")
    if not base:
        return _missing("base_build", "release_diff")
    raw = kwargs.get("cr_ids") or kwargs.get("cr_id")
    if raw is None or raw == "":
        cr_ids = None
    elif isinstance(raw, (int, str)):
        cr_ids = [int(x) for x in str(raw).replace(",", " ").split()]
    else:
        cr_ids = [int(x) for x in raw]
    distros = kwargs.get("distro_names")
    if isinstance(distros, str):
        distros = [d.strip() for d in distros.split(",") if d.strip()]
    return release_diff(
        st_id=int(st_id), cr_ids=cr_ids, base_build=base, distro_names=distros or None
    )


def _handle_release_diff_download(kwargs: dict) -> SkillResult:
    """S15: release check -> Diff status -> Diff download.

    Required: st_id, base_build. Files are written only when save_dir is given.
    """
    st_id = kwargs.get("st_id")
    base = kwargs.get("base_build")
    if not st_id:
        return _missing("st_id", "release_diff_download")
    if not base:
        return _missing("base_build", "release_diff_download")
    raw = kwargs.get("cr_ids") or kwargs.get("cr_id")
    if raw is None or raw == "":
        cr_ids = None
    elif isinstance(raw, (int, str)):
        cr_ids = [int(x) for x in str(raw).replace(",", " ").split()]
    else:
        cr_ids = [int(x) for x in raw]
    distros = kwargs.get("distro_names")
    if isinstance(distros, str):
        distros = [d.strip() for d in distros.split(",") if d.strip()]
    return release_diff_download(
        st_id=int(st_id),
        base_build=base,
        cr_ids=cr_ids,
        distro_names=distros or None,
        save_dir=kwargs.get("save_dir") or None,
    )


def _handle_build_delta(kwargs: dict) -> SkillResult:
    """S09: CR differences between two builds (async). Required: old_build, new_build."""
    old_build = kwargs.get("old_build")
    new_build = kwargs.get("new_build")
    if not old_build:
        return _missing("old_build", "build_delta")
    if not new_build:
        return _missing("new_build", "build_delta")
    wait = str(kwargs.get("wait", "false")).lower() == "true"
    return get_build_delta(
        old_build=old_build,
        new_build=new_build,
        item_type=kwargs.get("item_type", "ProductBuild"),
        wait=wait,
    )


def _handle_known_issues(kwargs: dict) -> SkillResult:
    """
    S10: known issues of a version (async). Two ways to call it:
      A) give softwareProductName + releaseTag directly (parameter names sp_name / release_tag,
         or software_product_name / softwareProductName / releaseTag)
      B) give only st_id (and optionally build_id); the two fields are read from that ST's release
      detail
    When both are given, A wins.
    """
    sp_name = (
        kwargs.get("sp_name")
        or kwargs.get("software_product_name")
        or kwargs.get("softwareProductName")
    )
    release_tag = kwargs.get("release_tag") or kwargs.get("releaseTag")
    note = ""
    if not (sp_name and release_tag):
        st_id = kwargs.get("st_id")
        if not st_id:
            return _err("known_issues needs either st_id or sp_name + release_tag.")
        resolved, why = resolve_known_issues_params(int(st_id), kwargs.get("build_id"))
        if not resolved:
            return _err(why)
        sp_name = sp_name or resolved["software_product_name"]
        release_tag = release_tag or resolved["release_tag"]
        note = (
            f"Parameters were looked up ({why}): "
            f"softwareProductName={sp_name}, releaseTag={release_tag}\n"
        )
    wait = str(kwargs.get("wait", "false")).lower() == "true"
    res = get_known_issues(
        software_product_name=sp_name,
        release_tag=release_tag,
        fix_status=kwargs.get("fix_status"),
        wait=wait,
    )
    if note and isinstance(res.message, str):
        res.message = note + res.message
    return res


def _handle_check_job(kwargs: dict) -> SkillResult:
    """The state of an async job. Required: job_id."""
    job_id = kwargs.get("job_id")
    if not job_id:
        return _missing("job_id", "check_job")
    return check_async_job(job_id=job_id)


def _handle_diff_status(kwargs: dict) -> SkillResult:
    """Can the diff package between two builds be downloaded. Required: base_build, target_build."""
    base = kwargs.get("base_build")
    target = kwargs.get("target_build")
    if not base:
        return _missing("base_build", "diff_status")
    if not target:
        return _missing("target_build", "diff_status")
    distros = kwargs.get("distro_names")  # optional, a list of strings
    if isinstance(distros, str):
        distros = [d.strip() for d in distros.split(",") if d.strip()]
    return get_diff_status(
        base_build=base,
        target_build=target,
        distro_names=distros or None,
    )


def _handle_prepare_add_cr(kwargs: dict) -> SkillResult:
    """Add CRs to a Service Task; st_id preferred, sr_id is a legacy ST alias."""
    if kwargs.get("st_id") and kwargs.get("sr_id") and str(kwargs["st_id"]) != str(kwargs["sr_id"]):
        return _err("Conflicting st_id and legacy sr_id.")
    sr_id = kwargs.get("st_id") or kwargs.get("sr_id")
    raw = kwargs.get("cr_ids") or kwargs.get("cr_id")
    if not sr_id:
        return _missing("st_id", "prepare_add_cr")
    if not raw:
        return _missing("cr_ids", "prepare_add_cr")
    if str(kwargs.get("skip_check", "false")).lower() == "true":
        return _err("The baseline CR check cannot be skipped; provide base_build.")
    cr_ids = _cr_id_list(raw)
    dry_run = bool(kwargs.get("dry_run", False))
    if dry_run:
        return _dry_run_result(
            "prepare_add_cr",
            f"Would add {len(cr_ids)} CR(s) to ST {sr_id}: {cr_ids}\n"
            f"(dry-run: no confirmation is registered and no network request is made)",
        )
    return prepare_add_cr_to_sr(
        st_id=int(sr_id),
        cr_ids=cr_ids,
        base_build=kwargs.get("base_build") or kwargs.get("baseline"),
        item_type=kwargs.get("item_type") or "auto",
        conversation_id=str(kwargs.get("conversation_id") or ""),
    )


def _handle_confirm_add_cr(kwargs: dict) -> SkillResult:
    """S11 stage two: run the confirmed write. Required: confirm_token."""
    token = kwargs.get("confirm_token") or kwargs.get("token")
    if not token:
        return _missing("confirm_token", "confirm_add_cr")
    return confirm_add_cr_to_sr(
        confirm_token=token, conversation_id=str(kwargs.get("conversation_id") or "")
    )


def _handle_prepare_create_sr(kwargs: dict) -> SkillResult:
    """S12 stage one: prepare creating a Standard Request.

    Required: sp, cr_ids, base_build. Optional: comments, family.
    """
    sp = kwargs.get("sp") or kwargs.get("software_product")
    raw = kwargs.get("cr_ids") or kwargs.get("cr_id")
    if not sp:
        return _missing("sp", "prepare_create_sr")
    if not raw:
        return _missing("cr_ids", "prepare_create_sr")
    if str(kwargs.get("skip_check", "false")).lower() == "true":
        return _err("The baseline CR check cannot be skipped; provide base_build.")
    if isinstance(raw, (int, str)):
        cr_ids = [int(x) for x in str(raw).replace(",", " ").split()]
    else:
        cr_ids = [int(x) for x in raw]
    dry_run = bool(kwargs.get("dry_run", False))
    if dry_run:
        return _dry_run_result(
            "prepare_create_sr",
            f"Would create a Standard Request for SP `{sp}` with {len(cr_ids)} CR(s): {cr_ids}\n"
            f"(dry-run: no confirmation is registered and no network request is made)",
        )
    return prepare_create_sr(
        software_product=sp,
        cr_ids=cr_ids,
        comments=kwargs.get("comments", "") or "",
        software_product_family=kwargs.get("family") or kwargs.get("software_product_family"),
        base_build=kwargs.get("base_build") or kwargs.get("baseline"),
        item_type=kwargs.get("item_type") or "auto",
        conversation_id=str(kwargs.get("conversation_id") or ""),
    )


def _handle_confirm_create_sr(kwargs: dict) -> SkillResult:
    """S12 stage two: run the confirmed write. Required: confirm_token."""
    token = kwargs.get("confirm_token") or kwargs.get("token")
    if not token:
        return _missing("confirm_token", "confirm_create_sr")
    return confirm_create_sr(
        confirm_token=token, conversation_id=str(kwargs.get("conversation_id") or "")
    )


def _handle_get_st(kwargs: dict) -> SkillResult:
    """Details of one ST. Required: st_id."""
    st_id = kwargs.get("st_id")
    if not st_id:
        return _missing("st_id", "get_st")
    return get_st(st_id=st_id)


def _as_int(value, default: int) -> int:
    """An int from a model-supplied value; the default when it is empty or not a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_str_dict(value, name: str) -> tuple[dict, str]:
    """A filter object from a model-supplied value; (dict, "") or ({}, error text)."""
    if value in (None, "", {}):
        return {}, ""
    if isinstance(value, dict):
        return dict(value), ""
    return {}, (
        f"`{name}` must be an object such as {{\"softwareProduct\": \"X.LA.1.0\"}}, "
        f"not {type(value).__name__} {str(value)[:40]!r}."
    )


def _handle_list_sts(kwargs: dict) -> SkillResult:
    """List STs. Optional: filters / contains (dicts), sp, subject, max_items, sort, page."""
    filters, bad = _as_str_dict(kwargs.get("filters"), "filters")
    contains, bad2 = _as_str_dict(kwargs.get("contains"), "contains")
    if bad or bad2:
        return _err(bad or bad2)
    if kwargs.get("sp"):
        filters["softwareProduct"] = kwargs["sp"]
    if kwargs.get("subject"):
        contains["subject"] = kwargs["subject"]
    return list_sts(
        filters=filters,
        contains=contains,
        max_items=_as_int(kwargs.get("max_items"), 20),
        sort=kwargs.get("sort") or "requestedDate,desc",
        page_number=_as_int(kwargs.get("page"), 0),
    )


def _handle_prepare_create_st(kwargs: dict) -> SkillResult:
    """Create an ST (stage one). Needs softwareProduct+tag, or a base_build."""
    raw = kwargs.get("cr_ids")
    cr_ids = _cr_id_list(raw) if raw else None
    if kwargs.get("dry_run"):
        return _dry_run_result("prepare_create_st", f"Would create an ST with CRs {cr_ids or []}.")
    return prepare_create_st(
        software_product=kwargs.get("sp") or kwargs.get("software_product"),
        base_build=kwargs.get("base_build"),
        base_build_tag=kwargs.get("base_build_tag"),
        base_build_spf=kwargs.get("base_build_spf"),
        base_build_spf_tag=kwargs.get("base_build_spf_tag"),
        subject=kwargs.get("subject"),
        customer_case_id=kwargs.get("customer_case_id"),
        cr_ids=cr_ids,
        conversation_id=str(kwargs.get("conversation_id") or ""),
    )


def _handle_prepare_update_st(kwargs: dict) -> SkillResult:
    """Change an ST's subject (stage one). Required: st_id, subject."""
    st_id = kwargs.get("st_id")
    if not st_id:
        return _missing("st_id", "prepare_update_st")
    if not kwargs.get("subject"):
        return _missing("subject", "prepare_update_st")
    if kwargs.get("dry_run"):
        return _dry_run_result(
            "prepare_update_st", f"Would set the subject of ST {st_id} to: {kwargs['subject']}"
        )
    return prepare_update_st(
        st_id=st_id,
        subject=str(kwargs["subject"]),
        conversation_id=str(kwargs.get("conversation_id") or ""),
    )


def _handle_cancel_op(kwargs: dict) -> SkillResult:
    """Drop a pending write. Required: confirm_token."""
    token = kwargs.get("confirm_token") or kwargs.get("token")
    if not token:
        return _missing("confirm_token", "cancel_op")
    return cg.cancel(token, conversation_id=str(kwargs.get("conversation_id") or ""))


def _handle_ledger_summary(kwargs: dict) -> SkillResult:
    """The summary of the CR x build verdict ledger."""
    try:
        text = _ledger.format_summary()
        s = _ledger.summary()
        return SkillResult(ok=True, data=s, message=text)
    except Exception as e:
        return _err(f"Ledger lookup failed: {e}")


def _handle_ledger_query(kwargs: dict) -> SkillResult:
    """Query the ledger. Optional: cr_id, build_id, status, stale_only."""
    cr_id = kwargs.get("cr_id")
    build_id = kwargs.get("build_id")
    status = kwargs.get("status")
    stale = bool(kwargs.get("stale_only", False))
    try:
        rows = _ledger.query_judgments(
            cr_ids=[int(cr_id)] if cr_id else None,
            build_id=build_id,
            status=status,
            stale_only=stale,
        )
        if not rows:
            return SkillResult(
                ok=True, data={"rows": []}, message="No matching record in the ledger."
            )
        lines = []
        for r in rows[:30]:
            stale_flag = " [stale]" if r["is_stale"] else ""
            lines.append(
                f"  CR {r['cr_id']} x ...{r['build_id'][-20:]} "
                f"-> {r['status']}{stale_flag} ({r['queried_at_iso']})"
            )
        msg = f"Ledger result ({len(rows)} row(s)):\n" + "\n".join(lines)
        if len(rows) > 30:
            msg += "\n  ... only the first 30 are shown"
        return SkillResult(ok=True, data={"rows": rows[:30], "total": len(rows)}, message=msg)
    except Exception as e:
        return _err(f"Ledger lookup failed: {e}")


# ------------------------------------------------------------------------------
# Routing table
# ------------------------------------------------------------------------------
_HANDLERS: dict[str, callable] = {
    # ST / Build
    "list_st_crs": _handle_list_st_crs,
    "get_cr_detail": _handle_get_cr_detail,
    "get_st_build": _handle_get_st_build,
    "get_download_link": _handle_get_download_link,
    # SR
    "list_my_srs": _handle_list_my_srs,
    "get_sr_crs": _handle_get_sr_crs,
    # Tools
    "find_tool": _handle_find_tool,
    "check_license": _handle_check_license,
    # CR analysis (async)
    "search_cr": _handle_search_cr,
    "check_released": _handle_check_released,
    "release_diff": _handle_release_diff,
    "release_diff_download": _handle_release_diff_download,
    "build_delta": _handle_build_delta,
    "known_issues": _handle_known_issues,
    "check_job": _handle_check_job,
    "diff_status": _handle_diff_status,
    # Writes (two stages)
    "prepare_add_cr": _handle_prepare_add_cr,
    "confirm_add_cr": _handle_confirm_add_cr,
    "prepare_create_sr": _handle_prepare_create_sr,
    "confirm_create_sr": _handle_confirm_create_sr,
    "cancel_op": _handle_cancel_op,
    # ST records
    "get_st": _handle_get_st,
    "list_sts": _handle_list_sts,
    "prepare_create_st": _handle_prepare_create_st,
    "prepare_update_st": _handle_prepare_update_st,
    # Ledger
    "ledger_summary": _handle_ledger_summary,
    "ledger_query": _handle_ledger_query,
}

# Intent aliases (the model may use other words)
_ALIASES: dict[str, str] = {
    "cr_list": "list_st_crs",
    "cr_detail": "get_cr_detail",
    "build_status": "get_st_build",
    "download": "get_download_link",
    "my_srs": "list_my_srs",
    "sr_status": "list_my_srs",
    "sr_cr_status": "get_sr_crs",
    "tool": "find_tool",
    "delta": "build_delta",
    "cr_in_build": "search_cr",
    "check_release": "check_released",
    "check_raise": "check_released",
    "released": "check_released",
    "release_check_diff": "release_diff",
    "check_diff": "release_diff",
    "download_diff": "release_diff_download",
    "job_status": "check_job",
    "diff_check": "diff_status",
    "can_download": "diff_status",
    "add_cr": "prepare_add_cr",
    "create_sr": "prepare_create_sr",
    "cancel": "cancel_op",
    "st_detail": "get_st",
    "st_list": "list_sts",
    "create_st": "prepare_create_st",
    "update_st": "prepare_update_st",
    "ledger": "ledger_summary",
    "judgment_history": "ledger_query",
    "cr_history": "ledger_query",
}


# ------------------------------------------------------------------------------
# Intent groups
# ------------------------------------------------------------------------------
#
# The extension exposes the groups through different doors:
#   READ     -> the read-only tool (never changes QSC data)
#   DOWNLOAD -> the download tool (writes files on this computer)
#   PREPARE  -> the dialog's check route (registers a pending write, changes nothing yet)
#   CONFIRM  -> reachable ONLY from the Submit SR dialog's routes, never from a tool
#
# Aliases are resolved first, so an alias can never reach a group its target is
# not allowed in.

READ_INTENTS: frozenset[str] = frozenset(
    {
        "list_st_crs",
        "get_cr_detail",
        "get_st_build",
        "get_download_link",
        "list_my_srs",
        "get_sr_crs",
        "get_st",
        "list_sts",
        "find_tool",
        "check_license",
        "search_cr",
        "check_released",
        "release_diff",
        "build_delta",
        "known_issues",
        "check_job",
        "diff_status",
        "ledger_summary",
        "ledger_query",
    }
)
DOWNLOAD_INTENTS: frozenset[str] = frozenset({"release_diff_download"})
PREPARE_INTENTS: frozenset[str] = frozenset(
    {"prepare_add_cr", "prepare_create_sr", "prepare_create_st", "prepare_update_st"}
)
CONFIRM_INTENTS: frozenset[str] = frozenset({"confirm_add_cr", "confirm_create_sr", "cancel_op"})


def resolve_intent(intent: str) -> str:
    """The canonical intent name for ``intent`` (an alias maps to its target)."""
    return _ALIASES.get(intent, intent)


def intent_group(intent: str) -> str | None:
    """``read`` / ``download`` / ``prepare`` / ``confirm``, or ``None`` if unknown."""
    name = resolve_intent(intent)
    if name in READ_INTENTS:
        return "read"
    if name in DOWNLOAD_INTENTS:
        return "download"
    if name in PREPARE_INTENTS:
        return "prepare"
    if name in CONFIRM_INTENTS:
        return "confirm"
    return None


# ------------------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------------------
def dispatch(
    intent: str,
    dry_run: bool = False,
    *,
    allowed_groups: frozenset[str] | None = None,
    **kwargs,
) -> SkillResult:
    """
    Route an intent to its skill.

    Arguments:
        intent   : the intent name (see the routing table)
        dry_run  : when True a write intent (prepare_add_cr / prepare_create_sr)
                   only returns a description of what it would do: no confirmation
                   is registered and no network request is made. Read intents are unaffected.
        **kwargs : the arguments of the skill

    Returns:
        a SkillResult - the caller shows .message

    Examples:
        dispatch("list_st_crs", st_id="<ST_ID>")
        dispatch("build_delta", old_build="<OLD_BUILD>", new_build="<NEW_BUILD>")
        dispatch("prepare_add_cr", sr_id="<SR_ID>", cr_ids=["<CR_ID>"])
        dispatch("prepare_add_cr", sr_id="<SR_ID>", cr_ids=["<CR_ID>"], dry_run=True)
        dispatch("confirm_add_cr", confirm_token="a3b2c1")
    """
    # Resolve aliases
    resolved = resolve_intent(intent)

    if allowed_groups is not None and intent_group(resolved) not in allowed_groups:
        return SkillResult(
            ok=False,
            message=(
                f"`{intent}` is not available through this tool. "
                "Writes to QSC are made in the Submit SR dialog, never by a tool call."
            ),
        )

    handler = _HANDLERS.get(resolved)
    if handler is None:
        available = sorted(set(list(_HANDLERS.keys()) + list(_ALIASES.keys())))
        return SkillResult(
            ok=False,
            message=(
                f"Unknown intent: `{intent}`.\n\n"
                f"Available intents:\n" + "\n".join(f"  - `{k}`" for k in available)
            ),
        )

    # dry_run is passed on to write handlers (read intents ignore it)
    if dry_run:
        kwargs["dry_run"] = True

    try:
        return handler(kwargs)
    except Exception as e:
        log.warning(
            "intent %s raised %s: %s (argument names: %s)",
            resolved, type(e).__name__, e, sorted(kwargs),
        )
        return SkillResult(
            ok=False,
            message=f"Internal error while handling `{intent}`: {e}",
        )


def list_intents() -> list[str]:
    """Every available intent name (aliases included)."""
    return sorted(set(list(_HANDLERS.keys()) + list(_ALIASES.keys())))
