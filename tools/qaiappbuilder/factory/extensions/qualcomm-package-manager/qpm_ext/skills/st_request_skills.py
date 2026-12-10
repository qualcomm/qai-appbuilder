# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLR0917, PLR2004 - a skill turns any failure into an ok=False result; keyword-style skill signatures; one exit per outcome
"""
skills/st_request_skills.py - Service Task (ST = chipSoftware service request) records
=====================================================================================

Covers the ST resource of the QSC Public API:
  list    GET   /chipSoftware/serviceRequests
  get     GET   /chipSoftware/serviceRequests/{id}
  create  POST  /chipSoftware/serviceRequests          (behind the confirmation gate)
  update  PATCH /chipSoftware/serviceRequests/{id}     (behind the confirmation gate; subject only)

Creating / updating is never retried automatically: one request is sent, and a 5xx or network
failure is reported as "outcome unknown".
"""

from __future__ import annotations

from typing import Any

from .. import confirm_gate as cg
from ..qsc_client import QSCClient, QSCError, QSCNotFoundError, build_filter, get_client
from .st_skills import SkillResult, _err, _fmt_date, _handle_qsc_error

_PATH = "/chipSoftware/serviceRequests"
_MAX_CRS = 30
_SUBJECT_MAX = 500

# list filter fields that take a contains match through the `_cnt` modifier
_LIST_FILTER_FIELDS = (
    "softwareProduct",
    "requester",
    "subject",
    "customerCaseId",
    "baseBuild",
    "baseBuildSpf",
    "latestRelease",
)


def _line(d: dict, key: str) -> str:
    v = d.get(key)
    return "" if v is None else str(v)


def _fmt_st(d: dict) -> str:
    owners = d.get("owners") or {}
    lines = [f"ST **{d.get('serviceRequestId', '?')}**"]
    for label, key in (
        ("Subject", "subject"),
        ("Software product", "softwareProduct"),
        ("Base build", "baseBuild"),
        ("Base build tag", "baseBuildTag"),
        ("Base SPF", "baseBuildSpf"),
        ("Base SPF tag", "baseBuildSpfTag"),
        ("Requester", "requester"),
        ("Customer case", "customerCaseId"),
    ):
        if _line(d, key):
            lines.append(f"  {label}: {_line(d, key)}")
    if d.get("requestedDate"):
        lines.append(f"  Requested: {_fmt_date(str(d['requestedDate']))}")
    if owners.get("primaryOwner"):
        lines.append(f"  Primary owner: {', '.join(map(str, owners['primaryOwner']))}")
    if owners.get("secondaryOwner"):
        lines.append(f"  Secondary owner: {', '.join(map(str, owners['secondaryOwner']))}")
    return "\n".join(lines)


def _st_id(value: Any) -> int | None:
    s = str(value).strip()
    return int(s) if s.isdigit() and int(s) > 0 else None


# ------------------------------------------------------------------------------
# Read
# ------------------------------------------------------------------------------
def get_st(st_id: int | str, client: QSCClient | None = None) -> SkillResult:
    """Details of one ST. Abandoned / inaccessible / unknown STs come back as 404."""
    sid = _st_id(st_id)
    if sid is None:
        return _err("The ST number must be a positive integer.")
    try:
        d = (client or get_client()).get(f"{_PATH}/{sid}")
    except QSCNotFoundError:
        return _err(
            f"ST {sid} was not found: it does not exist, was abandoned, or is not available to you."
        )
    except QSCError as e:
        return _handle_qsc_error(e, f"Reading ST {sid}")
    if not isinstance(d, dict):
        return _err(f"QSC returned an unexpected answer for ST {sid}.")
    return SkillResult(ok=True, data=d, message=_fmt_st(d))


