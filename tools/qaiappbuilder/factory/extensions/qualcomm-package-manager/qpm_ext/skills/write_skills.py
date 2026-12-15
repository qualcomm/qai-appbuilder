# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: BLE001, PLC0415, PLR0911, PLR0917, PLR2004, S310 - ported runtime: HTTP status codes and small limits read better inline; a skill turns any failure into an ok=False result; keyword-style skill signatures; lazy imports break import cycles between the skill modules; net.open_url only opens https:// URLs; one exit per outcome
"""
skills/write_skills.py - write skills (behind the confirmation gate)
====================================================================

Covers the writes of the QSC Public API:
  add CRs to an existing Service Request
  create a Standard Request

Every write has two stages:
  1. prepare_xxx() -> returns the confirmation text (SkillResult.data["confirm_token"])
  2. Confirm in the Request CR delivery dialog -> confirm_gate.execute(token)

Verification after the write
----------------------------
After a successful POST the result is read back through the API.
If the read-back fails (written but not readable) the result is a warning, not a success.

Standard Request creation uses the QSC Public API and the user's own QSC API key.
"""

from __future__ import annotations

import json as _json
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import confirm_gate as cg, net
from ..config import QSC_BASE_URL, long_call_timeout
from ..qsc_client import QSCClient, QSCError, get_client
from .st_skills import SkillResult, _err


# ------------------------------------------------------------------------------
# Internals
# ------------------------------------------------------------------------------
def _st_cr_ids(resp) -> set[int]:
    """Collect every CR number from the reply of
    GET /chipSoftware/serviceRequests/{ST}/changeRequests.

    Official shape::

        {
            "spBuildCrDetails": [
                {"productBuild": ..., "changeRequestDetails": [{"changeRequestId": ...}]}
            ]
        }
    """
    out: set[int] = set()
    if isinstance(resp, dict):
        for b in resp.get("spBuildCrDetails") or []:
            for d in b.get("changeRequestDetails") or []:
                if d.get("changeRequestId"):
                    out.add(int(d["changeRequestId"]))
    return out


def _verify_cr_not_in_sr(client: QSCClient, sr_id: int, cr_ids: list[int]) -> list[int]:
    """
    Check which of the CRs are already in the ST (to avoid adding them twice).
    A failed lookup raises: "unknown" must never be mistaken for "none of them exist".
    """
    try:
        resp = client.get(f"/chipSoftware/serviceRequests/{sr_id}/changeRequests")
        existing = _st_cr_ids(resp)
        return [cid for cid in cr_ids if cid in existing]
    except QSCError as e:
        raise RuntimeError(
            f"Could not verify the current CR list of ST {sr_id}; the write was stopped: {e}"
        ) from e


def _get_cr_titles(client: QSCClient, cr_ids: list[int]) -> dict[int, str]:
    """Fetch CR titles for the confirmation summary (at most 5; the rest are cut off)."""
    titles: dict[int, str] = {}
    for cr_id in cr_ids[:5]:
        try:
            # NOTE: even one element must stay an array, never collapse to a scalar (Qualcomm's side
            # rejects it)
            # body=[cr_id] becomes "[12345]" through json.dumps, which has the right shape
            body: list[int] = [cr_id]
            resp = client.post("/chipSoftware/changeRequests/details", body=body)
            items = resp if isinstance(resp, list) else resp.get("crDetails", [])
            if items:
                titles[cr_id] = items[0].get("problemDescription") or "(no title)"
            else:
                titles[cr_id] = "(details not visible: you may lack permission)"
        except QSCError:
            titles[cr_id] = "(lookup failed)"
    return titles


# Baseline verdicts that allow a request: Fixed is skipped, the other two may be added.
_WRITABLE_STATUSES = frozenset({"Fixed", "Not Fixed", "Upon Request"})

# Maximum CRs per batch (the QSC API limit)
_ADD_CR_BATCH_SIZE = 30


