# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLC0415 - ported runtime: lazy imports break import cycles between the skill modules
"""
skills/sr_skills.py - Standard Request lookups
==================================================

Covers:
  S05  my SRs (list)
  S06  per-CR delivery status of one SR (detail)
"""

from __future__ import annotations

from ..qsc_client import (
    QSCClient,
    QSCError,
    build_filter,
    get_client,
)
from .st_skills import SkillResult, _err, _fmt_date, _handle_qsc_error


# ------------------------------------------------------------------------------
# S05 - my SRs (list)
# ------------------------------------------------------------------------------
def get_my_srs(
    user_id: str | None = None,
    status: str | None = None,
    sp: str | None = None,
    max_items: int = 50,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S05: list the Standard Requests the current user submitted, with their status.

    Arguments:
        user_id   : the user id; the one saved in the Settings dialog when None
        status    : filter by status ("Active"/"Completed"/"Failed" ...); None = no filter
        sp        : filter by softwareProduct; None = no filter
        max_items : maximum rows returned

    Shape of the returned data:
        {
          "user_id": "<USER_ID>",
          "total": 3,
          "srs": [
            {
              "standardRequestId": "<SR_ID>",
              "softwareProduct": "<SOFTWARE_PRODUCT>",
              "status": "<STATUS>",
              "requestedDate": "<DATE>",
              "comments": ""
            },
            ...
          ]
        }
    """
    from ..config import read_user_id

    c = client or get_client()
    uid = user_id or read_user_id()

    if not uid:
        return _err(
            "No QSC user ID is saved. Ask the user to click the Settings button under the chat "
            "box and enter their QSC user ID there. Do not guess the ID, and do not tell them "
            "where to find it in QSC."
        )

    # Build the filter
    conditions: dict[str, str] = {"requester": uid}
    if status:
        conditions["status"] = status
    if sp:
        conditions["softwareProduct"] = sp

    params = {"filter": build_filter(conditions)}

    try:
        items = c.get_all_pages(
            "/chipSoftware/standardRequests",
            params=params,
            page_size=50,
            max_items=max_items,
        )
    except QSCError as e:
        return _handle_qsc_error(e, "listing Standard Requests")

    if not items:
        filter_desc = f" (filter: {conditions})" if len(conditions) > 1 else ""
        return SkillResult(
            ok=True,
            data={"user_id": uid, "total": 0, "srs": []},
            message=(
                f"No Standard Request was found for user {uid}{filter_desc}. In QSC the requester "
                "is the user's e-mail address (for example name@company.com). If the saved user "
                "ID is not the full e-mail address, ask the user to correct it in Settings; "
                "otherwise they may simply have none."
            ),
        )

    srs = []
    for item in items:
        st = item.get("status", "")
        srs.append(
            {
                "standardRequestId": item.get("standardRequestId") or item.get("id"),
                "softwareProduct": item.get("softwareProduct", ""),
                "status": st,
                "requestedDate": _fmt_date(item.get("requestedDate", "")),
                "comments": item.get("comments", ""),
            }
        )

    # Count by status
    status_counts: dict[str, int] = {}
    for sr in srs:
        s = sr["status"] or "Unknown"
        status_counts[s] = status_counts.get(s, 0) + 1
    status_summary = "  ".join(f"{s}:{n}" for s, n in status_counts.items())

    lines = [f"User {uid} has {len(srs)} Standard Request(s) ({status_summary}):\n"]
    for sr in srs:
        lines.append(
            f"  SR {sr['standardRequestId']}  [{sr['status']}]"
            f"  {sr['softwareProduct']}"
            f"  {sr['requestedDate']}"
        )

    return SkillResult(
        ok=True,
        data={"user_id": uid, "total": len(srs), "srs": srs},
        message="\n".join(lines),
    )


# ------------------------------------------------------------------------------
# S06 - per-CR delivery status of an SR
# ------------------------------------------------------------------------------
def get_sr_cr_status(
    sr_id: int | str,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S06: read one Standard Request and show the delivery status of each CR.

    Arguments:
        sr_id : Standard Request ID

    Shape of the returned data:
        {
          "standardRequestId": "<SR_ID>",
          "softwareProduct": "<SOFTWARE_PRODUCT>",
          "status": "<STATUS>",
          "requestedDate": "<DATE>",
          "crs": [
            {
              "changeRequestNumber": "<CR_ID>",
              "title": "<CR_TITLE>",
              "status": "Unknown",
              "estimatedDeliveryDate": null,
              "deliveredDate": null
            }
          ],
          "summary": {
            "total": 1,
            "delivered": 0,
            "pending": 0,
            "rejected": 0,
            "unknown": 1
          }
        }
    """
    c = client or get_client()
    srid = int(sr_id)

    try:
        resp = c.get(f"/chipSoftware/standardRequests/{srid}")
    except QSCError as e:
        return _handle_qsc_error(e, f"reading SR {srid}")

    if not resp:
        return _err(f"SR {srid} does not exist or you have no access to it.")

    st = resp.get("status", "")
    sp = resp.get("softwareProduct", "")
    raw_crs = resp.get("changeRequests") or []

    crs = []
    summary = {"total": 0, "delivered": 0, "pending": 0, "rejected": 0, "unknown": 0}

    for item in raw_crs:
        cr_status = item.get("status", "Unknown")
        crs.append(
            {
                "changeRequestNumber": item.get("changeRequestNumber") or item.get("id"),
                "title": item.get("changeRequestTitle") or item.get("title", ""),
                "status": cr_status,
                "estimatedDeliveryDate": item.get("estimatedDeliveryDate"),
                "deliveredDate": item.get("deliveredDate"),
            }
        )
        summary["total"] += 1
        if cr_status == "Delivered":
            summary["delivered"] += 1
        elif cr_status in ("Pending Review", "Accepted"):
            summary["pending"] += 1
        elif cr_status == "Rejected":
            summary["rejected"] += 1
        else:
            summary["unknown"] += 1

    # Build the message
    lines = [
        f"SR {srid}  [{st}]  {sp}",
        f"Submitted: {_fmt_date(resp.get('requestedDate', ''))}",
        f"CR progress: {summary['total']} in total - "
        f"delivered {summary['delivered']}  pending {summary['pending']}  "
        f"rejected {summary['rejected']}  unknown {summary['unknown']}",
        "",
    ]

    for cr in crs:
        status_icon = {
            "Delivered": "[delivered]",
            "Accepted": "[accepted]",
            "Pending Review": "[pending review]",
            "Rejected": "[rejected]",
        }.get(cr["status"], "[?]")

        line = (
            f"  {status_icon} CR {cr['changeRequestNumber']}: {cr['title'][:60]}  [{cr['status']}]"
        )
        if cr.get("estimatedDeliveryDate"):
            line += f"  expected: {cr['estimatedDeliveryDate']}"
        if cr.get("deliveredDate"):
            line += f"  delivered: {cr['deliveredDate']}"
        lines.append(line)

    if resp.get("comments"):
        lines.append(f"\nNote: {resp['comments']}")

    return SkillResult(
        ok=True,
        data={
            "standardRequestId": srid,
            "softwareProduct": sp,
            "status": st,
            "requestedDate": _fmt_date(resp.get("requestedDate", "")),
            "crs": crs,
            "summary": summary,
        },
        message="\n".join(lines),
    )