def list_sts(
    filters: dict[str, str] | None = None,
    contains: dict[str, str] | None = None,
    max_items: int = 20,
    sort: str = "requestedDate,desc",
    page_number: int = 0,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    One page-walk over the ST list.

    filters:  exact matches, e.g. {"softwareProduct": "X.LA.1.0", "subject": "Patch"}
    contains: contains matches, e.g. {"subject": "Quarterly"} (sent as ``subject_cnt``)
    """
    conditions: dict[str, str] = {}
    for k, v in (filters or {}).items():
        if k in (*_LIST_FILTER_FIELDS, "serviceRequestId", "master", "buildType") and str(v):
            conditions[k] = str(v)
    for k, v in (contains or {}).items():
        if k in _LIST_FILTER_FIELDS and str(v):
            conditions[f"{k}_cnt"] = str(v)
    if any(ch in v for v in conditions.values() for ch in ",|"):
        return _err("Filter values must not contain ',' or '|'.")
    max_items = max(1, min(int(max_items), 200))
    params: dict[str, Any] = {"sort": sort or "requestedDate,desc"}
    if conditions:
        params["filter"] = build_filter(conditions)
    try:
        c = client or get_client()
        params.update(pageSize=min(max_items, 100), pageNumber=max(0, int(page_number)))
        resp = c.get(_PATH, params)
    except QSCError as e:
        return _handle_qsc_error(e, "Listing STs")
    rows = resp.get("data", []) if isinstance(resp, dict) else (resp or [])
    total = resp.get("total", len(rows)) if isinstance(resp, dict) else len(rows)
    rows = rows[:max_items]
    if not rows:
        return SkillResult(ok=True, data={"total": 0, "sts": []}, message="No matching STs.")
    lines = [f"{len(rows)} of {total} ST(s):"]
    for r in rows:
        lines.append(
            f"  - ST {r.get('serviceRequestId')} | {_line(r, 'softwareProduct')} | "
            f"{_line(r, 'subject') or '(no subject)'} | {_line(r, 'requester')} | "
            f"{_fmt_date(_line(r, 'requestedDate'))} | latest: {_line(r, 'latestRelease') or '-'}"
        )
    if total > len(rows):
        lines.append("  ... more exist; narrow the filter or ask for the next page.")
    return SkillResult(ok=True, data={"total": total, "sts": rows}, message="\n".join(lines))


# ------------------------------------------------------------------------------
# Write: create
# ------------------------------------------------------------------------------
def _create_payload(
    software_product: str | None,
    base_build: str | None,
    base_build_tag: str | None,
    base_build_spf: str | None,
    base_build_spf_tag: str | None,
    subject: str | None,
    customer_case_id: str | None,
    cr_ids: list[int] | None,
) -> dict | str:
    """The POST body, or an error string when the build inputs are insufficient."""
    ok_inputs = (
        (software_product and base_build_tag)
        or (software_product and base_build_spf_tag)
        or base_build
    )
    if not ok_inputs:
        return (
            "Give one of: software product + base build tag, software product + base SPF tag, "
            "or a base build."
        )
    ids = list(dict.fromkeys(int(x) for x in (cr_ids or [])))
    if len(ids) > _MAX_CRS:
        return f"At most {_MAX_CRS} CRs per ST; {len(ids)} were given."
    if subject and len(subject) > _SUBJECT_MAX:
        return f"The subject is too long ({_SUBJECT_MAX} characters at most)."
    payload: dict = {}
    for key, val in (
        ("softwareProduct", software_product),
        ("baseBuild", base_build),
        ("baseBuildTag", base_build_tag),
        ("baseBuildSpf", base_build_spf),
        ("baseBuildSpfTag", base_build_spf_tag),
        ("subject", subject),
        ("customerCaseId", customer_case_id),
    ):
        if val:
            payload[key] = str(val)
    if ids:
        payload["changeRequests"] = ids
    return payload


def prepare_create_st(
    software_product: str | None = None,
    base_build: str | None = None,
    base_build_tag: str | None = None,
    base_build_spf: str | None = None,
    base_build_spf_tag: str | None = None,
    subject: str | None = None,
    customer_case_id: str | None = None,
    cr_ids: list[int] | None = None,
    client: QSCClient | None = None,
    conversation_id: str = "",
) -> SkillResult:
    """Stage one of creating an ST: validate and register the write. Sends nothing."""
    try:
        payload = _create_payload(
            software_product,
            base_build,
            base_build_tag,
            base_build_spf,
            base_build_spf_tag,
            subject,
            customer_case_id,
            cr_ids,
        )
    except (TypeError, ValueError):
        return _err("The CR numbers must be integers.")
    if isinstance(payload, str):
        return _err(payload)
    c = client or get_client()
    shown = "\n".join(f"**{k}**: {v}" for k, v in payload.items() if k != "changeRequests")
    if payload.get("changeRequests"):
        shown += f"\n**changeRequests** ({len(payload['changeRequests'])}): " + ", ".join(
            map(str, payload["changeRequests"])
        )
    ctx = cg.prepare(
        operation="Create a Service Task (ST)",
        summary=shown,
        execute_fn=lambda: _do_create_st(c, payload),
        conversation_id=conversation_id,
    )
    return SkillResult(
        ok=True,
        data={"confirm_token": ctx.token, "payload": payload},
        message=cg.format_confirm_prompt(ctx),
    )


def _do_create_st(client: QSCClient, payload: dict) -> SkillResult:
    """POST once (retry=False). Called by confirm_gate.execute()."""
    try:
        data = client.post(_PATH, payload, retry=False)
    except QSCError as e:
        if e.status_code >= 500 or not e.status_code:
            return _err(
                f"Creating the ST failed ({e}); **it is unknown whether it was created**. List "
                "your STs to check before trying again."
            )
        return _handle_qsc_error(e, "Creating the ST")
    sid = _st_id(data.get("serviceRequestId")) if isinstance(data, dict) else None
    if sid is None:
        return SkillResult(
            ok=False,
            data={"resp": data},
            message="Create ST outcome unknown (no service request ID in the answer). List your "
            "STs before trying again; do not retry automatically.",
        )
    return SkillResult(
        ok=True,
        data={"st_id": sid, "resp": data},
        message="[created] Service Task created.\n" + _fmt_st(data),
    )


# ------------------------------------------------------------------------------
# Write: update (subject only)
# ------------------------------------------------------------------------------
def prepare_update_st(
    st_id: int | str,
    subject: str,
    client: QSCClient | None = None,
    conversation_id: str = "",
) -> SkillResult:
    """Stage one of changing an ST's subject. Sends nothing, but reads the current subject."""
    sid = _st_id(st_id)
    if sid is None:
        return _err("The ST number must be a positive integer.")
    subject = (subject or "").strip()
    if not subject or "\n" in subject or len(subject) > _SUBJECT_MAX:
        return _err(f"The new subject must be one line of 1-{_SUBJECT_MAX} characters.")
    c = client or get_client()
    current = get_st(sid, client=c)
    if not current.ok:
        return current
    old = str((current.data or {}).get("subject") or "")
    if old == subject:
        return _err(f"ST {sid} already has this subject; nothing to change.")
    ctx = cg.prepare(
        operation=f"Change the subject of ST {sid}",
        summary=(
            f"**ST**: {sid}\n**Current subject**: {old or '(none)'}\n**New subject**: {subject}"
        ),
        execute_fn=lambda: _do_update_st(c, sid, subject),
        conversation_id=conversation_id,
    )
    return SkillResult(
        ok=True,
        data={"confirm_token": ctx.token, "st_id": sid, "subject": subject},
        message=cg.format_confirm_prompt(ctx),
    )


def _do_update_st(client: QSCClient, sid: int, subject: str) -> SkillResult:
    """PATCH once (retry=False), then report what QSC says the subject is."""
    try:
        data = client.patch(f"{_PATH}/{sid}", {"subject": subject}, retry=False)
    except QSCError as e:
        if e.status_code >= 500 or not e.status_code:
            return _err(
                f"Updating ST {sid} failed ({e}); **it is unknown whether it was changed**. "
                "Read the ST before trying again."
            )
        return _handle_qsc_error(e, f"Updating ST {sid}")
    got = str(data.get("subject")) if isinstance(data, dict) and "subject" in data else None
    if got != subject:
        return SkillResult(
            ok=False,
            data={"st_id": sid, "resp": data},
            message=f"ST {sid} was patched but the answer does not show the new subject "
            f"(got {got!r}). Read the ST to check.",
        )
    return SkillResult(
        ok=True,
        data={"st_id": sid, "resp": data},
        message=f"[updated] Subject of ST {sid} is now: {subject}",
    )