# ------------------------------------------------------------------------------
# S11 - add CRs to an ST (two stages)
# ------------------------------------------------------------------------------
def _search_fixed(
    client,
    cr_ids,
    base_build,
    item_type="auto",
    image_notes=None,
    unrecognised=None,
    drift=None,
):
    """
    Pre-request check: POST /chipSoftware/changeRequests/search tells whether each CR is already
    fixed in the baseline.
    Rule: only a clear Not Fixed may continue; Fixed is not requested; every other state needs a
          human review.
    Returns (status_map, error_message); status_map: {cr_id: crStatus}.
    If ``image_notes`` (a dict) is given, it is filled with {cr_id: "image=status; ..."} for
    every CR whose images disagree, so the confirmation can show who says what. ``unrecognised``
    (a dict) is filled with {cr_id: [raw status values we do not know]}; ``drift`` with
    {cr_id: "was X on <date>, now Y"} for answers that changed since the last time QSC was asked.
    """
    from .cr_skills import (
        aggregate_cr_search_statuses,
        image_verdict_notes,
        search_cr_in_build,
        unrecognised_cr_statuses,
    )

    allst = {}
    for i in range(0, len(cr_ids), 20):  # search takes at most 20 CRs per call
        chunk = cr_ids[i : i + 20]
        res = search_cr_in_build(
            chunk, base_build, wait=True, client=client, item_type=item_type
        )
        if not res.ok:
            return {}, f"The CR inclusion check failed: {res.message}"
        result = (res.data or {}).get("result") or {}
        if result.get("truncated") or result.get("incomplete"):
            return {}, "The CR inclusion result was truncated; submission stopped."
        rows = result.get("data") or result.get("changeRequests") or []
        allst.update(aggregate_cr_search_statuses(rows))
        if image_notes is not None:
            image_notes.update(image_verdict_notes(rows))
        if unrecognised is not None:
            unrecognised.update(unrecognised_cr_statuses(rows))
        if drift is not None:
            drift.update((res.data or {}).get("drift") or {})
    return allst, ""


def _unrecognised_hint(unrecognised, unresolved):
    """Name the raw status values behind an Unknown, so the stop is understandable."""
    odd = {int(c): v for c, v in unrecognised.items() if int(c) in {int(u) for u in unresolved}}
    if not odd:
        return ""
    return (
        " Unrecognised crStatus values (QSC may have added one - report it): "
        + "; ".join(f"CR {c}: {v}" for c, v in odd.items())
        + "."
    )


def _drift_note_lines(drift, cr_ids):
    """Confirmation lines for CRs whose answer changed since the last check."""
    shown = [(cid, drift[int(cid)]) for cid in cr_ids if int(cid) in drift]
    if not shown:
        return ""
    return (
        "\n\n> QSC's answer changed since an earlier check (ask again before you rely on it):\n"
        + "\n".join(f">   - CR {cid}: {note}" for cid, note in shown)
    )


def _image_note_lines(image_notes, cr_ids):
    """Confirmation lines for CRs whose images disagree (empty when none do)."""
    shown = [(cid, image_notes[int(cid)]) for cid in cr_ids if int(cid) in image_notes]
    if not shown:
        return ""
    return "\n\n> Images disagree for these CRs (check before you confirm):\n" + "\n".join(
        f">   - CR {cid}: {note}" for cid, note in shown
    )


