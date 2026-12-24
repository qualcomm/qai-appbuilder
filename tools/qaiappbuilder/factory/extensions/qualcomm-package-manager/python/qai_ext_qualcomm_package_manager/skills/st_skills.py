# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: BLE001, PLR0911, PLR0912, PLR2004 - ported runtime: HTTP status codes and small limits read better inline; a skill turns any failure into an ok=False result; one branch per outcome; one exit per outcome
"""
skills/st_skills.py - Service Task lookups
==============================================

Covers:
  S01  list the CRs of an ST
  S02  CR details (batch)
  S03  the latest successful builds of an ST
  S04  download links of a build

Convention of every skill function
--------------------
- Input: the business arguments (ST number, CR numbers ...), optional `client` for test injection
- Returns: SkillResult(ok, data, message)
  - ok=True  -> data is the structured result, message is a summary for the model
  - ok=False -> data is None, message is an error explanation for the user
- Never raises: every QSCError is caught here and turned into ok=False

Why: the skill layer translates between the model and the API.
The model needs "did the call succeed and what is the result",
not an exception hierarchy to wrap in try/except.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..qsc_client import (
    QSCAuthError,
    QSCClient,
    QSCClientError,
    QSCError,
    QSCForbiddenError,
    QSCNotFoundError,
    QSCServerError,
    get_client,
)


# ------------------------------------------------------------------------------
# Common result container
# ------------------------------------------------------------------------------
@dataclass
class SkillResult:
    """
    The return type shared by every skill function.

    ok      : whether the call succeeded
    data    : structured data (on success) for the caller to process or format further
    message : summary text for the user / model (a summary on success, an explanation on failure)
    """

    ok: bool
    data: Any = field(default=None)
    message: str = field(default="")

    def __bool__(self) -> bool:
        return self.ok


def _short(build_id: str) -> str:
    """The last dotted part of a build ID (its build number), e.g. ``...PROD-1.9.31`` -> ``31``."""
    return build_id.rsplit(".", maxsplit=1)[-1]


def _err(msg: str) -> SkillResult:
    """Shortcut for a failed result."""
    return SkillResult(ok=False, message=msg)


def _fmt_date(iso: str) -> str:
    """Format an ISO 8601 string as a readable date; return it unchanged if it does not parse."""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        return iso


def _handle_qsc_error(e: QSCError, context: str = "") -> SkillResult:
    """Turn a QSCError into the error text the assistant reports.

    A server (5xx) or unexpected (4xx) answer is reported with QSC's own message and traceId,
    so the user sees what QSC really said and can quote the traceId to QSC support. The text
    tells the assistant not to guess a cause.
    """
    prefix = f"{context}: " if context else ""
    if isinstance(e, QSCAuthError):
        return _err(
            f"{prefix}The QSC API key is invalid or expired; save a new one with the Settings "
            f"button under the chat box."
        )
    if isinstance(e, QSCNotFoundError):
        return _err(f"{prefix}The resource does not exist; check the ST/SR/CR number.")
    said = e.server_text()
    if isinstance(e, QSCClientError):
        # A 400 that really means "no permission"
        body = e.body or ""
        if "not entitled" in body.lower():
            return _err(
                f"{prefix}This account cannot access the resource; check the ST number and your "
                f"access."
            )
        return _err(f"{prefix}Invalid request (HTTP {e.status_code}). {said}".rstrip())
    if isinstance(e, QSCServerError):
        return _err(
            f"{prefix}QSC answered HTTP {e.status_code} on every attempt. "
            f"{said or 'It gave no details.'} "
            "This is an error on QSC's side, not a wrong key or a wrong number. Report this "
            "text as it is. Do not guess a cause, and do not claim the CR/ST does not exist."
        )
    if isinstance(e, QSCForbiddenError):
        return _err(f"{prefix}QSC refused access (HTTP 403). {said}".rstrip())
    return _err(f"{prefix}The API request failed: {e}")


# ------------------------------------------------------------------------------
# S01 - list the CRs of an ST
# ------------------------------------------------------------------------------
def get_st_crs(
    st_id: int | str,
    page_size: int = 50,
    max_items: int = 200,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S01: list every CR on the given Service Task.

    Arguments:
        st_id     : Service Task ID
        page_size : rows per page (internal; rarely needs changing)
        max_items : maximum rows returned (keeps a huge ST from exhausting memory)
        client    : an injected client (tests); None uses the shared one

    Shape of the returned data:
        {
          "st_id": "<ST_ID>",
          "total": 12,
          "crs": [
            {
              "changeRequestId": "<CR_ID>",
              "title": "<CR_TITLE>",
              "status": "<STATUS>",
              "area": "<AREA>",
              "severity": "<SEVERITY>",
              "submitter": "<USER_ID>",
              "builds": ["<BUILD_ID_1>", "<BUILD_ID_2>"]  # the builds that contain this CR
            },
            ...
          ],
          "builds": {
            "<BUILD_ID>": ["<CR_ID_1>", "<CR_ID_2>", ...],  # the CR IDs each build contains
            ...
          }
        }

    Note: changeRequestDetails[] is per-build data from the API.
    A CR can appear in several builds (a non-adjacent diff includes the changes of every build in
    between).
    """
    c = client or get_client()
    sid = int(st_id)
    path = f"/chipSoftware/serviceRequests/{sid}/changeRequests"

    try:
        items = c.get_all_pages(path, page_size=page_size, max_items=max_items)
    except QSCError as e:
        return _handle_qsc_error(e, f"listing the CRs of ST {sid}")

    if not items:
        return SkillResult(
            ok=True,
            data={"st_id": sid, "total": 0, "crs": [], "builds": {}},
            message=f"ST {sid} has no CR at the moment.",
        )

    # -- Parse the per-build data: changeRequestDetails[] ---------------------------
    # Shape returned by the API:
    #   item = {
    #     "buildId": "<BUILD_ID>",
    #     "changeRequestDetails": [
    #       {"changeRequestId": "<CR_ID>", "title": "<CR_TITLE>", "status": "<STATUS>", ...},
    #       ...
    #     ]
    #   }
    # A CR can appear in several builds; merge and de-duplicate with dicts
    build_to_cr_ids: dict[str, list[int]] = {}  # build_id -> [cr_id, ...]
    cr_to_builds: dict[int, list[str]] = {}  # cr_id -> [build_id, ...]
    cr_map: dict[int, dict] = {}  # cr_id -> field dict (de-duplicated)

    for item in items:
        build_id = item.get("buildId") or item.get("productBuild", "")
        details = item.get("changeRequestDetails") or []

        if details:
            # With a changeRequestDetails layer: per-build data
            cr_ids_in_build: list[int] = []
            for cr in details:
                cid = int(cr.get("changeRequestId") or cr.get("id") or 0)
                if not cid:
                    continue
                cr_ids_in_build.append(cid)
                if cid not in cr_map:
                    cr_map[cid] = {
                        "changeRequestId": cid,
                        "title": cr.get("changeRequestTitle") or cr.get("title", ""),
                        "problemDescription": cr.get("problemDescription", ""),
                        "changeDescription": cr.get("changeDescription", ""),
                        "status": cr.get("status", ""),
                        "area": cr.get("subsystem") or cr.get("area", ""),
                        "severity": cr.get("severity", ""),
                        "submitter": cr.get("submitter") or cr.get("owner", ""),
                    }
                if build_id:
                    cr_to_builds.setdefault(cid, []).append(build_id)
            if build_id and cr_ids_in_build:
                build_to_cr_ids[build_id] = cr_ids_in_build
        else:
            # Without changeRequestDetails: the item itself is one CR
            cid = int(item.get("changeRequestId") or item.get("id") or 0)
            if not cid:
                continue
            if cid not in cr_map:
                cr_map[cid] = {
                    "changeRequestId": cid,
                    "title": item.get("changeRequestTitle") or item.get("title", ""),
                    "problemDescription": item.get("problemDescription", ""),
                    "changeDescription": item.get("changeDescription", ""),
                    "status": item.get("status", ""),
                    "area": item.get("subsystem") or item.get("area", ""),
                    "severity": item.get("severity", ""),
                    "submitter": item.get("submitter") or item.get("owner", ""),
                }
            if build_id:
                cr_to_builds.setdefault(cid, []).append(build_id)
                build_to_cr_ids.setdefault(build_id, []).append(cid)

    # Attach the build list to every CR
    crs = []
    for cid, cr in cr_map.items():
        cr["builds"] = cr_to_builds.get(cid, [])
        crs.append(cr)

    # Build the summary text
    # QSC's ST CR list carries no status field; count only the statuses actually returned.
    status_counts: dict[str, int] = {}
    for cr in crs:
        if cr["status"]:
            status_counts[cr["status"]] = status_counts.get(cr["status"], 0) + 1
    status_summary = (
        f" ({', '.join(f'{s} {n}' for s, n in status_counts.items())})"
        if status_counts
        else " (this list carries no CR status; use search_cr for fix status in a build)"
    )

    build_note = ""
    if build_to_cr_ids:
        build_note = f"\n\nPer build ({len(build_to_cr_ids)} build(s)):\n" + "\n".join(
            f"  - {bid.split('.')[-1] if '.' in bid else bid}: {len(cids)} CR(s)"
            for bid, cids in sorted(build_to_cr_ids.items())
        )

    message = (
        f"ST {sid} has {len(crs)} CR(s){status_summary}.\n"
        + "\n".join(
            f"  - CR {cr['changeRequestId']}: Title: {cr['title'] or '(not returned)'}"
            + (f"  Status: {cr['status']}" if cr["status"] else "")
            + (
                f"\n    Problem description: {cr['problemDescription']}"
                if cr["problemDescription"]
                else ""
            )
            + (
                f"\n    Change description: {cr['changeDescription']}"
                if cr["changeDescription"]
                else ""
            )
            + (
                f"  in build: {', '.join(b.split('.')[-1] for b in cr['builds'][:3])}"
                if cr["builds"]
                else ""
            )
            for cr in crs[:10]
        )
        + (
            f"\n  ... {len(crs) - 10} more; see data.crs for the full list."
            if len(crs) > 10
            else ""
        )
        + build_note
    )

    return SkillResult(
        ok=True,
        data={
            "st_id": sid,
            "total": len(crs),
            "crs": crs,
            "builds": build_to_cr_ids,  # build_id -> [cr_id, ...]
        },
        message=message,
    )


