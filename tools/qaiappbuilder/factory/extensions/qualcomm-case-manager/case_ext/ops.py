# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLR2004, TRY301 - a contact-list cap of 10; one raise per failure outcome

"""Operations: read-only queries, and the checked/confirmed writes of a draft."""

from __future__ import annotations

import contextlib
import json
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from . import config, confirm_gate, drafts
from .client import CaseClient
from .confirm_gate import Result
from .errors import CaseError
from .messages import Lines, Msg
from .payload import case_number, email_address
from .receipt import Receipt

QUERY_INTENTS = ("projects", "problem_areas", "contacts", "list_cases", "get_case", "receipts")


# -- read-only queries (the assistant's tool) --------------------------------------


def _date(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        if date.fromisoformat(text).isoformat() == text:
            return text
    except ValueError:
        pass
    raise CaseError("{name} must use YYYY-MM-DD.", name=name)


def query(intent: str, params: dict[str, Any]) -> dict[str, Any]:
    if intent == "receipts":
        return {
            "receipts": [
                {
                    k: v
                    for k, v in _read_receipt(p).items()
                    if k in ("operation", "status", "stage", "CaseNumber", "verified", "error")
                }
                | {"file": p.name}
                for p in sorted(_receipt_dir().glob("*.json"))[-30:]
            ]
        }
    client = CaseClient()
    if intent == "projects":
        response = client.projects()
    elif intent == "problem_areas":
        response = client.problem_areas()
    elif intent == "contacts":
        emails = params.get("emails")
        if isinstance(emails, str):
            emails = [emails]
        if not isinstance(emails, list) or not emails or len(emails) > 10:
            raise CaseError("emails must be a list of 1-10 addresses.")
        response = client.contacts([email_address(e) for e in emails])
    elif intent == "list_cases":
        start, end = (
            _date(params.get("start_date"), "start_date"),
            _date(params.get("end_date"), "end_date"),
        )
        if end and not start:
            raise CaseError("end_date requires start_date.")
        if start and end and start > end:
            raise CaseError("start_date must not be later than end_date.")
        response = client.list_cases(start, end, str(params.get("tracking_number") or ""))
    elif intent == "get_case":
        response = client.get_case(str(params.get("case_number") or ""))
    else:
        raise CaseError("Unknown intent. Use one of: " + ", ".join(QUERY_INTENTS))
    return client.safe(response)


# -- the form's dropdown choices -----------------------------------------------------------

_OPTIONS_TTL = 6 * 3600  # the lists change rarely; the daily quota is 500 calls


def _options_file() -> Path:
    return config.data_dir() / "options.json"


def _build_options(client: CaseClient) -> dict[str, Any]:
    """Projects and the problem-area tree (PA1 -> PA2 -> PA3) for the form's dropdowns."""
    projects = [
        {
            "id": str(r.get("CustomerProjectId") or ""),
            "name": str(r.get("CustomerProjectName") or ""),
        }
        for r in client.rows("GET", "/customerprojects")
        if r.get("CustomerProjectId")
    ]
    tree: dict[str, dict[str, list[str]]] = {}
    for row in client.rows("GET", "/ValidProblemAreas"):
        a1, a2, a3 = (row.get(f"ProblemArea{i}") for i in (1, 2, 3))
        if a1 and a2 and a3:
            leaves = tree.setdefault(str(a1), {}).setdefault(str(a2), [])
            if str(a3) not in leaves:
                leaves.append(str(a3))
    return {"projects": projects, "problem_areas": tree}


def form_options(*, refresh: bool = False) -> dict[str, Any]:
    """Choices for the dialog's dropdowns, cached on disk for a few hours.

    Needs the account (two read calls); a cached copy is returned without any call.
    """
    path = _options_file()
    if not refresh:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - float(cached.get("fetched_at", 0)) < _OPTIONS_TTL:
                return {**cached, "cached": True}
        except (OSError, ValueError, TypeError):
            pass
    options = _build_options(CaseClient())
    options["fetched_at"] = time.time()
    # a cache that cannot be written only costs a later call
    with contextlib.suppress(OSError):
        path.write_text(json.dumps(options, ensure_ascii=False), encoding="utf-8")
    return {**options, "cached": False}


def test_connection() -> dict[str, Any]:
    client = CaseClient()
    response = client.projects()
    rows = response.get("Content")
    return {
        "ok": True,
        "projects": len(rows) if isinstance(rows, list) else 0,
        "remaining_api_calls": response.get("RemainingAPICalls"),
    }


# -- receipts -------------------------------------------------------------------------


def _receipt_dir() -> Path:
    path = config.data_dir() / "receipts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_receipt(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _receipt_path(draft_id: str, name: str) -> Path:
    """A receipt file of one attempt. The time and a random part make every attempt its own file,
    so a failed attempt is kept for the record and never blocks the next one."""
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    return _receipt_dir() / f"{draft_id}-{name}-{stamp}.json"


def _created(draft_id: str) -> dict[str, Any] | None:
    """The receipt of the attempt that created a case from this draft, or None.

    This is the one thing that makes a draft "submitted": the service returned a case number.
    Every other outcome (rejected, timed out, no number returned) leaves the draft unsubmitted.
    """
    for path in sorted(_receipt_dir().glob(f"{draft_id}-create-*.json")):
        receipt = _read_receipt(path)
        if receipt.get("status") == "created" and receipt.get("CaseNumber"):
            return receipt
    return None


def draft_status(draft_id: str) -> dict[str, str]:
    """``submitted`` (a case number came back) or ``unsubmitted``; ``case`` is that number."""
    receipt = _created(draft_id)
    if receipt is None:
        return {"status": "unsubmitted", "case": ""}
    return {"status": "submitted", "case": str(receipt["CaseNumber"])}


def list_drafts(
    *, offset: int = 0, limit: int = 10, status: str = "all", query: str = ""
) -> dict[str, Any]:
    """One page of drafts, newest change first, filtered by status and by a text in the name.

    ``counts`` covers all drafts (not just the filter) so the tabs can show their numbers.
    """
    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    items = [{**d, **draft_status(d["id"])} for d in drafts.list_all()]
    counts = {"all": len(items)}
    for name in ("unsubmitted", "submitted"):
        counts[name] = sum(1 for d in items if d["status"] == name)
    if status in counts and status != "all":
        items = [d for d in items if d["status"] == status]
    needle = query.strip().casefold()
    if needle:
        items = [
            d
            for d in items
            if needle in f"{d['label']} {d['title']} {d['case']} {d['target_case']}".casefold()
        ]
    page = items[offset : offset + limit]
    return {
        "drafts": page,
        "total": len(items),
        "has_more": offset + len(page) < len(items),
        "counts": counts,
    }


# -- prepare (checks only; changes nothing on the server) --------------------------------


def _summary(draft: dict[str, Any]) -> Lines:
    lines: list[Any] = []
    if draft["mode"] == "new":
        f = draft["fields"]
        lines += [Msg("New case: {subject}", subject=f["subject"]), ""]
        for key in (
            "CustomerProjectId",
            "ProblemArea1",
            "ProblemArea2",
            "ProblemArea3",
            "CaseType",
            "priority",
            "ContactEmail",
            "AMSSDMSSBuildID",
            "CustomerTrackingNumber",
            "FieldTest",
            "TelAFReleaseID",
            "TestCase",
        ):
            if key in f:
                lines.append(f"{key}: {f[key]}")
        lines += ["", Msg("Description:"), f["description"]]
    else:
        lines.append(Msg("Add to existing case {number}", number=draft["case_number"]))
        if draft.get("comment"):
            lines += [
                "",
                Msg("Comment ({email}):", email=draft["contact_email"]),
                draft["comment"],
            ]
    if draft["attachments"]:
        lines += ["", Msg("Attachments:")]
        lines += [
            Msg("- {path} ({size} bytes)", path=a["path"], size=a["size"])
            if not a["purpose"]
            else Msg(
                "- {path} ({size} bytes) - {purpose}",
                path=a["path"],
                size=a["size"],
                purpose=a["purpose"],
            )
            for a in draft["attachments"]
        ]
    return Lines(lines)


def prepare(draft_id: str) -> dict[str, Any]:
    """Validate the draft against the server (reads only) and register a confirmation."""
    draft = drafts.load(draft_id)
    draft = drafts.normalize(draft) | {"id": draft["id"]}  # re-check files still exist
    _refuse_if_submitted(draft)
    client = CaseClient()
    notes: list[str] = []
    if draft["mode"] == "new":
        client.check_routing(draft["fields"])
        tracking = draft["fields"].get("CustomerTrackingNumber")
        if tracking:
            same = [
                r
                for r in client.rows("GET", "/cases")
                if r.get("CustomerTrackingNumber") == tracking
            ]
            if same:
                nums = ", ".join(str(r.get("CaseNumber")) for r in same)
                raise CaseError(
                    "A case with this CustomerTrackingNumber already exists: {numbers}.",
                    numbers=nums,
                )
        notes.append("Checked: project, problem area combination, contact, tracking number.")
    else:
        client.get_case(draft["case_number"])
        if draft.get("comment"):
            client.check_contact(draft["contact_email"])
        notes.append("Checked: the case exists and the contact is active.")
    operation = (
        Msg("Create case")
        if draft["mode"] == "new"
        else Msg("Update case {number}", number=draft["case_number"])
    )
    summary = Lines([_summary(draft), "", *(Msg(n) for n in notes)])
    item = confirm_gate.prepare(operation, summary, lambda: _execute(draft))
    return {
        "token": item.token,
        "operation": item.operation,
        "summary": item.summary,
        "expires_in": item.remaining_seconds,
    }


def _refuse_if_submitted(draft: dict[str, Any]) -> None:
    """A draft that already became a case is not sent again (it would open a second case)."""
    if draft["mode"] != "new":
        return
    receipt = _created(draft["id"])
    if receipt is not None:
        raise CaseError(
            "This draft was already submitted as case {number}. It cannot be sent again; "
            "use New from this template to open another case.",
            number=receipt["CaseNumber"],
        )


# -- execute (only from the confirmed dialog) ----------------------------------------------


def _upload_all(
    client: CaseClient, draft: dict[str, Any], number: str, lines: list[Any]
) -> list[dict[str, Any]]:
    """Upload every attachment; return the ones that did not go through."""
    failed: list[dict[str, Any]] = []
    for index, att in enumerate(draft["attachments"], 1):
        name = Path(att["path"]).name
        try:
            # the file may have changed since the check: look again right before sending
            now = drafts.file_size(Path(att["path"]))
            if now != att["size"]:
                raise CaseError(
                    "Attachment '{name}' changed after the check ({old} -> {new} bytes); "
                    "check the draft again.",
                    name=name,
                    old=att["size"],
                    new=now,
                )
            drafts.check_sizes([{**att, "size": now}])
            receipt = Receipt(
                _receipt_path(draft["id"], f"upload{index}"),
                "upload",
                {"CaseNumber": number, "file": name, "size": att["size"]},
            )
        except CaseError as exc:
            lines.append(Msg("- {name}: skipped ({reason})", name=name, reason=exc))
            failed.append(att)
            continue
        try:
            r = client.api("POST", f"/cases/{number}/attachments", {"filename": name})
            c = r.get("Content")
            if not isinstance(c, dict) or not isinstance(c.get("FileKey"), str) or not c["FileKey"]:
                raise CaseError("The upload start did not return a FileKey.", uncertain=True)
            key = c["FileKey"]
            receipt.save(stage="upload_url_received", FileKey=key)
            client.upload_bytes(
                c.get("PreSignedURL"), Path(att["path"]), "application/octet-stream"
            )
            receipt.save(stage="file_uploaded")
            client.finalize(number, key)
            receipt.save(status="attachment_completed", stage="completed")
            lines.append(Msg("- {name}: attached", name=name))
        except (CaseError, OSError) as exc:
            err = (
                exc
                if isinstance(exc, CaseError)
                else CaseError("Local file error.", uncertain=True)
            )
            receipt.save(
                status="needs_reconciliation"
                if err.uncertain or receipt.data.get("stage")
                else "rejected",
                error=client.safe(err.result()),
            )
            lines.append(
                Msg(
                    "- {name}: FAILED ({reason}). Receipt {receipt}; the case is kept.",
                    name=name,
                    reason=err,
                    receipt=receipt.path.name,
                )
            )
            failed.append(att)
    return failed


def _settle_existing(
    draft: dict[str, Any], comment_posted: bool, failed: list[dict[str, Any]]
) -> bool:
    """An existing-case draft is not kept: it is deleted once everything went through.

    When something failed it stays, trimmed to what is still to do, so trying again neither
    posts the comment a second time nor uploads a file that already arrived.
    Returns True when the draft was deleted.
    """
    if not failed:
        drafts.delete(draft["id"])
        return True
    with contextlib.suppress(CaseError):
        stored = drafts.load(draft["id"])
        stored["attachments"] = [
            {"path": a["path"], "purpose": a.get("purpose", "")} for a in failed
        ]
        if comment_posted:
            stored["comment"] = ""
        drafts.save(stored, draft["id"])
    return False


def _execute(draft: dict[str, Any]) -> Result:
    client = CaseClient()
    lines: list[Any] = []
    comment_posted = False
    if draft["mode"] == "new":
        try:
            _refuse_if_submitted(draft)  # two checks of one draft must not make two cases
        except CaseError as exc:
            return Result(False, exc)  # rendered in the dialog's language like any message
        receipt = Receipt(
            _receipt_path(draft["id"], "create"), "create", {"subject": draft["fields"]["subject"]}
        )
        try:
            response = client.api("POST", "/cases", draft["fields"])
            try:
                number = case_number(response.get("Content"))
            except CaseError:
                raise CaseError(
                    "The create response held no valid case number.", uncertain=True
                ) from None
        except CaseError as exc:
            receipt.save(
                status="needs_reconciliation" if exc.uncertain else "rejected",
                error=client.safe(exc.result()),
            )
            return Result(False, _failure("Creating the case", exc, receipt.path.name))
        receipt.save(
            status="created",
            CaseNumber=number,
            RemainingAPICalls=response.get("RemainingAPICalls"),
            verified=False,
        )
        lines.append(Msg("Case created: {number}", number=number))
        try:
            client.get_case(number)
            receipt.save(verified=True)
            lines.append(Msg("Read back from the server: confirmed."))
        except CaseError as exc:
            receipt.save(verification_error=client.safe(exc.result()))
            lines.append(
                Msg("Read back from the server: NOT verified yet (the case number was returned).")
            )
    else:
        number = draft["case_number"]
        if draft.get("comment"):
            receipt = Receipt(
                _receipt_path(draft["id"], "comment"), "comment", {"CaseNumber": number}
            )
            try:
                client.api(
                    "POST",
                    f"/cases/{number}/comments",
                    {"ContactEmail": draft["contact_email"], "Comment": draft["comment"]},
                )
                receipt.save(status="comment_posted")
                comment_posted = True
                lines.append(Msg("Comment added to case {number}.", number=number))
            except CaseError as exc:
                receipt.save(
                    status="needs_reconciliation" if exc.uncertain else "rejected",
                    error=client.safe(exc.result()),
                )
                return Result(False, _failure("Adding the comment", exc, receipt.path.name))
    failed: list[dict[str, Any]] = []
    if draft["attachments"]:
        lines.append(Msg("Attachments:"))
        failed = _upload_all(client, draft, number, lines)
    deleted = draft["mode"] == "existing" and _settle_existing(draft, comment_posted, failed)
    return Result(not failed, Lines(lines), {"case_number": number, "draft_deleted": deleted})


def _failure(what: str, exc: CaseError, receipt_name: str) -> Msg:
    """What failed, why, whether the outcome is known, and what the service itself said."""
    tail = (
        "The outcome is UNKNOWN: check the case on the server before trying again."
        if exc.uncertain
        else "Nothing was created or changed."
    )
    detail = json.dumps(exc.details, ensure_ascii=False) if exc.details else ""
    return Msg(
        "{what} failed: {reason}. {tail} Receipt: {receipt}. {detail}",
        what=Msg(what),
        reason=exc,
        tail=Msg(tail),
        receipt=receipt_name,
        detail=detail,
    )