def prepare_add_cr_to_sr(  # noqa: PLR0912 - fail-closed pre-write checks
    sr_id: int | None = None,
    cr_ids: list[int] | None = None,
    client: QSCClient | None = None,
    base_build: str | None = None,
    conversation_id: str = "",
    *,
    item_type: str = "auto",
    st_id: int | None = None,
) -> SkillResult:
    """
    S11 stage one: prepare adding CRs to an ST and return the confirmation text.

    Arguments:
        st_id  : Service Request / Service Task ID (not a Standard Request ID)
        sr_id  : legacy alias for st_id only
        cr_ids : the CR IDs to add
                 at most 30 per batch (a hard QSC API limit);
                 more are split automatically, every batch registers its own confirm_token and is
                 confirmed one by one.

    The returned data holds:
        {
          "confirm_token": "a3b2c1",   # used by confirm_add_cr_to_sr()
          "sr_id": "<SR_ID>",
          "cr_ids": ["<CR_ID>"],
          "already_in_sr": [],         # CRs already in the ST (skipped)
          "to_add": ["<CR_ID>"],       # CRs that will really be added
          "batch_index": 0,            # the current batch (0-based)
          "batch_total": 1,            # number of batches
        }
    """
    if st_id is not None and sr_id is not None and int(st_id) != int(sr_id):
        return _err("Conflicting st_id and legacy sr_id; use the Service Task ID.")
    sr_id = st_id if st_id is not None else sr_id
    if not sr_id:
        return _err("st_id (Service Request / Task ID) is required, not a Standard Request ID.")
    if not cr_ids:
        return _err("The CR list must not be empty.")

    c = client or get_client()

    # -- Pre-request check: the baseline and the CR status must be clear --
    fixed_ids = []
    status_map = {}
    if not base_build:
        return _err(
            "A baseline build is required before adding CRs, to check whether they are already "
            "included."
        )
    image_notes: dict[int, str] = {}
    unrecognised: dict[int, list[str]] = {}
    drift: dict[int, str] = {}
    status_map, err = _search_fixed(
        c, [int(x) for x in cr_ids], base_build, item_type, image_notes, unrecognised, drift
    )
    if err:
        return _err(err)
    unresolved = {
        int(cid): status_map.get(int(cid), "No result")
        for cid in cr_ids
        if status_map.get(int(cid)) not in _WRITABLE_STATUSES
    }
    if unresolved:
        return _err(
            "The CR inclusion check did not give a clear Not Fixed / Upon Request; stopped to "
            "avoid a wrong submission. "
            f"Review these results first: {unresolved}. To continue, leave these CRs out and "
            "check again with the remaining ones. ('No result' = QSC returned no row for "
            "that CR, even when asked for it on its own; it is not a verdict.)"
            + _unrecognised_hint(unrecognised, unresolved)
        )
    fixed_ids = [cid for cid in cr_ids if status_map.get(int(cid)) == "Fixed"]
    cr_ids = [cid for cid in cr_ids if cid not in fixed_ids]
    if not cr_ids:
        return SkillResult(
            ok=True,
            data={
                "st_id": sr_id,
                "sr_id": sr_id,
                "fixed": fixed_ids,
                "to_add": [],
                "status": status_map,
            },
            message=(
                "Every CR is already Fixed in the baseline; nothing to add:\n"
                + "\n".join(f"  - CR {cid}" for cid in fixed_ids)
            ),
        )

    # Which CRs are already in the ST?
    try:
        already_in_sr = _verify_cr_not_in_sr(c, sr_id, cr_ids)
    except RuntimeError as e:
        return _err(str(e))
    to_add = [cid for cid in cr_ids if cid not in already_in_sr]

    if not to_add:
        return SkillResult(
            ok=True,
            data={
                "st_id": sr_id,
                "sr_id": sr_id,
                "cr_ids": cr_ids,
                "already_in_sr": already_in_sr,
                "to_add": [],
            },
            message=(
                f"Every CR is already in ST {sr_id}; nothing to add:\n"
                + "\n".join(f"  - CR {cid}" for cid in already_in_sr)
            ),
        )

    # Split automatically past the per-batch limit
    batches = [
        to_add[i : i + _ADD_CR_BATCH_SIZE] for i in range(0, len(to_add), _ADD_CR_BATCH_SIZE)
    ]
    batch_total = len(batches)
    batch_idx = 0
    batch = batches[0]

    # Fetch CR titles (to enrich the confirmation summary)
    titles = _get_cr_titles(c, batch)

    cr_lines = []
    for cid in batch:
        title = titles.get(cid, "")
        cr_lines.append(f"  - **CR {cid}**: {title}" if title else f"  - **CR {cid}**")

    skip_note = ""
    if fixed_ids:
        skip_note += (
            f"\n\n> [stop] These CRs are already **Fixed** in baseline {base_build}; they are not "
            f"requested, return them to the requester:\n"
            + "\n".join(f">   - CR {cid}" for cid in fixed_ids)
        )
    if status_map:
        skip_note += "\n\n> Verdicts (the request continues): " + ", ".join(
            f"{cid}={status_map.get(int(cid), '?')}" for cid in cr_ids
        )
        skip_note += _image_note_lines(image_notes, cr_ids)
        skip_note += _drift_note_lines(drift, cr_ids)
    if already_in_sr:
        skip_note = (
            "\n\n> [info] These CRs are already in the ST and will be skipped:\n"
            + "\n".join(f">   - CR {cid}" for cid in already_in_sr)
        )

    batch_note = ""
    if batch_total > 1:
        batch_note = (
            f"\n\n> [batches] {len(to_add)} CRs were split into {batch_total} batches (at most "
            f"{_ADD_CR_BATCH_SIZE} each)."
            f"\n> This is batch 1/{batch_total}; the next batches follow one by one after you "
            f"confirm."
        )

    summary = (
        f"**Target ST**: `{sr_id}`\n\n"
        f"**CRs to add** (batch {batch_idx + 1}/{batch_total}, {len(batch)} CR(s)):\n"
        + "\n".join(cr_lines)
        + skip_note
        + batch_note
        + "\n\n> The QSC Public API does not list pending add-CR actions; before submitting, "
        "check on the QSC/QPM page that these CRs are not already pending."
    )

    def _execute():
        return _do_add_cr_to_sr(c, sr_id, batch, batches, batch_idx)

    ctx = cg.prepare(
        operation=(
            f"Add CRs to ST {sr_id} (batch {batch_idx + 1}/{batch_total}, {len(batch)} CR(s))"
        ),
        summary=summary,
        execute_fn=_execute,
        conversation_id=conversation_id,
    )

    return SkillResult(
        ok=True,
        data={
            "confirm_token": ctx.token,
            "st_id": sr_id,
            "sr_id": sr_id,
            "cr_ids": cr_ids,
            "already_in_sr": already_in_sr,
            "to_add": to_add,
            "batch_index": batch_idx,
            "batch_total": batch_total,
        },
        message=cg.format_confirm_prompt(ctx),
    )


