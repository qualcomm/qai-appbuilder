# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLC0415, PLR0911, PLR0912, PLR2004 - ported runtime: HTTP status codes and small limits read better inline; lazy imports break import cycles between the skill modules; one branch per outcome; one exit per outcome
"""
skills/cr_skills.py - Change Request async lookups
==================================================

Covers:
  S08  is a CR already in a build (POST /changeRequests/search, async)
  S09  CR differences between two builds (POST /changeRequests/delta, async)
  S10  known issues of a version (POST /knownIssues, async)

All three skills use a background worker polling every >= 30 s.
The qpm_query entry point forces search_cr to wait within one tool call and return
only its final result (or failure/timeout/stop), without model check_job polling.
Delta / knownIssues still return a job_id at once for later check_job lookups.

How the chat uses it
--------------------
  User: "compare the CRs of builds .9 and .12"
  -> the skill returns at once:
       "Submitted (job a3b2c1); it usually takes 1-3 minutes."
       the user can ask later "is that comparison done?"
  -> background polling
  -> check_job returns the result when it is ready

Measured
--------
  delta (two sample builds): about 30 s, returns the CR differences
  knownIssues: usually 1-3 minutes
  search: has answered 500 (it may need a special permission); a fallback is in place
"""

from __future__ import annotations

import time

from .. import log
from ..async_runner import (
    GLOBAL_DEADLINE_S,
    STATE_DONE,
    STATE_FAILED,
    get_job_result,
    get_job_status,
    poll_qsc_async,
    wait_for_job,
)
from ..config import ASYNC_MAX_WAIT, ASYNC_POLL_INTERVAL, SEARCH_STALL_S
from ..qsc_client import QSCClient, QSCError, QSCNotFoundError, get_client
from .st_skills import SkillResult, _err, _handle_qsc_error, _short


# ------------------------------------------------------------------------------
# Internals
# ------------------------------------------------------------------------------
def _format_cr_list(crs: list[dict], max_show: int = 20) -> str:
    """Format a CR list as readable text."""
    if not crs:
        return "  (no CR)"
    lines = []
    for cr in crs[:max_show]:
        cid = cr.get("changeRequestId") or cr.get("crNumber") or "?"
        if cr.get("crStatus"):  # S08 search result: show the status and the integrating build
            bld = cr.get("integratedSoftwareImageBuildId") or cr.get("softwareImageBuild") or ""
            lines.append(f"  CR {cid}  [{cr['crStatus']}]" + (f" -> {bld}" if bld else ""))
            continue
        area = cr.get("area") or cr.get("functionalArea") or ""
        sub = cr.get("subsystem") or cr.get("subSystem") or ""
        desc = (
            cr.get("problemDescription") or cr.get("changeDescription") or cr.get("title") or ""
        )[:60]
        location = f"  [{area}" + (f"/{sub}" if sub else "") + "]"
        lines.append(f"  CR {cid}{location}: {desc}")
    if len(crs) > max_show:
        lines.append(f"  ... {len(crs) - max_show} more; see data.result.data")
    return "\n".join(lines)


