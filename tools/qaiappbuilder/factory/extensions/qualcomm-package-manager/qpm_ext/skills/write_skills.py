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
  2. the user clicks the Confirm button -> confirm_gate.execute(token) really runs it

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
import urllib.request

from .. import confirm_gate as cg, net
from ..config import QSC_BASE_URL
from ..qsc_client import QSCClient, QSCError, get_client
from .st_skills import SkillResult, _err, _handle_qsc_error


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
    Check which of the CRs are already in the SR (to avoid adding them twice).
    A failed lookup raises: "unknown" must never be mistaken for "none of them exist".
    """
    try:
        resp = client.get(f"/chipSoftware/serviceRequests/{sr_id}/changeRequests")
        existing = _st_cr_ids(resp)
        return [cid for cid in cr_ids if cid in existing]
    except QSCError as e:
        raise RuntimeError(
            f"Could not verify the current CR list of SR {sr_id}; the write was stopped: {e}"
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


# Maximum CRs per batch (the QSC API limit)
_ADD_CR_BATCH_SIZE = 30


# ------------------------------------------------------------------------------
# S11 - add CRs to an SR (two stages)
# ------------------------------------------------------------------------------
def _search_fixed(client, cr_ids, base_build):
    """
    Pre-request check: POST /chipSoftware/changeRequests/search tells whether each CR is already
    fixed in the baseline.
    Rule: only a clear Not Fixed may continue; Fixed is not requested; every other state needs a
          human review.
    Returns (status_map, error_message); status_map: {cr_id: crStatus}.
    """
    from .cr_skills import search_cr_in_build

    allst = {}
    for i in range(0, len(cr_ids), 20):  # search takes at most 20 CRs per call
        chunk = cr_ids[i : i + 20]
        res = search_cr_in_build(chunk, base_build, wait=True, client=client)
        if not res.ok:
            return {}, f"The CR inclusion check failed: {res.message}"
        rows = ((res.data or {}).get("result") or {}).get("data") or []
        for row in rows:
            cid = row.get("changeRequestId")
            if cid:
                allst.setdefault(int(cid), []).append(
                    row.get("crStatus") or row.get("status") or ""
                )
    # One CR can come back as several rows (per image): it is Fixed only when every row is Fixed
    # (otherwise the first non-Fixed status wins)
    status = {}
    for cid, sts in allst.items():
        status[cid] = (
            "Fixed" if all(x == "Fixed" for x in sts) else next(x for x in sts if x != "Fixed")
        )
    return status, ""


def prepare_add_cr_to_sr(
    sr_id: int,
    cr_ids: list[int],
    client: QSCClient | None = None,
    base_build: str | None = None,
    conversation_id: str = "",
) -> SkillResult:
    """
    S11 stage one: prepare adding CRs to an SR and return the confirmation text.

    Arguments:
        sr_id  : Standard Request ID
        cr_ids : the CR IDs to add
                 at most 30 per batch (a hard QSC API limit);
                 more are split automatically, every batch registers its own confirm_token and is
                 confirmed one by one.

    The returned data holds:
        {
          "confirm_token": "a3b2c1",   # used by confirm_add_cr_to_sr()
          "sr_id": "<SR_ID>",
          "cr_ids": ["<CR_ID>"],
          "already_in_sr": [],         # CRs already in the SR (skipped)
          "to_add": ["<CR_ID>"],       # CRs that will really be added
          "batch_index": 0,            # the current batch (0-based)
          "batch_total": 1,            # number of batches
        }
    """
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
    status_map, err = _search_fixed(c, [int(x) for x in cr_ids], base_build)
    if err:
        return _err(err)
    unresolved = {
        int(cid): status_map.get(int(cid), "No result")
        for cid in cr_ids
        if status_map.get(int(cid)) not in {"Fixed", "Not Fixed"}
    }
    if unresolved:
        return _err(
            "The CR inclusion check did not give a clear Not Fixed; stopped to avoid a wrong "
            "submission. "
            f"Review these results first: {unresolved}"
        )
    fixed_ids = [cid for cid in cr_ids if status_map.get(int(cid)) == "Fixed"]
    cr_ids = [cid for cid in cr_ids if cid not in fixed_ids]
    if not cr_ids:
        return SkillResult(
            ok=True,
            data={"sr_id": sr_id, "fixed": fixed_ids, "to_add": [], "status": status_map},
            message=(
                "Every CR is already Fixed in the baseline; nothing to add:\n"
                + "\n".join(f"  - CR {cid}" for cid in fixed_ids)
            ),
        )

    # Which CRs are already in the SR?
    try:
        already_in_sr = _verify_cr_not_in_sr(c, sr_id, cr_ids)
    except RuntimeError as e:
        return _err(str(e))
    to_add = [cid for cid in cr_ids if cid not in already_in_sr]

    if not to_add:
        return SkillResult(
            ok=True,
            data={"sr_id": sr_id, "cr_ids": cr_ids, "already_in_sr": already_in_sr, "to_add": []},
            message=(
                f"Every CR is already in SR {sr_id}; nothing to add:\n"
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
    if already_in_sr:
        skip_note = (
            "\n\n> [info] These CRs are already in the SR and will be skipped:\n"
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
        f"**Target SR**: `{sr_id}`\n\n"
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
            f"Add CRs to SR {sr_id} (batch {batch_idx + 1}/{batch_total}, {len(batch)} CR(s))"
        ),
        summary=summary,
        execute_fn=_execute,
        conversation_id=conversation_id,
    )

    return SkillResult(
        ok=True,
        data={
            "confirm_token": ctx.token,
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


def _do_add_cr_to_sr(
    client: QSCClient,
    sr_id: int,
    cr_ids: list[int],
    all_batches: list[list[int]] | None = None,
    batch_idx: int = 0,
) -> SkillResult:
    """
    S11 the real run: POST the CRs, wait 5 seconds, then verify (up to 3 retries).
    Called by confirm_gate.execute(); never exposed to the chat.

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
        )
    except QSCError as e:
        return _handle_qsc_error(e, f"adding CRs to SR {sr_id}")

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
            ok=True,
            data={"sr_id": sr_id, "cr_ids": cr_ids, "resp": resp},
            message=(
                f"[submitted] {len(cr_ids)} CR(s) were submitted to SR {sr_id}.\n"
                f"[!] The verification read-back through the QSC Public API failed ({last_exc}); "
                f"the submission is NOT yet verified. Check in QSC later and do not resubmit "
                f"automatically.\n"
                f"CRs: {', '.join(str(c) for c in cr_ids)}"
            ),
        )

    if missing:
        return SkillResult(
            ok=False,
            data={"sr_id": sr_id, "cr_ids": cr_ids, "missing": missing, "resp": resp},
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
        f"SR {sr_id}:\n" + "\n".join(f"  - CR {cid}" for cid in cr_ids)
    )

    all_batches = all_batches or [cr_ids]
    next_idx = batch_idx + 1
    if next_idx < len(all_batches):
        next_batch = all_batches[next_idx]
        success_msg += (
            f"\n\n[batches] Batch {next_idx + 1}/{len(all_batches)} ({len(next_batch)} CR(s)) is "
            f"still to do."
            f"\nCall prepare_add_cr with the remaining CR list to continue:\n"
            f"  CRs: {next_batch}"
        )

    return SkillResult(
        ok=True,
        data={
            "sr_id": sr_id,
            "cr_ids": cr_ids,
            "resp": resp,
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
    status_map, err = _search_fixed(c, cr_ids, base_build)
    if err:
        return _err(err)
    unresolved = {
        cid: status_map.get(cid, "No result")
        for cid in cr_ids
        if status_map.get(cid) not in {"Fixed", "Not Fixed"}
    }
    if unresolved:
        return _err(
            "The CR inclusion check did not give a clear Not Fixed; stopped to avoid a wrong "
            "submission. "
            f"Review these results first: {unresolved}"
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

    def _execute():
        return _do_create_sr(c, software_product, cr_ids, comments, software_product_family)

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


def _do_create_sr(
    client: QSCClient,
    software_product: str,
    cr_ids: list[int],
    comments: str = "",
    family: str | None = None,
) -> SkillResult:
    """
    S12 the real run: POST /chipSoftware/standardRequests (public API, 201 Created).
    Called by confirm_gate.execute().

    Note: creating is not idempotent, so exactly ONE request is sent and it is NEVER retried
    automatically (QSCClient retries 5xx / network errors, which could create it twice).
    After a timeout / 5xx - "unknown whether it was created" - check with list_my_srs first and only
    then decide to resubmit.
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
        with net.open_url(req, timeout=60) as resp:
            code = resp.status
            raw = resp.read().decode("utf-8", errors="replace")
            loc = resp.headers.get("Location", "")
            data = _json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        if e.code >= 500:
            return SkillResult(
                ok=False,
                message=(
                    f"Creating the SR returned HTTP {e.code}; **it is unknown whether it was "
                    f"created**: {body[:200]}\n"
                    "First check whether a new SR appeared (list your own SRs); resubmit only "
                    "after confirming none exists, to avoid creating it twice."
                ),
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
        return SkillResult(
            ok=False,
            message=(
                f"A network error occurred while creating the SR: {e}. **It is unknown whether it "
                f"was created**; first check whether a new SR appeared (list your own SRs), then "
                f"decide whether to resubmit."
            ),
        )

    sr_id = data.get("standardRequestId") or (loc.rsplit("/", 1)[-1] if loc else "")
    # Read back after the write
    verify = ""
    if sr_id:
        try:
            d = client.get(f"/chipSoftware/standardRequests/{sr_id}")
            got = [
                x.get("changeRequestNumber") or x.get("changeRequestId")
                for x in (d.get("changeRequests") or [])
            ]
            miss = [c for c in cr_ids if c not in got]
            verify = f"\nRead-back: status {d.get('status')}, {len(got)} CR(s)" + (
                f", missing {miss}" if miss else ", matches what was submitted"
            )
        except QSCError as e:
            verify = (
                f"\nRead-back failed: {str(e)[:120]} "
                "(the SR was created; check it on the QPM web page)"
            )
    return SkillResult(
        ok=True,
        data={
            "sr_id": sr_id,
            "http_status": code,
            "software_product": software_product,
            "resp": data,
        },
        message=(
            f"[created] Standard Request created (HTTP {code})\nSR ID: **{sr_id}**\nProduct: "
            f"{software_product}\n"
            f"CRs ({len(cr_ids)}): {', '.join(str(c) for c in cr_ids[:8])}"
            f"{'...' if len(cr_ids) > 8 else ''}" + verify
        ),
    )


def confirm_create_sr(confirm_token: str, conversation_id: str = "") -> SkillResult:
    """
    S12 stage two: create the SR after the user confirmed.

    Arguments:
        confirm_token : data["confirm_token"] returned by prepare_create_sr()
    """
    return cg.execute(confirm_token, conversation_id=conversation_id)