# Verification parameters
_VERIFY_INITIAL_WAIT = 5  # seconds to wait after the POST before the first read-back
_VERIFY_RETRY_WAIT = 5  # seconds between retries
_VERIFY_MAX_RETRIES = 3  # maximum number of retries


def _do_add_cr_to_sr(  # noqa: PLR0912 - independent submission and verification outcomes
    client: QSCClient,
    sr_id: int,
    cr_ids: list[int],
    all_batches: list[list[int]] | None = None,
    batch_idx: int = 0,
) -> SkillResult:
    """
    S11 the real run: POST the CRs, wait 5 seconds, then verify (up to 3 retries).
    Called by confirm_gate.execute(); never exposed as a tool.

    Verification logic:
      - a 200 reply only means the POST was accepted; Qualcomm stores it asynchronously
      - after waiting, read back through the QSC Public API whether the CRs appear in the ST's build
      list
      - the QSC Public API does not expose the pending action / valid state; a CR missing from
        the build list is not the same as a failed write, and it must not be reported as verified

    Arguments:
        all_batches : every batch (passed in when the CRs were split)
        batch_idx   : the index of the current batch (0-based)
    """
    # NOTE: cr_ids is a list, so json.dumps always yields an array; it cannot collapse
    try:
        resp = client.post(
            f"/chipSoftware/serviceRequests/{sr_id}/changeRequests",
            body={"changeRequestIds": cr_ids},
            retry=False,
        )
    except QSCError as e:
        return SkillResult(
            ok=False,
            data={
                "st_id": sr_id,
                "submission_status": "unknown",
                "verification_status": "not_attempted",
            },
            message=f"Adding CRs to ST {sr_id}: {e}. Submission outcome unknown; "
            "check QSC before resubmitting. No automatic retry was made.",
        )

    items = resp.get("changeRequests") if isinstance(resp, dict) else None
    by_id = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                cid = item.get("changeRequestId")
                if str(cid).isdigit():
                    by_id.setdefault(int(cid), []).append(item)
    failed = {}
    unknown = []
    for cid in cr_ids:
        matches = by_id.get(cid, [])
        errors = [item.get("error") for item in matches if item.get("error") is not None]
        if errors:
            failed[cid] = errors
        elif len(matches) != 1 or "error" not in matches[0] or not matches[0].get("message"):
            unknown.append(cid)
    submission_status = "failed" if failed else "unknown" if unknown else "accepted"
    submission_data = {
        "st_id": sr_id,
        "sr_id": sr_id,
        "cr_ids": cr_ids,
        "resp": resp,
        "submission_status": submission_status,
        "failed": failed,
        "unknown": unknown,
        "verification_status": "not_attempted",
    }
    if failed or unknown:
        return SkillResult(
            ok=False,
            data=submission_data,
            message=f"ST {sr_id} submission status: {submission_status}. "
            f"Explicit item failures: {failed}; unknown/missing items: {unknown}. "
            "The POST response is not proof of delivery. Check QSC; do not resubmit automatically.",
        )

    # -- Verify after the write: wait + retry, check that the CRs were stored ----
    # First wait: Qualcomm stores asynchronously, so an immediate read-back cannot see it
    time.sleep(_VERIFY_INITIAL_WAIT)

    missing: list[int] = list(cr_ids)  # assume all are missing at first, narrow it down each round
    last_exc: Exception | None = None

    for attempt in range(_VERIFY_MAX_RETRIES):
        try:
            verify_resp = client.get(f"/chipSoftware/serviceRequests/{sr_id}/changeRequests")
            # Note: this endpoint lists CRs per build, so a newly added Pending CR may not appear
            # while the ST has no build;
            # this only confirms that a CR is in the build list; it says nothing about the pending
            # action / valid state.
            confirmed: set[int] = _st_cr_ids(verify_resp) & set(cr_ids)
            missing = [cid for cid in cr_ids if cid not in confirmed]
            if not missing:
                break
        except QSCError as e:
            last_exc = e
        if missing and attempt < _VERIFY_MAX_RETRIES - 1:
            time.sleep(_VERIFY_RETRY_WAIT)

    # -- Judge the verification result --------------------------------------------
    if last_exc and len(missing) == len(cr_ids):
        # Every retry failed on a network error: the verification is inconclusive
        return SkillResult(
            ok=False,
            data={**submission_data, "verification_status": "unverified"},
            message=(
                f"[submitted] {len(cr_ids)} CR(s) were submitted to ST {sr_id}.\n"
                f"[!] The verification read-back through the QSC Public API failed ({last_exc}); "
                f"the submission is NOT yet verified. Check in QSC later and do not resubmit "
                f"automatically.\n"
                f"CRs: {', '.join(str(c) for c in cr_ids)}"
            ),
        )

    if missing:
        return SkillResult(
            ok=False,
            data={**submission_data, "missing": missing, "verification_status": "unverified"},
            message=(
                "[!] The POST was accepted, but the QSC Public API does not yet return these CRs "
                "in the build list:\n"
                + "\n".join(f"  - CR {cid}" for cid in missing)
                + "\nThis is not the same as a failed write; check in QSC later "
                "and do not resubmit automatically."
            ),
        )

    # -- Everything verified: is there a next batch? ---------------------------
    success_msg = (
        f"[verified] The QSC Public API returned these {len(cr_ids)} CR(s) in the build list of "
        f"ST {sr_id}:\n" + "\n".join(f"  - CR {cid}" for cid in cr_ids)
    )

    all_batches = all_batches or [cr_ids]
    next_idx = batch_idx + 1
    if next_idx < len(all_batches):
        next_batch = all_batches[next_idx]
        success_msg += (
            f"\n\n[batches] Batch {next_idx + 1}/{len(all_batches)} ({len(next_batch)} CR(s)) is "
            f"still to do. Submit these CRs again to continue:\n"
            f"  CRs: {next_batch}"
        )

    return SkillResult(
        ok=True,
        data={
            **submission_data,
            "verification_status": "build_list_observed",
            "batch_index": batch_idx,
            "batch_total": len(all_batches),
            "next_batch": all_batches[next_idx] if next_idx < len(all_batches) else [],
        },
        message=success_msg,
    )