# ------------------------------------------------------------------------------
# S09 - CR differences between two builds (the most common)
# ------------------------------------------------------------------------------
def get_build_delta(
    old_build: str,
    new_build: str,
    item_type: str = "auto",
    wait: bool = False,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S09: compare which CRs were added / removed between two builds (async).

    Arguments:
        old_build  : the old build ID
        new_build  : the new build ID
        item_type  : "ProductBuild" (default) or "ImageBuild"
        wait       : True blocks until the result is ready (tests); False returns the job_id at once
        client     : an injected client (tests)

    Data returned at once:
        {
          "job_id": "a3b2c1",
          "description": "CR differences between builds .9 and .12",
          "state": "pending"
        }

    When done (get_job_result(job_id).data):
        {
          "requestId": "...",
          "result": {
            "total": 31,
            "data": [{"changeRequestId": ..., "area": ..., ...}, ...]
          }
        }
    """
    c = client or get_client()

    if not old_build or not new_build:
        return _err("Both the old and the new build ID are required.")

    description = f"CR differences between builds {_short(old_build)} -> {_short(new_build)}"

    def _submit():
        return c.post(
            "/chipSoftware/changeRequests/delta",
            body={
                "softwareItemType": item_type,
                "oldSoftwareItem": old_build,
                "newSoftwareItem": new_build,
            },
        )

    job_id = poll_qsc_async(
        client=c,
        submit_fn=_submit,
        status_path_fn=lambda rid: f"/chipSoftware/changeRequests/delta/{rid}/status",
        result_path_fn=lambda rid: f"/chipSoftware/changeRequests/delta/{rid}/results",
        description=description,
        poll_interval=ASYNC_POLL_INTERVAL,
        max_wait=ASYNC_MAX_WAIT,
        result_params={"pageSize": 500, "pageNumber": 0},
    )

    if wait:
        # Block and wait (tests / script mode)
        final = wait_for_job(job_id, timeout=ASYNC_MAX_WAIT + 30)
        if final is None:
            return _err(f"Timed out waiting (job_id: {job_id})")
        if not final.ok:
            return final
        # Format the result
        result_data = final.data.get("result", {})
        crs = result_data.get("data", [])
        total = result_data.get("total", len(crs))
        # Explain the non-adjacent diff semantics: comparing across several versions misses no
        # change
        diff_note = (
            f"\n\nNote: this result covers the changes of ALL builds between {old_build} and "
            f"{new_build}, "
            f"so nothing is missed even when several intermediate versions are skipped."
        )
        return SkillResult(
            ok=True,
            data=final.data,
            message=(
                f"Build comparison finished: {old_build} -> {new_build}\n"
                f"{total} CR difference(s):\n"
                + _format_cr_list(crs)
                + (
                    f"\n[truncated] {result_data.get('truncation_reason')}"
                    if result_data.get("truncated")
                    else ""
                )
                + diff_note
            ),
        )

    # Non-blocking: return the job_id at once
    return SkillResult(
        ok=True,
        data={
            "job_id": job_id,
            "description": description,
            "state": "pending",
        },
        message=(
            f"The build comparison was submitted (job ID: {job_id}).\n"
            f"Range: {old_build} -> {new_build}\n"
            f"It usually takes 1-3 minutes; query the result later with job_id '{job_id}'.\n"
            f"Example: check the state of job {job_id}"
        ),
    )


# ------------------------------------------------------------------------------
# S10 - known issues of a version
# ------------------------------------------------------------------------------
def get_known_issues(
    software_product_name: str,
    release_tag: str,
    fix_status: str | None = None,
    wait: bool = False,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    S10: list the known issues of a build version (async).

    Arguments:
        software_product_name : the software product name
        release_tag           : the release tag
        fix_status            : filter by fix status ("Fixed"/"Not Fixed"/"Upon Request" ...); None
                                = no filter
        wait                  : True blocks until done (tests)

    Shape of data.result.data when done:
        [
          {
            "changeRequestId": 98765,
            "title": "BT Audio glitch",
            "fixStatus": "Not Fixed",
            "functionalArea": "Bluetooth",
            "problemDescription": "...",
            "isCrash": false
          }
        ]
    """
    c = client or get_client()

    if not software_product_name or not release_tag:
        return _err("Both softwareProductName and releaseTag are required.")

    tag = release_tag.split("-")[1] if "-" in release_tag else release_tag
    description = f"Known issues: {software_product_name} / {tag}"

    def _submit():
        return c.post(
            "/chipSoftware/knownIssues",
            body={
                "softwareProductName": software_product_name,
                "releaseTag": release_tag,
            },
        )

    # Result parameters: fixStatus filtering is supported
    result_params: dict = {"pageSize": 500, "pageNumber": 0}
    if fix_status:
        result_params["fixStatus"] = fix_status

    job_id = poll_qsc_async(
        client=c,
        submit_fn=_submit,
        status_path_fn=lambda rid: f"/chipSoftware/knownIssues/{rid}/status",
        result_path_fn=lambda rid: f"/chipSoftware/knownIssues/{rid}/results",
        description=description,
        poll_interval=ASYNC_POLL_INTERVAL,
        max_wait=ASYNC_MAX_WAIT,
        result_params=result_params,
    )

    if wait:
        final = wait_for_job(job_id, timeout=ASYNC_MAX_WAIT + 30)
        if final is None:
            return _err(f"Timed out waiting (job_id: {job_id})")
        if not final.ok:
            return final
        result_data = final.data.get("result", {})
        issues = result_data.get("data", [])
        total = result_data.get("total", len(issues))

        # Count by fixStatus
        status_counts: dict[str, int] = {}
        for issue in issues:
            fs = issue.get("fixStatus", "Unknown")
            status_counts[fs] = status_counts.get(fs, 0) + 1
        status_summary = "  ".join(f"{s}:{n}" for s, n in status_counts.items())

        return SkillResult(
            ok=True,
            data=final.data,
            message=(
                f"Known-issues lookup finished: {software_product_name}\n"
                f"{total} known issue(s) ({status_summary}):\n"
                + _format_cr_list(issues)
                + (
                    f"\n[truncated] {result_data.get('truncation_reason')}"
                    if result_data.get("truncated")
                    else ""
                )
            ),
        )

    return SkillResult(
        ok=True,
        data={
            "job_id": job_id,
            "description": description,
            "state": "pending",
        },
        message=(
            f"The known-issues lookup was submitted (job ID: {job_id}).\n"
            f"Version: {release_tag}\n"
            f"It usually takes 1-5 minutes; query the result later with job_id '{job_id}'."
        ),
    )


# ------------------------------------------------------------------------------
# S08 - is a CR in a build (search; permission-limited)
# ------------------------------------------------------------------------------
SEARCH_MAX_WAIT_S = GLOBAL_DEADLINE_S  # search-only budget; delta/knownIssues remain 600 s

# The four CR inclusion verdicts
_CR_STATUS_FIXED = "Fixed"  # the fix is already in the target build
_CR_STATUS_NOT_FIXED = "Not Fixed"  # not included; it may be requested
_CR_STATUS_NOT_APPLICABLE = "NotApplicable"  # the CR is unrelated to this image / platform
_CR_STATUS_QUEUED = "Queued"  # Qualcomm's system has no result yet; check again later
_CR_STATUS_UPON_REQUEST = "Upon Request"  # not in the build, but may be requested
_CR_STATUS_DEFECT_FOUND = "DefectFound"  # a defect is known; needs a human review

# The recommended action for each verdict
_CR_STATUS_ACTIONS = {
    _CR_STATUS_FIXED: "No request is needed: the fix is already in the target build.",
    _CR_STATUS_NOT_FIXED: "A patch may be requested: the fix is not in the target build.",
    _CR_STATUS_NOT_APPLICABLE: (
        "Reject the request: this CR is unrelated to every image of the target build "
        "(confirm first if it conflicts with a human judgment)."
    ),
    _CR_STATUS_QUEUED: (
        "Qualcomm's system has no result yet; check again later. "
        "Without a clear verdict an existing judgment is not overwritten."
    ),
    _CR_STATUS_UPON_REQUEST: (
        "A patch may be requested: the fix is not in the target build (treated like Not Fixed)."
    ),
    _CR_STATUS_DEFECT_FOUND: "A defect is known for this CR; review it by hand before requesting.",
}


def cr_search_status(cr: dict) -> str:
    """One verdict for display, ledger and write checks; absent evidence is Unknown."""
    status = cr.get("crStatus") or cr.get("status")
    if status is None or status == "":
        included = cr.get("isIncluded")
        return ("Fixed" if included else "Not Fixed") if type(included) is bool else "Unknown"
    if status in ("Included", "included"):
        return "Fixed"
    if status in ("NotIncluded", "not_included"):
        return "Not Fixed"
    return status if isinstance(status, str) else "Unknown"


_KNOWN_CR_STATUSES = frozenset(
    {"Fixed", "Not Fixed", "Upon Request", "Queued", "NotApplicable", "DefectFound"}
)


def aggregate_cr_search_statuses(rows: list[dict]) -> dict[int, str]:
    """Aggregate image evidence per CR, independent of row order, fail closed.

    QSC returns one row per image. ``NotApplicable`` says "this CR does not concern THIS
    image"; it says nothing about the other images, so it is not compared with them: the CR
    is judged on the images it applies to, and is ``NotApplicable`` only when every image
    says so. Unknown values and ``Queued`` still win over everything (fail closed).
    """
    grouped: dict[int, list[str]] = {}
    for row in rows:
        cid = row.get("changeRequestId") or row.get("crNumber")
        if str(cid).isdigit():
            grouped.setdefault(int(cid), []).append(cr_search_status(row))
    result = {}
    for cid, statuses in grouped.items():
        if any(s not in _KNOWN_CR_STATUSES for s in statuses):
            result[cid] = "Unknown"
        elif "Queued" in statuses:
            result[cid] = "Queued"
        else:
            applicable = [s for s in statuses if s != "NotApplicable"]
            if not applicable:
                result[cid] = "NotApplicable"
            elif "DefectFound" in applicable:
                result[cid] = "DefectFound"
            elif "Upon Request" in applicable:
                result[cid] = "Upon Request"
            else:
                result[cid] = (
                    "Fixed" if all(s == "Fixed" for s in applicable) else "Not Fixed"
                )
    return result


def unrecognised_cr_statuses(rows: list[dict]) -> dict[int, list[str]]:
    """The raw status values we do not know, per CR (a row with no status shows as ``<none>``).

    A CR holding such a value is held back as ``Unknown``; without the raw value nobody can
    tell which value did it, or that QSC may simply have added a new one.
    """
    found: dict[int, list[str]] = {}
    for row in rows:
        cid = row.get("changeRequestId") or row.get("crNumber")
        if not str(cid).isdigit():
            continue
        status = cr_search_status(row)
        if status in _KNOWN_CR_STATUSES:
            continue
        raw = "<none>" if status == "Unknown" else status
        values = found.setdefault(int(cid), [])
        if raw not in values:
            values.append(raw)
    return found


def unrecognised_text(values: list[str]) -> str:
    shown = ", ".join(repr(v) for v in values)
    known = ", ".join(sorted(_KNOWN_CR_STATUSES))
    return (
        f"unrecognised crStatus {shown} (known: {known}); "
        "QSC may have added a value - report it. The CR is held back until it is understood."
    )


#: Row keys that name the image a row is about (first one present wins).
_IMAGE_KEYS = ("softwareImageBuild", "imageBuildId", "imageName", "softwareImage", "buildId")
_IMAGE_NOTE_MAX = 12  # images listed per CR before "(+N more)"


def image_verdict_notes(rows: list[dict]) -> dict[int, str]:
    """For each CR whose image rows do NOT all agree, a short ``image=status`` list.

    The overall verdict hides which image says what, and a person deciding whether to
    request a fix needs exactly that (e.g. ``Not Fixed`` on LE.VM, ``NotApplicable`` on
    CAMERA). CRs whose rows all agree get no note.
    """
    per_cr: dict[int, list[tuple[str, str]]] = {}
    for row in rows:
        cid = row.get("changeRequestId") or row.get("crNumber")
        if not str(cid).isdigit():
            continue
        image = next((str(row[k]) for k in _IMAGE_KEYS if row.get(k)), "?")
        per_cr.setdefault(int(cid), []).append((image, cr_search_status(row)))
    notes: dict[int, str] = {}
    for cid, pairs in per_cr.items():
        if len({status for _, status in pairs}) < 2:
            continue
        shown = "; ".join(f"{image}={status}" for image, status in pairs[:_IMAGE_NOTE_MAX])
        extra = len(pairs) - _IMAGE_NOTE_MAX
        notes[cid] = shown + (f" (+{extra} more)" if extra > 0 else "")
    return notes


def _search_ledger_batch(result_data: dict, build_id: str) -> list[dict]:
    """Never persist definitive verdicts from an incomplete image collection."""
    rows = result_data.get("changeRequests") or result_data.get("data") or []
    statuses = aggregate_cr_search_statuses(rows)
    incomplete = result_data.get("truncated") or result_data.get("incomplete")
    return [
        {"cr_id": cid, "build_id": build_id, "status": "Unknown" if incomplete else status}
        for cid, status in statuses.items()
        if build_id
    ]


def _interpret_cr_search_result(result_data: dict) -> str:
    """
    Turn a cr-search result into the four-verdict conclusion text.

    Shape of result_data (as the API returns it):
        {
          "changeRequests": [
            {
              "changeRequestId": 12345,
              "status": "Fixed" | "Not Fixed" | "NotApplicable" | "Queued" | ...,
              "buildId": "...",
              "isIncluded": true | false
            }
          ]
        }
    """
    crs = result_data.get("changeRequests") or result_data.get("data") or []
    if not crs:
        return "  (no result)"

    lines = []
    image_notes = image_verdict_notes(crs)
    odd_values = unrecognised_cr_statuses(crs)
    for cid, verdict in aggregate_cr_search_statuses(crs).items():
        status = (
            "Unknown" if result_data.get("truncated") or result_data.get("incomplete") else verdict
        )

        action = _CR_STATUS_ACTIONS.get(status, f"Status: {status}; please confirm by hand.")
        icon = {
            _CR_STATUS_FIXED: "[fixed]",
            _CR_STATUS_NOT_FIXED: "[not fixed]",
            _CR_STATUS_NOT_APPLICABLE: "[n/a]",
            _CR_STATUS_QUEUED: "[queued]",
            _CR_STATUS_UPON_REQUEST: "[upon request]",
            _CR_STATUS_DEFECT_FOUND: "[defect]",
        }.get(status, "[?]")
        lines.append(f"  {icon} CR {cid} [{status}] -> {action}")
        if cid in image_notes:
            lines.append(f"      per image: {image_notes[cid]}")
        if cid in odd_values:
            lines.append(f"      {unrecognised_text(odd_values[cid])}")

    return "\n".join(lines)


def search_cr_in_build(
    cr_ids: list[int | str],
    build_id: str,
    wait: bool = False,
    client: QSCClient | None = None,
    item_type: str = "auto",
) -> SkillResult:
    """
    S08: check whether the given CRs are already merged into a build version (async).

    Note: this endpoint has answered 500 (it may need a special permission or SP configuration).
    A fallback is in place: a failed submission returns a clear message instead of crashing.

    When done it gives one of four verdicts:
      - Fixed         -> no request needed
      - Not Fixed     -> a patch may be requested
      - NotApplicable -> reject (unrelated to the platform)
      - Queued        -> check again later; an existing judgment is not overwritten
      - Upon Request  -> not in the build, may be requested (same as Not Fixed)
      - DefectFound   -> needs a human review

    Arguments:
        cr_ids   : list of CR numbers (at most 20)
        build_id : the target build ID
        wait     : the extension tool forces True; scripts may opt into background mode
                   (one job, cooperative 1800 s budget).
                   With wait the batch gets SEARCH_STALL_S (180 s). If QSC still says Pending,
                   each CR is looked up on its own (in parallel, same budget); CRs still Pending
                   then are reported as Stuck with their requestId. About 6-7 minutes at worst.

    Shape of data.result when done:
        {
          "changeRequests": [
            {
              "changeRequestId": 12345,
              "status": "Fixed" | "Not Fixed" | "NotApplicable" | "Queued",
              "buildId": "..."
            }
          ]
        }
    """
    c = client or get_client()

    if not cr_ids:
        return _err("The CR list must not be empty.")
    if len(cr_ids) > 20:
        return _err(
            f"At most 20 CRs per lookup; {len(cr_ids)} were given. Split them into batches."
        )
    if not build_id:
        return _err("The target build ID (build_id) is required.")
    item_type = item_type or "auto"
    if item_type not in ("auto", "ProductBuild", "ImageBuild"):
        return _err(f"item_type must be auto, ProductBuild or ImageBuild, got {item_type!r}.")

    ids = [int(x) for x in cr_ids]
    description = f"Is each of {len(ids)} CR(s) in build {_short(build_id)} (item_type={item_type})"

    if wait:
        return _search_and_wait(c, ids, build_id, description, item_type)

    job_id = _start_search(
        c, ids, build_id, description, max_wait=SEARCH_MAX_WAIT_S, item_type=item_type
    )

    return SkillResult(
        ok=True,
        data={
            "job_id": job_id,
            "description": description,
            "state": "pending",
        },
        message=(
            f"The CR search was submitted (job ID: {job_id}).\n"
            f"Checking whether CR {ids} are in build {build_id}\n"
            f"[!] Note: this endpoint may need a special permission; if it fails, check the job "
            f"state."
        ),
    )


def _start_search(
    c: QSCClient,
    ids: list[int],
    build_id: str,
    description: str,
    *,
    max_wait: float,
    item_type: str = "auto",
) -> str:
    """Submit one cr search job and poll it in the background; returns the job id."""

    def _post(kind: str):
        return c.post(
            "/chipSoftware/changeRequests/search",
            body={"softwareItemType": kind, "softwareItem": build_id, "changeRequestIds": ids},
        )

    def _submit():
        # auto: a product build is tried first, a 404 then means "maybe an image build".
        kinds = ["ProductBuild", "ImageBuild"] if item_type == "auto" else [item_type]
        last: QSCNotFoundError | None = None
        for kind in kinds:
            try:
                return _post(kind)
            except QSCNotFoundError as e:
                last = e
                log.info("cr search 404 for %r as %s", build_id, kind)
        assert last is not None
        # The search path itself exists; a 404 means QSC has no such item of that type.
        tried = " and ".join(kinds)
        raise QSCNotFoundError(
            f"HTTP 404 for {build_id!r} as {tried}: QSC does not know this build under "
            f"{'those types' if len(kinds) > 1 else 'that type'}. Check the build string"
            f"{'' if len(kinds) > 1 else ', or retry with the other item_type'}. "
            f"Detail: {str(last)[:240]}",
            status_code=last.status_code,
            body=last.body,
        ) from last

    return poll_qsc_async(
        client=c,
        submit_fn=_submit,
        status_path_fn=lambda rid: f"/chipSoftware/changeRequests/search/{rid}",
        result_path_fn=lambda rid: f"/chipSoftware/changeRequests/search/{rid}",
        description=description,
        kind="search_cr",
        build_id=build_id,
        poll_interval=max(30, ASYNC_POLL_INTERVAL),
        max_wait=max_wait,
    )


def _stalled_request_id(result: SkillResult | None) -> str | None:
    """The requestId ("" if unknown) of a search that never finished; None for other outcomes."""
    if result is None:
        return ""
    data = getattr(result, "data", None)
    data = data if isinstance(data, dict) else {}
    # Only a job QSC itself kept answering as not-finished counts as stuck; one whose polls
    # all failed until the deadline is a failure and keeps its own message.
    if not result.ok and data.get("timed_out") and data.get("last_status"):
        return str(data.get("request_id") or "")
    return None


def _write_search_ledger(result_data: dict, build_id: str, job_id: str) -> None:
    try:
        from .. import ledger as _ledger

        batch = _search_ledger_batch(result_data, build_id)
        if batch:
            _ledger.upsert_batch(batch, source="search_cr_in_build", job_id=job_id)
    except Exception as exc:  # noqa: BLE001 - a ledger write failure must not affect the main flow
        log.warning("ledger write failed: %s", type(exc).__name__)


def _stuck_line(cid: int, request_id: str) -> str:
    rid = f"requestId {request_id}; " if request_id else ""
    return (
        f"  [stuck] CR {cid} [Stuck] -> QSC did not finish this lookup (still Pending after "
        f"{SEARCH_STALL_S} s); {rid}check it on the QPM web page or retry later. "
        "Report it as stuck: it is neither Fixed nor Not Fixed."
    )


_DEFINITE_VERDICTS = frozenset(
    {"Fixed", "Not Fixed", "Upon Request", "NotApplicable", "DefectFound"}
)


def _previous_verdicts(build_id: str, ids: list[int]) -> dict[int, dict]:
    """What the ledger remembers for these CRs on this build, read BEFORE it is overwritten."""
    try:
        from .. import ledger as _ledger

        rows = _ledger.query_judgments(cr_ids=list(ids), build_id=build_id)
    except Exception as exc:  # noqa: BLE001 - the ledger is a convenience, never a reason to fail
        log.warning("ledger read failed: %s", type(exc).__name__)
        return {}
    return {int(r["cr_id"]): r for r in rows}


def verdict_drift_notes(
    previous: dict[int, dict], verdicts: dict[int, str], no_row_ids: list[int]
) -> dict[int, str]:
    """CRs whose answer for the SAME build differs from the one QSC gave before.

    QSC has answered the same CR on the same build differently over time (a verdict that became
    0 rows and then came back); Fixed versus Not Fixed decides whether a request is made, so a
    change is shown instead of silently replacing the old answer.
    """
    notes: dict[int, str] = {}
    for cid, now in verdicts.items():
        prev = previous.get(cid)
        if not prev or prev.get("status") not in _DEFINITE_VERDICTS:
            continue
        if now not in ("Unknown", prev["status"]):
            notes[cid] = f"was {prev['status']} when read on {prev['queried_at_iso']}, now {now}"
    for cid in no_row_ids:
        prev = previous.get(cid)
        if prev and prev.get("status") in _DEFINITE_VERDICTS:
            notes[cid] = (
                f"QSC answered {prev['status']} on {prev['queried_at_iso']}, but returns no row now"
            )
    return notes


def _drift_lines(notes: dict[int, str]) -> list[str]:
    return [
        f"  [changed] CR {cid} -> {note}. Same build, different answer: QSC has done this "
        "(cache or index lag); ask again in a few minutes before acting on either answer."
        for cid, note in notes.items()
    ]


def _result_rows(result_data: dict) -> list[dict]:
    return result_data.get("changeRequests") or result_data.get("data") or []


def _returned_cr_ids(rows: list[dict]) -> set[int]:
    found: set[int] = set()
    for row in rows:
        cid = row.get("changeRequestId") or row.get("crNumber")
        if str(cid).isdigit():
            found.add(int(cid))
    return found


def _no_result_line(cid: int) -> str:
    return (
        f"  [no result] CR {cid} -> QSC returned no row for this CR, also when asked about "
        "it on its own. This is NOT a verdict and NOT Not Fixed: the CR may not exist, may "
        "not apply to any image of this build, or QSC may have no data for it. Check it by "
        "hand (QPM web page)."
    )


def _search_each(
    c: QSCClient, ids: list[int], build_id: str, item_type: str
) -> tuple[list[dict], list[int], dict[int, str], dict[int, str]]:
    """Look every CR up on its own (one job each, polled in parallel).

    Returns (rows, incomplete ids, stuck {id: requestId}, failed {id: message}).
    """
    jobs = {
        cid: _start_search(
            c, [cid], build_id, f"Is CR {cid} in build {_short(build_id)} (item_type={item_type})",
            max_wait=SEARCH_STALL_S,
            item_type=item_type,
        )
        for cid in ids
    }
    rows: list[dict] = []
    incomplete: list[int] = []
    stuck: dict[int, str] = {}
    failed: dict[int, str] = {}
    for cid, jid in jobs.items():
        single = wait_for_job(jid, timeout=SEARCH_STALL_S + 30)
        if single is not None and single.ok:
            data = single.data.get("result", {})
            if data.get("truncated") or data.get("incomplete"):
                incomplete.append(cid)
            else:
                rows.extend(_result_rows(data))
            continue
        rid = _stalled_request_id(single)
        if rid is not None:
            stuck[cid] = rid
        else:
            failed[cid] = single.message if single is not None else "no result"
    return rows, incomplete, stuck, failed


def _unanswered_lines(
    ids: list[int],
    rows: list[dict],
    incomplete: list[int],
    stuck: dict[int, str],
    failed: dict[int, str],
) -> list[str]:
    """One line for every CR of ``ids`` that has no verdict in ``rows`` and why."""
    lines = [_stuck_line(cid, rid) for cid, rid in stuck.items()]
    lines += [
        f"  [?] CR {cid} [Unknown] -> the result came back incomplete; check it by hand."
        for cid in incomplete
    ]
    lines += [f"  [error] CR {cid} -> lookup failed: {msg}" for cid, msg in failed.items()]
    explained = {*stuck, *incomplete, *failed}
    answered = _returned_cr_ids(rows)
    lines += [
        _no_result_line(cid) for cid in dict.fromkeys(ids) if cid not in answered | explained
    ]
    return lines


def _complete_missing(
    c: QSCClient, ids: list[int], build_id: str, item_type: str, result_data: dict
) -> tuple[dict, list[str], list[int]]:
    """A search that said Complete may still have left CRs out (seen on QSC, 2026-12-14:
    11 of 16 CRs missing, all returned a minute later). Ask for the missing ones on their
    own; whatever still has no row is named, never silently dropped.

    Returns (result_data with the recovered rows added, extra message lines, missing ids).
    """
    rows = list(_result_rows(result_data))
    answered = _returned_cr_ids(rows)
    missing = [cid for cid in dict.fromkeys(ids) if cid not in answered]
    if not missing:
        return result_data, [], []
    log.warning("cr search said Complete but returned no row for %d of %d CRs; re-asking",
                len(missing), len(ids))
    extra, incomplete, stuck, failed = _search_each(c, missing, build_id, item_type)
    recovered = sorted(_returned_cr_ids(extra))
    merged = {k: v for k, v in result_data.items() if k != "changeRequests"}
    merged["data"] = rows + extra
    lines = _unanswered_lines(missing, extra, incomplete, stuck, failed)
    if recovered:
        lines.append(
            f"Note: QSC's first answer was Complete but left out {len(missing)} of the "
            f"{len(set(ids))} CRs; {len(recovered)} of them ({recovered}) came back when asked "
            "for on their own."
        )
    return merged, lines, missing


def _search_and_wait(
    c: QSCClient,
    ids: list[int],
    build_id: str,
    description: str,
    item_type: str = "auto",
) -> SkillResult:
    """Look the batch up; if QSC leaves it Pending, look each CR up on its own.

    Some CR x build pairs never leave Pending on QSC, and one of them keeps its whole batch
    Pending. So the batch gets SEARCH_STALL_S; if it is still Pending then, every CR is
    submitted separately (polled in parallel) with the same budget. CRs that finish get their
    normal verdict (and ledger entry); the ones still Pending are reported as Stuck with their
    requestId and are never written to the ledger.
    """
    job_id = _start_search(
        c, ids, build_id, description, max_wait=SEARCH_STALL_S, item_type=item_type
    )
    final = wait_for_job(job_id, timeout=SEARCH_STALL_S + 30)
    if final is not None and final.ok:
        result_data = final.data.get("result", {})
        previous = _previous_verdicts(build_id, ids)  # before the ledger is overwritten
        result_data, tail, missing = _complete_missing(
            c, ids, build_id, item_type, result_data
        )
        rows = _result_rows(result_data)
        answered = _returned_cr_ids(rows)
        drift = verdict_drift_notes(
            previous,
            aggregate_cr_search_statuses(rows),
            [cid for cid in dict.fromkeys(ids) if cid not in answered],
        )
        tail = [*tail, *_drift_lines(drift)]
        data = (
            {**final.data, "result": result_data, "drift": drift}
            if missing or drift
            else final.data
        )
        _write_search_ledger(result_data, build_id, job_id)
        body = _interpret_cr_search_result(result_data) if rows else ""
        return SkillResult(
            ok=True,
            data=data,
            message=(
                f"CR inclusion check finished (target build: {build_id}, read "
                f"{time.strftime('%Y-%m-%d %H:%M')}):\n"
                + "\n".join(part for part in [body, *tail] if part)
            )
            + (
                f"\n[truncated] {result_data.get('truncation_reason')}"
                if result_data.get("truncated")
                else ""
            ),
        )

    stalled = _stalled_request_id(final)
    if stalled is None:
        return final  # a real failure (submit error, Failed state, unload): report it as is
    if len(ids) == 1:
        return SkillResult(
            ok=False,
            data={"stuck": {ids[0]: stalled}},
            message=(
                f"CR inclusion check did not finish (target build: {build_id}):\n"
                + _stuck_line(ids[0], stalled)
            ),
        )

    # The batch is stuck: one CR per job, all polled in parallel.
    log.warning(
        "cr search batch of %d stuck in Pending after %ss; looking each CR up on its own",
        len(ids),
        SEARCH_STALL_S,
    )
    rows, incomplete, stuck, failed = _search_each(c, ids, build_id, item_type)

    merged = {"data": rows}
    previous = _previous_verdicts(build_id, ids)  # before the ledger is overwritten
    answered = _returned_cr_ids(rows)
    drift = verdict_drift_notes(
        previous,
        aggregate_cr_search_statuses(rows),
        [
            cid
            for cid in dict.fromkeys(ids)
            if cid not in answered and cid not in {*stuck, *incomplete, *failed}
        ],
    )
    if rows:
        _write_search_ledger(merged, build_id, job_id)
    lines = [
        f"CR inclusion check finished (target build: {build_id}, read "
        f"{time.strftime('%Y-%m-%d %H:%M')}):"
    ]
    if rows:
        lines.append(_interpret_cr_search_result(merged))
    lines += _unanswered_lines(ids, rows, incomplete, stuck, failed)
    lines += _drift_lines(drift)
    lines.append(
        f"Note: QSC left the whole batch Pending for {SEARCH_STALL_S} s, so each CR was looked "
        "up on its own."
    )
    return SkillResult(
        ok=bool(rows),
        data={
            "result": merged,
            "stuck": stuck,
            "failed": failed,
            "incomplete": incomplete,
            "drift": drift,
        },
        message="\n".join(lines),
    )


# ------------------------------------------------------------------------------
# Job state lookup (called from the chat)
# ------------------------------------------------------------------------------
def check_async_job(job_id: str) -> SkillResult:
    """
    Read the current state of an async job and, when it is done, return the formatted result.

    The chat's single entry point: called when the user asks "is that comparison done?".

    Arguments:
        job_id : the job ID returned when it was submitted

    Returns:
        - running:   ok=True, message states the progress
        - done:      ok=True, data holds the full result, message is a summary
        - failed:    ok=False, message gives the reason
        - not found: ok=False
    """
    status = get_job_status(job_id)
    if status is None:
        return _err(
            f"Job {job_id} was not found. It may have expired (kept for 1 hour) or the ID is wrong."
        )

    state = status["state"]
    elapsed = status["elapsed_s"]
    desc = status["description"]
    job_kind = status.get("kind", "")
    job_build_id = status.get("build_id", "")

    if state == STATE_DONE:
        result = get_job_result(job_id)
        if result is None:
            return _err(f"Job {job_id} finished but its result is empty; submit it again.")

        if not result.ok:
            return SkillResult(
                ok=False,
                message=f"Job {job_id} ({desc}) failed: {result.message}",
            )

        # Format by the kind of result
        raw = result.data.get("result", {})
        crs = raw.get("data", [])
        total = raw.get("total", len(crs))

        # -- A finished search job is written to the ledger (identified by its kind) -----
        if job_kind == "search_cr":
            try:
                from .. import ledger as _ledger

                # Aggregate all image rows against the requested target, not integrating builds.
                batch = _search_ledger_batch(raw, job_build_id)
                if batch:
                    _ledger.upsert_batch(batch, source="check_async_job", job_id=job_id)
            except Exception as exc:  # noqa: BLE001 - a ledger write failure must not affect the main flow
                log.warning("ledger write failed: %s", type(exc).__name__)

        return SkillResult(
            ok=True,
            data=result.data,
            message=(
                f"Job {job_id} finished (took {elapsed}s): {desc}\n"
                f"{total} result(s):\n"
                + (
                    _interpret_cr_search_result(raw)
                    if job_kind == "search_cr"
                    else _format_cr_list(crs)
                )
                + (f"\n[truncated] {raw.get('truncation_reason')}" if raw.get("truncated") else "")
            ),
        )

    if state == STATE_FAILED:
        return SkillResult(
            ok=False,
            message=(
                f"Job {job_id} ({desc}) failed (after {elapsed}s):\n"
                f"{status.get('error', 'unknown error')}"
            ),
        )

    # PENDING / RUNNING
    poll_count = status.get("poll_count", 0)
    return SkillResult(
        ok=True,
        data={"job_id": job_id, "state": state, "elapsed_s": elapsed},
        message=(
            f"Job {job_id} is still running (waited {elapsed}s, polled {poll_count} time(s)):\n"
            f"  {desc}\n"
            f"Check again later; it usually takes 1-3 minutes."
        ),
    )


# ------------------------------------------------------------------------------
# S-NEW - can the diff be downloaded (diffStatus)
# ------------------------------------------------------------------------------
# The four diffStatus values
_DIFF_AVAILABLE = "SP_BUILD_DIFF_AVAILABLE"  # downloadable
_DIFF_FAILED = "SP_BUILD_DIFF_FAILED"  # generation failed; check again later
_DIFF_IN_PROGRESS = "IN_PROGRESS"  # being generated
_DIFF_NOT_AVAILABLE = "NOT_AVAILABLE"  # not generated


def get_diff_status(
    base_build: str,
    target_build: str,
    distro_names: list[str] | None = None,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    Tell whether the diff package between two builds can be downloaded.

    Legacy diffStatus endpoint/fields: absent from the current Usage Guide and
    pending verification; this port does not claim official API support.

    A required check before downloading: Qualcomm generates diff packages asynchronously,
    and only SP_BUILD_DIFF_AVAILABLE means it can be downloaded.

    The request and the reply are asymmetric:
      the request's softwareDistroList is an array of strings ["MPSS", "WLAN"]
      the reply's softwareDistroList is an array of objects [{"distroName": "MPSS", "status":
      "..."}]

    Arguments:
        base_build   : the customer's current baseline (the old build)
        target_build : the build Qualcomm newly released (the new build)
        distro_names : the distro names to check (e.g. ["MPSS", "WLAN"]);
                       None = unspecified (the API returns all)

    Shape of the returned data:
        {
          "base_build":   "<BASE_BUILD>",
          "target_build": "<TARGET_BUILD>",
          "distros": [
            {
              "distroName": "MPSS",
              "status":     "SP_BUILD_DIFF_AVAILABLE",  # one of the four states
              "available":  True
            }
          ],
          "all_available": True   # True when every distro is downloadable
        }
    """
    if not base_build or not target_build:
        return _err("Both base_build and target_build are required.")

    c = client or get_client()

    # NOTE: in the request softwareDistroList is an array of strings, not objects
    body: dict = {
        "baseSoftwareProductBuild": base_build,
        "targetSoftwareProductBuild": target_build,
    }
    if distro_names:
        body["softwareDistroList"] = distro_names  # ["MPSS", "WLAN"] an array of strings

    try:
        resp = c.post("/chipSoftware/softwareProducts/diffStatus", body=body)
    except QSCError as e:
        return _handle_qsc_error(e, "diffStatus lookup")

    # NOTE: in the reply softwareDistroList is an array of objects
    raw_distros = resp.get("softwareDistroList") or resp.get("distroList") or resp.get("data") or []
    if isinstance(raw_distros, str):
        # Sometimes the API returns a single status string
        raw_distros = [{"distroName": "default", "status": raw_distros}]

    distros = []
    for item in raw_distros if isinstance(raw_distros, list) else [raw_distros]:
        d = item if isinstance(item, dict) else {}
        name = d.get("distroName") or d.get("name") or "unknown"
        status = d.get("status") or d.get("diffStatus") or "Unknown"
        distros.append(
            {
                "distroName": name,
                "status": status,
                "available": status == _DIFF_AVAILABLE,
            }
        )

    # If the reply has no distro list at all (the API returned one status string)
    if not distros and (resp.get("status") or resp.get("diffStatus")):
        top_status = resp.get("status") or resp.get("diffStatus")
        distros = [
            {
                "distroName": "default",
                "status": top_status,
                "available": top_status == _DIFF_AVAILABLE,
            }
        ]

    availability_issues = []
    if distro_names:
        for name in dict.fromkeys(distro_names):
            matches = [d for d in distros if d["distroName"] == name]
            if not matches:
                availability_issues.append(f"{name}: missing from response")
            elif len(matches) != 1:
                availability_issues.append(f"{name}: duplicate/ambiguous response")
            elif not matches[0]["available"]:
                availability_issues.append(
                    f"{name}: not explicitly AVAILABLE ({matches[0]['status']})"
                )
    all_available = bool(distros) and all(d["available"] for d in distros)
    all_available = all_available and not availability_issues

    # Build the summary
    status_icon = {
        _DIFF_AVAILABLE: "[ok]",
        _DIFF_FAILED: "[failed]",
        _DIFF_IN_PROGRESS: "[running]",
        _DIFF_NOT_AVAILABLE: "[!]",
    }
    lines = [
        f"Diff status: {_short(base_build)} -> {_short(target_build)}",
    ]
    for d in distros:
        icon = status_icon.get(d["status"], "[?]")
        action = {
            _DIFF_AVAILABLE: "downloadable",
            _DIFF_FAILED: "generation failed; check again later",
            _DIFF_IN_PROGRESS: "being generated; check again later",
            _DIFF_NOT_AVAILABLE: "not generated yet; its generation must be triggered",
        }.get(d["status"], d["status"])
        lines.append(f"  {icon} {d['distroName']}: {action}")

    if availability_issues:
        lines.append("\nAvailability not confirmed: " + "; ".join(availability_issues))
    elif not distros:
        lines.append("\nAvailability unknown: no distro status returned.")
    if all_available:
        lines.append("\nEvery distro can be downloaded; call get_download_link for the addresses.")
    elif any(d["status"] == _DIFF_IN_PROGRESS for d in distros):
        lines.append("\nSome distros are still being generated; check again in 5-10 minutes.")
    elif any(d["status"] == _DIFF_NOT_AVAILABLE for d in distros):
        lines.append(
            "\nThe diff of some distros is not generated yet; its generation may have to be "
            "triggered first."
        )

    return SkillResult(
        ok=True,
        data={
            "base_build": base_build,
            "target_build": target_build,
            "distros": distros,
            "all_available": all_available,
            "availability_issues": availability_issues,
        },
        message="\n".join(lines),
    )


# ------------------------------------------------------------------------------
# S13 - were the CRs released with the ST (sync, read-only, seconds)
# ------------------------------------------------------------------------------
def check_released(
    st_id: int,
    cr_ids: list[int | str] | None = None,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    A check to run before sign-off: do the builds the ST has released contain these CRs?

    Data sources: GET /chipSoftware/serviceRequests/{ST}/changeRequests
                  (lists CRs per build; a CR under a build = released)
                  GET /chipSoftware/serviceRequests/{ST}/releases (the release time, best effort)

    States:
      Released - the CR appears under some build (with the build and its release time)
      Pending  - it is under no build yet (the ST has no build, or it has not been built yet)
    Note: this endpoint cannot tell "added to the ST but not built yet" from "never added";
          on Pending check on the QPM web page that the CR really hangs under that ST.
    """
    c = client or get_client()
    try:
        crs_resp = c.get(f"/chipSoftware/serviceRequests/{int(st_id)}/changeRequests")
    except QSCError as e:
        return _handle_qsc_error(e, f"looking up the released CRs of ST {st_id}")

    # CR -> [productBuild, ...]
    cr_builds: dict[int, list[str]] = {}
    builds_seen: list[str] = []
    for b in (crs_resp.get("spBuildCrDetails") or []) if isinstance(crs_resp, dict) else []:
        pb = b.get("productBuild") or ""
        builds_seen.append(pb)
        for d in b.get("changeRequestDetails") or []:
            cid = d.get("changeRequestId")
            if cid:
                cr_builds.setdefault(int(cid), []).append(pb)

    # build -> release time (best effort)
    rel_date: dict[str, str] = {}
    try:
        rel = c.get(
            f"/chipSoftware/serviceRequests/{int(st_id)}/releases", params={"pageSize": 100}
        )
        for r in rel.get("data") or []:
            bid, dt_ = r.get("buildId") or "", (r.get("releaseDate") or "")[:10]
            for pb in builds_seen:
                if pb and bid.startswith(pb) and dt_ > rel_date.get(pb, ""):
                    rel_date[pb] = dt_
    except Exception as exc:  # noqa: BLE001 - the release time is only a hint
        log.debug("release-time lookup failed: %s", type(exc).__name__)

    targets = [int(x) for x in cr_ids] if cr_ids else sorted(cr_builds)

    rows, released, pending = [], [], []
    for cid in targets:
        bl = cr_builds.get(cid)
        if bl:
            released.append(cid)
            desc = "; ".join(f"{b}" + (f" ({rel_date[b]})" if rel_date.get(b) else "") for b in bl)
            rows.append(f"  [released] CR {cid}  Released -> {desc}")
        else:
            pending.append(cid)
            rows.append(f"  [pending] CR {cid}  Pending (in no released build)")

    head = f"ST {st_id}: {len(targets)} CR(s), Released {len(released)}, Pending {len(pending)}."
    if not builds_seen:
        head += (
            "\n[!] This ST has no build yet (QSC returned nothing), so every CR showing "
            "Pending is normal; check again after Qualcomm has built and released it."
        )
    tail = ""
    if pending:
        tail = (
            '\n\nNote: Pending cannot tell "added to the ST but not built yet" from "never added"; '
            "check on the QPM web page that these CRs hang under that ST."
        )
    return SkillResult(
        ok=True,
        data={
            "st_id": int(st_id),
            "released": released,
            "pending": pending,
            "cr_builds": {k: v for k, v in cr_builds.items() if k in targets},
        },
        message=head + "\n" + "\n".join(rows) + tail,
    )


