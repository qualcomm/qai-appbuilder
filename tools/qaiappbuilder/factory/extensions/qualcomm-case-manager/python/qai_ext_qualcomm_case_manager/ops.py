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

from . import config, confirm_gate, drafts, log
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


REUSE_WINDOW = 30 * 60  # a re-save with the same subject inside this time updates the same draft


def find_reusable(subject: str) -> str:
    """The id of a recent, not yet submitted new-case draft with this subject, or ''.

    The assistant may save twice (before and after asking the user for the missing values)
    and forget the draft id the first time; this keeps that from leaving two copies.
    """
    wanted = " ".join(str(subject or "").split()).casefold()
    if not wanted:
        return ""
    now = time.time()
    for item in drafts.list_all():  # newest first
        if now - float(item["updated_at"]) > REUSE_WINDOW:
            break
        if item["mode"] != "new" or " ".join(item["title"].split()).casefold() != wanted:
            continue
        if draft_status(item["id"])["status"] == "unsubmitted":
            return str(item["id"])
    return ""


def check_choices(fields: Any) -> None:
    """Refuse a project id or problem area that is not one of this account's real choices.

    Uses the cached lists (fetched once, 6 h). Without an account nothing can be checked, and
    the strict check in the dialog still runs later.
    """
    if not isinstance(fields, dict):
        return
    project = str(fields.get("CustomerProjectId") or "")
    areas = [str(fields.get(f"ProblemArea{i}") or "") for i in (1, 2, 3)]
    if not project and not any(areas):
        return
    try:
        options = form_options()
    except CaseError:
        return
    if project and project not in {p["id"] for p in options.get("projects", [])}:
        raise CaseError(
            "CustomerProjectId {value} is not a project of this account. Use the id returned "
            "by case_query projects.",
            value=project,
        )
    node: Any = options.get("problem_areas", {})
    for level, value in enumerate(areas, start=1):
        if not value:
            break
        children = list(node) if isinstance(node, dict) else list(node or [])
        if value not in children:
            raise CaseError(
                "ProblemArea{level} {value} is not valid here. Use a combination returned by "
                "case_query problem_areas.",
                level=level,
                value=value,
            )
        node = node[value] if isinstance(node, dict) else []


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
        # No duplicate search here: it downloads the whole case list on every check. The assistant
        # can look a tracking number up on request (case_query list_cases with tracking_number).
        notes.append("Checked: project, problem area combination, contact.")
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


# Storage drops a file that was not attached within 24 hours (API document 3.2.1.4), so an earlier
# upload is only resumed while it is younger than this (a little less, to be safe).
_RESUME_WINDOW = 23 * 3600

# Content-Type of an upload by file extension. The signed URL may fix the type, so a common
# one is sent instead of always "application/octet-stream"; an unknown extension falls back to it.
_CONTENT_TYPES = {
    ".txt": "text/plain",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".xml": "application/xml",
    ".html": "text/html",
    ".zip": "application/zip",
    ".gz": "application/gzip",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_DEFAULT_CONTENT_TYPE = "application/octet-stream"


def content_type_for(path: str | Path) -> str:
    return _CONTENT_TYPES.get(Path(path).suffix.lower(), _DEFAULT_CONTENT_TYPE)


def _age_seconds(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")


def _stranded_upload(number: str, name: str, size: int) -> tuple[str, Path] | None:
    """The ``FileKey`` of an earlier attempt that put this file on storage but did not finish.

    Only the last step (attach it to the case) is missing then, so it is retried with the same
    key instead of sending the file again. The receipt must be for the same case and the same
    file name and size, whichever draft it came from (a failed update is often rebuilt as a new
    draft); the newest such receipt wins. Returns ``(FileKey, receipt path)``.
    """
    paths = sorted(_receipt_dir().glob("*-upload*-*.json"), key=_age_seconds)
    for path in paths:
        r = _read_receipt(path)
        if (
            r.get("status") == "needs_reconciliation"
            and r.get("stage") == "file_uploaded"
            and r.get("CaseNumber") == number
            and r.get("file") == name
            and r.get("size") == size
            and isinstance(r.get("FileKey"), str)
            and r["FileKey"]
            and _age_seconds(path) < _RESUME_WINDOW
        ):
            return r["FileKey"], path
    return None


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
            stranded = _stranded_upload(number, name, int(att["size"]))
            if stranded is not None:
                # the file is already on storage: only attach it (never send it a second time)
                key = stranded[0]
                receipt.save(stage="file_uploaded", FileKey=key, resumed_from=stranded[1].name)
                lines.append(Msg("- {name}: already uploaded earlier, finishing the attachment", name=name))
            else:
                r = client.api("POST", f"/cases/{number}/attachments", {"filename": name})
                c = r.get("Content")
                if (
                    not isinstance(c, dict)
                    or not isinstance(c.get("FileKey"), str)
                    or not c["FileKey"]
                ):
                    raise CaseError("The upload start did not return a FileKey.", uncertain=True)
                key = c["FileKey"]
                receipt.save(stage="upload_url_received", FileKey=key)
                client.upload_bytes(c.get("PreSignedURL"), Path(att["path"]), content_type_for(name))
                receipt.save(stage="file_uploaded")
            client.finalize(number, key)
            receipt.save(status="attachment_completed", stage="completed")
            if stranded is not None:
                # the earlier attempt is settled: it must not be picked up again
                old = _read_receipt(stranded[1])
                old.update(status="attachment_completed", stage="completed", settled_by=receipt.path.name)
                with contextlib.suppress(OSError):
                    stranded[1].write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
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
            _log_upload_failure(err, receipt)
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
            _log_failure("create case", exc, receipt)
            return Result(False, _failure("Creating the case", exc, str(receipt.path)))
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
                _log_failure("add comment", exc, receipt)
                return Result(False, _failure("Adding the comment", exc, str(receipt.path)))
    failed: list[dict[str, Any]] = []
    if draft["attachments"]:
        lines.append(Msg("Attachments:"))
        failed = _upload_all(client, draft, number, lines)
    deleted = draft["mode"] == "existing" and _settle_existing(draft, comment_posted, failed)
    return Result(not failed, Lines(lines), {"case_number": number, "draft_deleted": deleted})


def _log_failure(what: str, exc: CaseError, receipt: Receipt) -> None:
    """One log line per failed write: the HTTP status and where the receipt is.

    Never the response body or any field of the draft (they may hold customer data).
    """
    status = exc.details.get("http_status", "-") if isinstance(exc.details, dict) else "-"
    log.error(
        "%s failed: http_status=%s outcome_unknown=%s receipt=%s",
        what,
        status,
        exc.uncertain,
        receipt.path,
    )


def _log_upload_failure(exc: CaseError, receipt: Receipt) -> None:
    """One log line per failed attachment. No file name, URL or response body."""
    details = exc.details
    log.error(
        "upload failed: stage=%s failure_type=%s host=%s http_status=%s receipt=%s",
        receipt.data.get("stage", "-"),
        details.get("cause") or details.get("failure_type", "-"),
        details.get("host", "-"),
        details.get("http_status", "-"),
        receipt.path,
    )


def _failure(what: str, exc: CaseError, receipt_name: str) -> Msg:
    """What failed, why, whether the outcome is known, and what the service itself said."""
    tail = (
        "The outcome is UNKNOWN: the case may already exist. Look it up (ask the assistant to "
        "search by the customer tracking number) before trying again."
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