def confirm_add_cr_to_sr(confirm_token: str, conversation_id: str = "") -> SkillResult:
    """
    S11 stage two: run the write after the user confirmed.

    Arguments:
        confirm_token : data["confirm_token"] returned by prepare_add_cr_to_sr()

    Returns: the result of the run (a SkillResult)
    """
    return cg.execute(confirm_token, conversation_id=conversation_id)


# ------------------------------------------------------------------------------
# S12 - create a Standard Request (QSC Public API)
# ------------------------------------------------------------------------------
def prepare_create_sr(
    software_product: str,
    cr_ids: list[int],
    comments: str = "",
    software_product_family: str | None = None,
    base_build: str | None = None,
    client: QSCClient | None = None,
    title: str = "",
    conversation_id: str = "",
    item_type: str = "auto",
) -> SkillResult:
    """
    S12 stage one: prepare creating a Standard Request (an Official Release request) and return the
    confirmation text.

    Uses the public endpoint POST /chipSoftware/standardRequests (an API key is enough; no OIDC).
    Request body: softwareProduct + changeRequests (an integer array, at most 20) + optional
    comments / softwareProductFamily.

    Pre-request rule: run cr-search against the baseline first; only a clear Not Fixed may continue.
    Fixed is not requested; NotApplicable, Queued, unknown or missing results need a human review.
    """
    if not software_product:
        return _err("softwareProduct is required.")
    cr_ids = list(dict.fromkeys(int(x) for x in (cr_ids or [])))
    if not cr_ids:
        return _err("The CR list must not be empty.")
    if len(cr_ids) > 20:
        return _err(
            f"At most 20 CRs per SR (a public API limit); {len(cr_ids)} were given. Split them "
            f"into batches."
        )

    c = client or get_client()
    fixed_ids: list[int] = []
    status_map: dict[int, str] = {}
    if not base_build:
        return _err(
            "A baseline build is required before creating an SR, to check whether the CRs are "
            "already included."
        )
    image_notes: dict[int, str] = {}
    unrecognised: dict[int, list[str]] = {}
    drift: dict[int, str] = {}
    status_map, err = _search_fixed(
        c, cr_ids, base_build, item_type, image_notes, unrecognised, drift
    )
    if err:
        return _err(err)
    unresolved = {
        cid: status_map.get(cid, "No result")
        for cid in cr_ids
        if status_map.get(cid) not in _WRITABLE_STATUSES
    }
    if unresolved:
        return _err(
            "The CR inclusion check did not give a clear Not Fixed / Upon Request; stopped to "
            "avoid a wrong submission. "
            f"Review these results first: {unresolved}. To continue, leave these CRs out and "
            "check again with the remaining ones. ('No result' = QSC returned no row for "
            "that CR, even when asked for it on its own; it is not a verdict.)"
            + _unrecognised_hint(unrecognised, unresolved)
        )
    fixed_ids = [cid for cid in cr_ids if status_map.get(cid) == "Fixed"]
    cr_ids = [cid for cid in cr_ids if cid not in fixed_ids]
    if not cr_ids:
        return SkillResult(
            ok=True,
            data={
                "software_product": software_product,
                "fixed": fixed_ids,
                "to_create": [],
                "status": status_map,
            },
            message=(
                "Every CR is already Fixed in the baseline; no SR is needed:\n"
                + "\n".join(f"  - CR {cid}" for cid in fixed_ids)
            ),
        )

    titles = _get_cr_titles(c, cr_ids[:20])
    cr_lines = [f"  - **CR {cid}**: {titles.get(cid, '') or '(no title)'}" for cid in cr_ids]
    summary = (
        f"**Software product**: `{software_product}`\n"
        + (f"**Product family**: `{software_product_family}`\n" if software_product_family else "")
        + (f"**Comments**: {comments}\n" if comments else "")
        + f"\n**CRs for the next official release** ({len(cr_ids)}):\n"
        + "\n".join(cr_lines)
    )
    if fixed_ids:
        summary += (
            "\n\n> [stop] These CRs are already **Fixed** in the baseline; they are not "
            "requested, return them to the requester:\n"
            + "\n".join(f">   - CR {cid}" for cid in fixed_ids)
        )
    if status_map:
        summary += "\n\n> Verdicts (the request continues): " + ", ".join(
            f"{cid}={status_map.get(cid, '?')}" for cid in cr_ids
        )
        summary += _image_note_lines(image_notes, cr_ids)
        summary += _drift_note_lines(drift, cr_ids)

    # The user's SR list as it is now, so a create with an unknown outcome can tell which SR is
    # new. Taken here (a read-only step), never between the confirmation and the POST.
    before_ids = _my_sr_snapshot(c)

    def _execute():
        if before_ids is None:
            return _do_create_sr(c, software_product, cr_ids, comments, software_product_family)
        return _do_create_sr(
            c, software_product, cr_ids, comments, software_product_family, before_ids=before_ids
        )

    ctx = cg.prepare(
        operation=f"Create a Standard Request in {software_product} ({len(cr_ids)} CR(s))",
        summary=summary,
        execute_fn=_execute,
        conversation_id=conversation_id,
    )
    return SkillResult(
        ok=True,
        data={
            "confirm_token": ctx.token,
            "software_product": software_product,
            "cr_ids": cr_ids,
            "fixed": fixed_ids,
            "status": status_map,
        },
        message=cg.format_confirm_prompt(ctx),
    )