# ------------------------------------------------------------------------------
# S14 - released -> look at the Diff (check_released + diff_status chained)
# ------------------------------------------------------------------------------
def get_available_diffs(
    st_id: int,
    build: str,
    client: QSCClient | None = None,
) -> dict:
    """
    GET /serviceRequests/{ST}/releases/{build}?expand=availableDiffs
    Read, for each distro of the build, which base builds it can be diffed against.

    Observed reply shape (the field is called diffDetails, not availableDiffs):
      distros[].diffDetails.diffs[] = {type, baseBuildId, images:[{imageBuildId, baseImageBuildId}]}
      empty images -> no downloadable Diff package for that base.
    Returns {distroName: [{"base": ..., "image_count": n}, ...]}; {} when the lookup fails.
    """
    c = client or get_client()
    try:
        d = c.get(
            f"/chipSoftware/serviceRequests/{int(st_id)}/releases/{build}",
            {"expand": "availableDiffs"},
        )
    except QSCError:
        return {}
    out: dict = {}
    for dist in (d.get("distros") or []) if isinstance(d, dict) else []:
        rows = []
        for df in (dist.get("diffDetails") or {}).get("diffs") or []:
            rows.append({"base": df.get("baseBuildId"), "image_count": len(df.get("images") or [])})
        out[dist.get("distroName") or "?"] = rows
    return out