# ------------------------------------------------------------------------------
# S02 - CR details (batch)
# ------------------------------------------------------------------------------
def get_cr_details(
    cr_ids: list[int | str],
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S02: look up CR details in a batch.

    Arguments:
        cr_ids : list of CR numbers (at most 20)

    The documented fields are changeRequestId, area, subSystem, functionality,
    problemDescription and changeDescription. Other fields may also be returned.
    Only fields actually returned with a value are shown; optional omissions are
    not errors. Descriptions are never used as a substitute for a title.
    The returned CR IDs must match the requested IDs.
    """
    if not cr_ids:
        return _err("The CR list must not be empty.")
    if len(cr_ids) > 20:
        return _err(
            f"At most 20 CRs per lookup; {len(cr_ids)} were given. Split them into batches."
        )

    ids = [int(x) for x in cr_ids]
    c = client or get_client()

    try:
        # Per the documentation the body is a bare array, not {"changeRequests": [...]}
        resp = c.post(
            "/chipSoftware/changeRequests/details",
            body=ids,  # type: ignore[arg-type]
        )
    except QSCClientError as e:
        body = e.body or ""
        if "invalid input" in body.lower():
            return _err(
                f"CR lookup failed: CR {ids} may not belong to an ST/SR this account can access, "
                f"or the CR number does not exist."
            )
        return _handle_qsc_error(e, "looking up CR details")
    except QSCError as e:
        return _handle_qsc_error(e, "looking up CR details")

    # Recognise explicit result containers, including an empty crDetails array.
    if isinstance(resp, list):
        raw_crs = resp
    elif isinstance(resp, dict):
        raw_crs = next(
            (resp[key] for key in ("crDetails", "data", "changeRequests") if key in resp),
            [resp] if "changeRequestId" in resp or "id" in resp else None,
        )
    else:
        raw_crs = None
    if not isinstance(raw_crs, list):
        return _err("QSC returned an unexpected CR detail response.")
    if not raw_crs:
        return _err(f"No details were returned for CR {ids}.")

    labels = {
        "title": "Title",
        "area": "Area",
        "subSystem": "Subsystem",
        "functionality": "Functionality",
        "problemDescription": "Problem description",
        "changeDescription": "Change description",
        "problemScenario": "Problem scenario",
        "changeVerification": "Change verification",
        "caseNumber": "Related case numbers",
        "status": "Status",
        "severity": "Severity",
        "submitter": "Submitter",
        "estimatedDeliveryDate": "Expected delivery",
        "deliveredDate": "Delivered date",
    }
    aliases = {
        "title": ("changeRequestTitle", "title"),
        "subSystem": ("subSystem", "subsystem"),
        "submitter": ("submitter", "owner"),
    }
    crs = []
    seen = set()
    for item in raw_crs:
        if not isinstance(item, dict):
            return _err("QSC returned a malformed CR detail row.")
        raw_id = item.get("changeRequestId", item.get("id"))
        if isinstance(raw_id, bool) or not str(raw_id).isdigit():
            return _err("QSC returned a CR detail row without a valid CR ID.")
        try:
            cid = int(raw_id)
        except (TypeError, ValueError):
            return _err("QSC returned a CR detail row without a valid CR ID.")
        if cid not in ids or cid in seen:
            return _err("QSC returned unexpected or duplicate CR IDs; the result was not accepted.")
        seen.add(cid)
        cr = {"changeRequestId": cid}
        for key in labels:
            value = next(
                (
                    item[name]
                    for name in aliases.get(key, (key,))
                    if name in item and item[name] not in (None, "", [])
                ),
                None,
            )
            if value is not None:
                cr[key] = value
        crs.append(cr)

    missing = [cid for cid in dict.fromkeys(ids) if cid not in seen]
    lines = []
    for cr in crs:
        fields = [f"CR {cr['changeRequestId']}"]
        for key, label in labels.items():
            if key in cr:
                value = cr[key]
                text = ", ".join(str(v) for v in value) if isinstance(value, list) else str(value)
                fields.append(f"  {label}: {text}")
        lines.append("\n".join(fields))
    if missing:
        lines.append(f"QSC returned no detail rows for requested CR IDs: {missing}.")
    return SkillResult(
        ok=not missing,
        data={"crs": crs, "missing_cr_ids": missing},
        message="\n\n".join(lines),
    )


# ------------------------------------------------------------------------------
# S03 - the latest successful builds of an ST
# ------------------------------------------------------------------------------
def _latest_from_st_list(c: QSCClient, sid: int, err: QSCError) -> SkillResult | None:
    """Latest release of an ST from the ST list entry; None when it cannot be read."""
    try:
        resp = c.get(
            "/chipSoftware/serviceRequests",
            {"filter": f"serviceRequestId:{sid}", "pageSize": 1},
        )
    except QSCError:
        return None
    rows = resp.get("data") if isinstance(resp, dict) else None
    row = next((r for r in rows or [] if str(r.get("serviceRequestId")) == str(sid)), None)
    if not row:
        return None
    latest, total = row.get("latestRelease"), row.get("totalReleases")
    if not latest:
        return None
    return SkillResult(
        ok=True,
        data={
            "st_id": sid,
            "total_successful": total,
            "builds": [{"buildId": latest, "releaseDate": "", "status": "", "index": 0}],
            "source": "serviceRequests list entry",
            "releases_endpoint_error": str(err)[:200],
        },
        message=(
            f"ST {sid}: latest release {latest} (totalReleases: {total}).\n"
            f"[!] The ST's /releases list answered 404 ({str(err)[:120]}), so this comes from "
            "the ST list summary (latestRelease). Release dates and older builds are not "
            "available this way."
        ),
    )


def get_st_latest_build(
    st_id: int | str,
    count: int = 5,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S03: list the latest successful builds of an ST.

    Note: the QSC API returns only successful (Completed) builds; failed builds are not visible.
    This is a known API limit and the message says so explicitly.

    Arguments:
        st_id : Service Task ID
        count : how many recent builds to return (default 5)

    Shape of the returned data:
        {
          "st_id": "<ST_ID>",
          "total_successful": 11,
          "builds": [
            {
              "buildId": "<BUILD_ID>",
              "releaseDate": "2026-10-22 07:32 UTC",
              "status": "Completed",
              "index": 12
            },
            ...
          ],
          "api_limitation": "Failed builds are not in this list (QSC API limit)"
        }
    """
    c = client or get_client()
    sid = int(st_id)
    path = f"/chipSoftware/serviceRequests/{sid}/releases"

    try:
        resp = c.get(path, {"pageSize": count, "pageNumber": 0})
    except QSCNotFoundError as e:
        # QSC answers 404 on /releases for some STs (every master ST seen) although the ST
        # exists and its list entry carries latestRelease/totalReleases: use that summary.
        fallback = _latest_from_st_list(c, sid, e)
        if fallback is not None:
            return fallback
        return _handle_qsc_error(e, f"listing the builds of ST {sid}")
    except QSCError as e:
        return _handle_qsc_error(e, f"listing the builds of ST {sid}")

    total = resp.get("total", 0) if isinstance(resp, dict) else 0
    raw = (
        resp.get("data", []) if isinstance(resp, dict) else (resp if isinstance(resp, list) else [])
    )

    if not raw:
        return SkillResult(
            ok=True,
            data={
                "st_id": sid,
                "total_successful": 0,
                "builds": [],
                "api_limitation": "Failed builds are not in this list (QSC API limit)",
            },
            message=(
                f"ST {sid} has no successful build yet.\n"
                f"[!] Note: failed builds never appear in this list (QSC API limit)."
            ),
        )

    builds = []
    for item in raw:
        bid = item.get("buildId", "")
        # Take the build number from the end of the buildId (e.g. .12)
        try:
            index = int(bid.rsplit(".", 1)[-1])
        except Exception:
            index = 0
        builds.append(
            {
                "buildId": bid,
                "releaseDate": _fmt_date(item.get("releaseDate", "")),
                "status": item.get("status", ""),
                "index": index,
            }
        )

    latest = builds[0] if builds else None
    message = (
        f"ST {sid} has {total} successful build(s); the latest:\n"
        f"  Build ID: {latest['buildId']}\n"
        f"  Released: {latest['releaseDate']}\n"
        f"  Status: {latest['status']}\n"
    )
    if len(builds) > 1:
        message += "\nRecent builds:\n" + "\n".join(
            f"  {i + 1}. {b['buildId']}  ({b['releaseDate']})" for i, b in enumerate(builds)
        )
    message += "\n\n[!] Note: failed builds never appear in this list (QSC API limit)."

    return SkillResult(
        ok=True,
        data={
            "st_id": sid,
            "total_successful": total,
            "builds": builds,
            "api_limitation": "Failed builds are not in this list (QSC API limit)",
        },
        message=message,
    )


# ------------------------------------------------------------------------------
# S04 - download links of a build
# ------------------------------------------------------------------------------
def get_download_links(
    st_id: int | str,
    build_id: str | None = None,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S04: get the download links of the given build.

    Flow:
      1. if build_id is not given, use the latest successful build
      2. GET .../releases/{buildId}/distros  -> the distro list
      3. GET .../releases/{buildId}/distros/{distroId} -> the download URL

    Arguments:
        st_id    : Service Task ID
        build_id : build ID (optional; the latest when omitted)

    Shape of the returned data:
        {
          "st_id": "<ST_ID>",
          "build_id": "<BUILD_ID>",
          "distros": [
            {
              "distroId": "...",
              "distroName": "Snapdragon_Auto_GEN5...",
              "downloadUrls": {
                "full":  {"product": "https://...", "image": "https://..."},
                "diff":  {"product": "https://...", "image": "https://..."}
              }
            }
          ]
        }
    """
    c = client or get_client()
    sid = int(st_id)

    # Step 1: decide the build_id
    if not build_id:
        latest = get_st_latest_build(sid, count=1, client=c)
        if not latest.ok:
            return latest
        if not latest.data["builds"]:
            return _err(f"ST {sid} has no successful build, so there is no download link.")
        build_id = latest.data["builds"][0]["buildId"]

    # Step 2: get the distro list
    distros_path = f"/chipSoftware/serviceRequests/{sid}/releases/{build_id}/distros"
    try:
        distros_raw = c.get(distros_path)
    except QSCError as e:
        return _handle_qsc_error(e, f"listing the distros of {build_id}")

    if not distros_raw:
        return SkillResult(
            ok=True,
            data={"st_id": sid, "build_id": build_id, "distros": []},
            message=f"Build {build_id} has no downloadable package (the distro list is empty).",
        )

    # Step 3: get the download link of each distro
    # Per the documentation downloadType (Full/Diff) and downloadEntity (Product/Image) are required
    distros = []
    errors = []
    for d in distros_raw if isinstance(distros_raw, list) else [distros_raw]:
        did = d.get("distroId", "")
        dname = d.get("distroName", "")
        if not did:
            continue

        detail_path = f"/chipSoftware/serviceRequests/{sid}/releases/{build_id}/distros/{did}"
        downloads: dict = {}

        # Full/Product - the most common, always fetched
        try:
            detail = c.get(
                detail_path,
                {
                    "downloadType": "Full",
                    "downloadEntity": "Product",
                },
            )
            downloads["Full/Product"] = {
                "downloadUrl": detail.get("downloadUrl", ""),
                "aboutUrl": detail.get("aboutUrl", ""),
                "images": detail.get("images", []),
            }
        except QSCError as e:
            errors.append(f"{dname} [Full/Product]: {e}")

        distros.append(
            {
                "distroId": did,
                "distroName": dname,
                "downloads": downloads,
            }
        )

    if not distros and errors:
        return _err("Could not get the download links:\n" + "\n".join(errors))

    # Build the summary
    lines = [f"Packages of build {build_id}:\n"]
    for d in distros:
        lines.append(f"  - {d['distroName']}")
        for pkg_key, dl in d["downloads"].items():
            url = dl.get("downloadUrl", "")
            imgs = [im for im in (dl.get("images") or []) if im.get("downloadUrl")]
            if url:
                lines.append(f"     [{pkg_key}] {url[:100]}...")
            elif imgs:
                # An empty whole-package link is normal; the download goes through the per-image
                # links
                names = ", ".join(im.get("imageName", "?") for im in imgs[:4])
                etc = " ..." if len(imgs) > 4 else ""
                lines.append(
                    f"     [{pkg_key}] no whole-package link; per-image downloads ({len(imgs)}): "
                    f"{names}{etc}"
                )
            else:
                lines.append(f"     [{pkg_key}] download link not available")
        if not d["downloads"]:
            lines.append("     (could not get the download link)")

    if errors:
        lines.append(f"\n[!] Some lookups failed: {'; '.join(errors)}")

    return SkillResult(
        ok=True,
        data={"st_id": sid, "build_id": build_id, "distros": distros},
        message="\n".join(lines),
    )