# ------------------------------------------------------------------------------
# After a create whose outcome is unknown: did the SR appear anyway? (read-only)
# ------------------------------------------------------------------------------
_UNKNOWN_CHECKS = 3  # looks at the user's SR list after an unknown outcome
_SR_LIST_MAX = 200  # SRs read per look
_SR_CANDIDATES_MAX = 5  # new SRs read back to compare their CRs
_LONG_COMMENTS = 200  # QSC answered 500 for 516 characters and accepted 77; the limit is unknown


def _sr_id(sr: dict) -> int | None:
    value = sr.get("standardRequestId") or sr.get("id")
    return int(value) if str(value).isdigit() else None


def _my_sr_snapshot(client) -> set[int] | None:
    """Ids of the user's own SRs right now; None when they cannot be listed. Never raises."""
    from .sr_skills import get_my_srs

    try:
        res = get_my_srs(max_items=_SR_LIST_MAX, client=client)
    except Exception:
        return None
    if not res.ok:
        return None
    return {i for i in (_sr_id(sr) for sr in (res.data or {}).get("srs", [])) if i is not None}


def _new_matching_srs(client, before_ids, product, cr_ids) -> list[int] | None:
    """SRs that appeared since ``before_ids`` for this product with exactly these CRs.

    [] = none seen yet; None = cannot tell (the list could not be read). Only GETs are sent.
    A new SR whose CRs cannot be read back is still reported (a false alarm costs a look; a
    miss costs a duplicate SR).
    """
    from .sr_skills import get_my_srs

    try:
        res = get_my_srs(max_items=_SR_LIST_MAX, client=client)
    except Exception:
        return None
    if not res.ok:
        return None
    fresh = []
    for sr in (res.data or {}).get("srs", []):
        sid = _sr_id(sr)
        if sid is None or sid in before_ids:
            continue
        if sr.get("softwareProduct") in ("", None, product):
            fresh.append(sid)
    wanted = set(cr_ids)
    found = []
    for sid in fresh[:_SR_CANDIDATES_MAX]:
        try:
            detail = client.get(f"/chipSoftware/standardRequests/{sid}")
        except Exception:
            found.append(sid)
            continue
        got = {
            int(x)
            for x in (
                (c.get("changeRequestNumber") or c.get("changeRequestId"))
                for c in (detail.get("changeRequests") or [])
            )
            if str(x).isdigit()
        }
        if got == wanted:
            found.append(sid)
    return found