def _base_matches(base_user: str, base_api: str | None) -> bool:
    """The user's base may or may not carry the ST suffix: match loosely."""
    if not base_api:
        return False
    return base_api == base_user or base_api.startswith(base_user + ".")


def release_diff(
    st_id: int,
    cr_ids: list[int | str] | None,
    base_build: str,
    distro_names: list[str] | None = None,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    1) check_released: were these CRs released with the ST?
    2) if so, take the newest build that contains them as the target and call diffStatus
       against base_build (the customer's current baseline) to tell whether the diff can be
       downloaded.
    If they are not released only the Pending result is returned and no diff is looked up.
    """
    if not base_build:
        return _err(
            "base_build (the product build of the customer's current baseline) is required."
        )
    c = client or get_client()

    rel = check_released(st_id=st_id, cr_ids=cr_ids, client=c)
    if not rel.ok:
        return rel
    released = (rel.data or {}).get("released") or []
    cr_builds = (rel.data or {}).get("cr_builds") or {}
    if not released:
        return SkillResult(
            ok=True,
            data=rel.data,
            message=rel.message + "\n\nNo CR is released yet, so no Diff is looked up.",
        )

    # target = the build with the greatest name among those holding the released CRs (build numbers
    # increase)
    builds = sorted({b for cid in released for b in cr_builds.get(cid, []) if b})
    if not builds:
        return SkillResult(ok=True, data=rel.data, message=rel.message)
    target = builds[-1]

    # diffStatus requires a non-empty softwareDistroList (an empty array answers 400 Missing
    # inputs):
    # when none is given, take every distro name from the build's distros endpoint.
    if not distro_names:
        try:
            dl = c.get(f"/chipSoftware/serviceRequests/{int(st_id)}/releases/{target}/distros")
            items = dl if isinstance(dl, list) else (dl.get("data") or [])
            distro_names = [d.get("distroName") for d in items if d.get("distroName")]
        except QSCError as e:
            return _handle_qsc_error(e, f"listing the distros of build {target}")
        if not distro_names:
            return _err(
                f"Could not get the distro list of build {target}; give distro_names by hand."
            )

    diff = get_diff_status(
        base_build=base_build, target_build=target, distro_names=distro_names, client=c
    )
    note = ""

    # expand=availableDiffs: list the bases this build really offers and check that yours is among
    # them
    avail = get_available_diffs(st_id, target, client=c)
    if avail:
        bases = sorted({r["base"] for rows in avail.values() for r in rows if r["base"]})
        hit = [r for rows in avail.values() for r in rows if _base_matches(base_build, r["base"])]
        note += "\n\navailableDiffs (the bases this build really offers):"
        for b in bases:
            ic = max(
                (r["image_count"] for rows in avail.values() for r in rows if r["base"] == b),
                default=0,
            )
            note += f"\n   - {b}  -> {ic} image diff package(s)" + (
                "" if ic else " (nothing to download)"
            )
        if not hit:
            note += (
                f"\n   [!] Your base_build={base_build} is not in the list above; "
                "use a base from the list (with or without the ST suffix as the API returns it)."
            )
        elif all(r["image_count"] == 0 for r in hit):
            note += (
                "\n   [!] Your base exists but its images are empty: the Diff package "
                "is not generated yet or is unavailable."
            )
    if len(builds) > 1:
        note += (
            "\n\n[!] These released CRs are spread over several builds: "
            + ", ".join(builds)
            + f"\nThe Diff was looked up for the newest one, {target}."
        )
    pend = (rel.data or {}).get("pending") or []
    if pend:
        note += f"\n[!] {len(pend)} CR(s) are still not released: " + ", ".join(map(str, pend))
    return SkillResult(
        ok=diff.ok,
        data={
            "released": rel.data,
            "target_build": target,
            "diff": diff.data,
            "available_diffs": avail,
        },
        message=rel.message + "\n\n" + "-" * 30 + "\n" + diff.message + note,
    )


# ------------------------------------------------------------------------------
# S10 helper - get the two required known-issues parameters from an ST number
# ------------------------------------------------------------------------------
def resolve_known_issues_params(
    st_id: int,
    build_id: str | None = None,
    client: QSCClient | None = None,
) -> tuple[dict | None, str]:
    """
    Get the softwareProductName / releaseTag a known-issues request needs from an ST number.

    Observed (ST 121444): both values must be the same-named fields of the release detail,
      softwareProductName = detail.softwareProduct   e.g. KAANAPALI.LA.1.0.R1
      releaseTag          = detail.releaseTag        e.g. r00850.1.121444.128
    The product abbreviation from the build name (LA) or a product build without the ST suffix is
    rejected with a 500.

    When build_id is omitted the ST's newest release is used.
    Returns (params, note); on failure params is None and the note gives the reason.
    """
    c = client or get_client()
    try:
        if not build_id:
            rel = c.get(f"/chipSoftware/serviceRequests/{int(st_id)}/releases", {"pageSize": 1})
            data = rel.get("data") or [] if isinstance(rel, dict) else []
            if not data:
                return (
                    None,
                    f"ST {st_id} has no release yet, so the releaseTag cannot be determined.",
                )
            build_id = data[0].get("buildId")
        det = c.get(f"/chipSoftware/serviceRequests/{int(st_id)}/releases/{build_id}")
    except QSCError as e:
        return None, f"Reading the release information of ST {st_id} failed: {str(e)[:120]}"
    sp, tag = det.get("softwareProduct"), det.get("releaseTag")
    if not sp or not tag:
        return None, f"The detail of build {build_id} has no softwareProduct/releaseTag field."
    return {
        "software_product_name": sp,
        "release_tag": tag,
        "build_id": build_id,
    }, f"the newest build of ST {st_id}: {build_id}"