def _unknown_create_outcome(
    client, product, cr_ids, comments, before_ids, headline, data
) -> SkillResult:
    """The result when we cannot tell whether the SR was created.

    The look below only READS; the create is never sent again. "Nothing found" is not proof (QSC
    lists lag), so it never says a resubmit is safe.
    """
    status, found, looks = "unknown", [], 0
    if before_ids is not None:
        for attempt in range(_UNKNOWN_CHECKS):
            time.sleep(_VERIFY_INITIAL_WAIT if attempt == 0 else _VERIFY_RETRY_WAIT)
            seen = _new_matching_srs(client, before_ids, product, cr_ids)
            if seen is None:
                break
            looks += 1
            status = "not_found_yet"
            if seen:
                status, found = "found_after_error", seen
                break
    if status == "found_after_error":
        advice = (
            f"A new SR for this product with exactly these CRs appeared in your list: "
            f"SR {', '.join(str(i) for i in found)}. **Do not submit again**; open it on the QPM "
            "page to confirm."
        )
    elif status == "not_found_yet":
        advice = (
            f"Looked {looks} time(s): no new SR with these CRs has appeared in your list so far. "
            "That does not prove none was created - QSC lists can lag. Wait a minute and check "
            "your SR list again; resubmit only after you have confirmed there is none. Nothing "
            "was resubmitted automatically."
        )
    else:
        advice = (
            "First check whether a new SR appeared (list your own SRs); resubmit only after "
            "confirming none exists, to avoid creating it twice. Nothing was resubmitted "
            "automatically."
        )
    if comments and len(comments) >= _LONG_COMMENTS:
        advice += (
            f" Note: the comments are {len(comments)} characters; QSC has answered 500 for a "
            "516-character comment (and accepted 77), so long comments are a suspected cause. "
            "The limit is unknown; shorten them for the next try."
        )
    return SkillResult(
        ok=False,
        data={
            **data,
            "submission_status": status,
            "found_sr_ids": found,
            "verification_status": "not_attempted",
        },
        message=f"{headline}\n{advice}",
    )


def _do_create_sr(
    client: QSCClient,
    software_product: str,
    cr_ids: list[int],
    comments: str = "",
    family: str | None = None,
    before_ids: set[int] | None = None,
) -> SkillResult:
    """
    S12 the real run: POST /chipSoftware/standardRequests (public API, 201 Created).
    Called by confirm_gate.execute().

    Note: creating is not idempotent, so exactly ONE request is sent and it is NEVER retried
    automatically (QSCClient retries 5xx / network errors, which could create it twice).
    After a timeout / 5xx - "unknown whether it was created" - the user's SR list is read
    (read-only) and compared with ``before_ids``, the list taken at the check stage, so the
    answer says whether a matching SR appeared; the user decides about a resubmit.
    """
    payload: dict = {
        "softwareProduct": software_product,
        "changeRequests": [int(x) for x in cr_ids],
    }
    if family:
        payload["softwareProductFamily"] = family
    if comments:
        payload["comments"] = comments
    headers = dict(client._headers())
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{QSC_BASE_URL}/chipSoftware/standardRequests",
        data=_json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with net.open_url(req, timeout=long_call_timeout()) as resp:
            code = resp.status
            raw = resp.read().decode("utf-8", errors="replace")
            loc = resp.headers.get("Location", "")
            data = _json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        if e.code >= 500:
            return _unknown_create_outcome(
                client,
                software_product,
                cr_ids,
                comments,
                before_ids,
                f"Creating the SR returned HTTP {e.code}; **it is unknown whether it was "
                f"created**: {body[:200]}",
                {"http_status": e.code},
            )
        hint = {
            400: "invalid parameters (wrong product name / no CRs / more than 20)",
            401: "the API key is invalid or expired",
            403: "this account may not create Standard Requests",
        }.get(e.code, "")
        return SkillResult(
            ok=False,
            message=(
                f"Creating the SR failed (HTTP {e.code}){(': ' + hint) if hint else ''}\n"
                f"Response: {body[:300]}"
            ),
        )
    except Exception as e:
        return _unknown_create_outcome(
            client,
            software_product,
            cr_ids,
            comments,
            before_ids,
            f"A network error occurred while creating the SR: {e}. **It is unknown whether it "
            "was created**.",
            {},
        )

    candidate = data.get("standardRequestId") if isinstance(data, dict) else None
    location_path = urllib.parse.urlparse(loc).path.rstrip("/")
    sr_id = int(candidate) if type(candidate) in (int, str) and str(candidate).isdigit() else 0
    if sr_id <= 0 and location_path.startswith("/chipSoftware/standardRequests/"):
        tail = location_path.removeprefix("/chipSoftware/standardRequests/")
        sr_id = int(tail) if tail.isdigit() else 0
    if code != 201 or sr_id <= 0:
        return _unknown_create_outcome(
            client,
            software_product,
            cr_ids,
            comments,
            before_ids,
            f"Create SR outcome unknown (HTTP {code}, no validated 201/resource ID).",
            {"http_status": code, "resp": data},
        )
    # Creation confirmed by 201 + ID, CR contents still require read-back.
    verification_status = "unverified"
    verify = ""
    read_back = None
    read_back_status = None
    read_back_crs = []
    if sr_id:
        try:
            d = client.get(f"/chipSoftware/standardRequests/{sr_id}")
            read_back = d
            read_back_status = d.get("status")
            read_back_crs = d.get("changeRequests") or []
            got = [x.get("changeRequestNumber") or x.get("changeRequestId") for x in read_back_crs]
            valid_ids = [int(c) for c in got if str(c).isdigit()]
            miss = sorted(set(cr_ids) - set(valid_ids))
            extra = sorted(set(valid_ids) - set(cr_ids))
            matches = not miss and not extra and len(valid_ids) == len(got)
            verification_status = "cr_list_matches" if matches else "unverified"
            verify = f"\nRead-back: status {read_back_status}, {len(got)} CR(s)" + (
                ", CR ID set matches what was submitted"
                if matches
                else f", missing {miss}, unexpected {extra} (or invalid CR IDs)"
            )
            verify += "\nCR statuses: " + ", ".join(
                f"{x.get('changeRequestNumber') or x.get('changeRequestId')}: "
                f"{x.get('status', 'Unknown')}"
                for x in read_back_crs
            )
        except Exception as e:
            verify = (
                f"\nRead-back failed: {str(e)[:120]} "
                "(the SR was created; check it on the QPM web page)"
            )
    return SkillResult(
        ok=verification_status == "cr_list_matches",
        data={
            "submission_status": "created",
            "verification_status": verification_status,
            "sr_id": sr_id,
            "http_status": code,
            "software_product": software_product,
            "resp": data,
            "read_back": read_back,
            "status": read_back_status,
            "crs": read_back_crs,
        },
        message=(
            f"[created] Standard Request created (HTTP {code})\nSR ID: **{sr_id}**\nProduct: "
            f"{software_product}\n"
            f"CRs ({len(cr_ids)}): {', '.join(str(c) for c in cr_ids[:8])}"
            f"{'...' if len(cr_ids) > 8 else ''}"
            + verify
            + f"\nVerification: {verification_status} refers only to the read-back CR ID set; "
            "it does not prove acceptance or delivery. Rejected CRs do not negate SR creation."
        ),
    )


def confirm_create_sr(confirm_token: str, conversation_id: str = "") -> SkillResult:
    """
    S12 stage two: create the SR after the user confirmed.

    Arguments:
        confirm_token : data["confirm_token"] returned by prepare_create_sr()
    """
    return cg.execute(confirm_token, conversation_id=conversation_id)
