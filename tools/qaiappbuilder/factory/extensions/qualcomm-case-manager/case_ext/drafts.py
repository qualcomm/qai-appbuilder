# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Local drafts: what the assistant prepares and the Review & submit dialog edits.

A draft never leaves this computer until the user confirms it in the dialog.
Mode ``new`` creates a case (and uploads attachments); mode ``existing`` adds a
comment and/or attachments to ``case_number``.

A draft may be **incomplete**: the assistant saves what it knows and the user fills in
the rest in the dialog (dropdowns for project, category, priority, type). Saving only
rejects values that are wrong; ``missing()`` lists what is still absent, and the strict
check (``normalize``) runs only when the user presses Check.
"""

from __future__ import annotations

import contextlib
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config
from .errors import CaseError
from .payload import (
    ALIASES,
    OPTIONAL,
    PROJECT_TYPES,
    REQUIRED,
    case_number,
    check_comment,
    email_address,
    validate_payload,
)

_ID = re.compile(r"[0-9a-f]{32}")
MAX_ATTACHMENTS = 10
MAX_LABEL = 60  # the optional name that identifies a draft (or a template) in the list


# There is no limit on the size of an attachment: the Case API document names none, a file is
# streamed (never read into memory), and the service is the one that knows what it accepts. A big
# file is only flagged, so the dialog can tell the user the upload may take a while.
BIG_FILE_BYTES = 100 * 1024 * 1024
FIELD_ORDER = (
    "subject",
    "description",
    "CustomerProjectId",
    "ProblemArea1",
    "ProblemArea2",
    "ProblemArea3",
    "priority",
    "CaseType",
    "ContactEmail",
    "AMSSDMSSBuildID",
    "CustomerTrackingNumber",
    "FieldTest",
    "TelAFReleaseID",
    "TestCase",
)


def _dir() -> Path:
    path = config.data_dir() / "drafts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path(draft_id: str) -> Path:
    if not isinstance(draft_id, str) or not _ID.fullmatch(draft_id):
        raise CaseError("Invalid draft id.")
    return _dir() / f"{draft_id}.json"


def _attachments(raw: Any) -> list[dict[str, Any]]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or len(raw) > MAX_ATTACHMENTS:
        raise CaseError(
            "attachments must be a list of at most {limit} paths.", limit=MAX_ATTACHMENTS
        )
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item.get("path") if isinstance(item, dict) else item or "").strip()
        path = Path(text).expanduser()
        if not text or not path.is_absolute():
            raise CaseError("Attachment '{path}' must be an absolute file path.", path=text[:60])
        if not path.is_file():
            raise CaseError("Attachment '{path}' is not an existing file.", path=text[:60])
        key = str(path).casefold()
        if key in seen:
            continue  # the same file picked twice is attached once
        seen.add(key)
        purpose = str(item.get("purpose") or "")[:200] if isinstance(item, dict) else ""
        result.append({"path": str(path), "size": file_size(path), "purpose": purpose})
    check_sizes(result)
    return result


def file_size(path: Path) -> int:
    """The file's size now; a file that cannot be read is reported, not guessed at."""
    try:
        return path.stat().st_size
    except OSError:
        raise CaseError(
            "Attachment '{path}' is not an existing file.", path=str(path)[:60]
        ) from None


def check_sizes(items: list[dict[str, Any]]) -> None:
    """Refuse an empty file (there is nothing to send). The size has no upper limit."""
    for item in items:
        if int(item["size"]) <= 0:
            raise CaseError("Attachment '{name}' is empty.", name=Path(item["path"]).name)


def describe(path: str) -> dict[str, Any]:
    """``{path, name, size, big}`` of a picked file, or raise a readable error."""
    p = Path(path)
    if not p.is_absolute() or not p.is_file():
        raise CaseError("Attachment '{path}' is not an existing file.", path=path[:60])
    size = file_size(p)
    return {"path": str(p), "name": p.name, "size": size, "big": size >= BIG_FILE_BYTES}


def normalize(data: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalise a COMPLETE draft. Raises CaseError with a readable reason."""
    mode = data.get("mode")
    if mode not in ("new", "existing"):
        raise CaseError("mode must be 'new' or 'existing'.")
    draft: dict[str, Any] = {"mode": mode, "attachments": _attachments(data.get("attachments"))}
    if mode == "new":
        project_type = data.get("project_type")
        if project_type not in PROJECT_TYPES:
            raise CaseError("project_type must be 'wireless-device' or 'other'.")
        draft["project_type"] = project_type
        draft["require_test_case"] = bool(data.get("require_test_case"))
        draft["fields"] = validate_payload(
            data.get("fields"), project_type, draft["require_test_case"]
        )
    else:
        draft["case_number"] = case_number(data.get("case_number"))
        comment = data.get("comment")
        if comment:
            draft["comment"] = check_comment(comment)
            draft["contact_email"] = email_address(data.get("contact_email"))
        if not draft.get("comment") and not draft["attachments"]:
            raise CaseError("An existing-case draft needs a comment or attachments.")
    return draft


def _clean_fields(raw: Any) -> dict[str, str]:
    """Keep the known case fields the user or assistant gave; drop empty values.

    Unknown names are an error (a typo must not vanish silently); empty values are simply
    "not filled in yet".
    """
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise CaseError("The case fields must be an object.")
    fields: dict[str, str] = {}
    for key, value in raw.items():
        name = ALIASES.get(key, key)
        if name not in REQUIRED | OPTIONAL:
            raise CaseError("Unsupported case field: {name}.", name=name)
        if name in fields:
            raise CaseError("Duplicate case field: {name}.", name=name)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if not isinstance(value, str):
            raise CaseError("{field} must be a nonempty string.", field=name)
        fields[name] = value
    return fields


def clean(data: dict[str, Any]) -> dict[str, Any]:
    """The draft as it is saved: wrong values are rejected, absent ones are allowed."""
    mode = data.get("mode")
    if mode not in ("new", "existing"):
        raise CaseError("mode must be 'new' or 'existing'.")
    draft: dict[str, Any] = {
        "mode": mode,
        "label": _label(data.get("label")),
        "attachments": _attachments(data.get("attachments")),
    }
    if mode == "new":
        project_type = data.get("project_type")
        if project_type not in (None, "", *PROJECT_TYPES):
            raise CaseError("project_type must be 'wireless-device' or 'other'.")
        draft["project_type"] = project_type or ""
        draft["require_test_case"] = bool(data.get("require_test_case"))
        draft["fields"] = _clean_fields(data.get("fields"))
        email = draft["fields"].get("ContactEmail")
        if email:
            email_address(email)
    else:
        number = str(data.get("case_number") or "").strip()
        draft["case_number"] = case_number(number) if number else ""
        comment = str(data.get("comment") or "")
        draft["comment"] = check_comment(comment) if comment.strip() else ""
        contact = str(data.get("contact_email") or "").strip()
        draft["contact_email"] = email_address(contact) if contact else ""
    return draft


def _label(raw: Any) -> str:
    text = " ".join(str(raw or "").split())
    if len(text) > MAX_LABEL:
        raise CaseError("The draft name must be at most {limit} characters.", limit=MAX_LABEL)
    return text


def missing(draft: dict[str, Any]) -> list[str]:
    """What still has to be filled in before the draft can be checked (field names)."""
    gaps: list[str] = []
    if draft["mode"] == "new":
        fields = draft.get("fields") or {}
        gaps += [k for k in FIELD_ORDER if k in REQUIRED and not fields.get(k)]
        if not draft.get("project_type"):
            gaps.append("project_type")
        if draft.get("project_type") == "wireless-device":
            if fields.get("ProblemArea1") in {"Modem Software", "RF Software"} and not fields.get(
                "FieldTest"
            ):
                gaps.append("FieldTest")
            if fields.get("ProblemArea2") in {
                "TelAF",
                "TelAF (Telematics Application Framework)",
            } and not fields.get("TelAFReleaseID"):
                gaps.append("TelAFReleaseID")
        if draft.get("require_test_case") and not fields.get("TestCase"):
            gaps.append("TestCase")
    else:
        if not draft.get("case_number"):
            gaps.append("case_number")
        if not draft.get("comment") and not draft.get("attachments"):
            gaps.append("comment_or_attachments")
        if draft.get("comment") and not draft.get("contact_email"):
            gaps.append("contact_email")
    return gaps


def default_tracking_number(now: float | None = None) -> str:
    """``<Case API user name>_<YYYYMMDDHHMMSSfff>`` (local time, ``fff`` = milliseconds), or
    ``""`` without an account.

    The service needs a customer tracking number (an empty one answers HTTP 500), but most people
    have no internal issue number to give. This value is unique per millisecond and says who made it
    and when; the user may replace it with the real number of their own tracking system.
    """
    user = config.read_username()
    if not user:
        return ""
    moment = datetime.fromtimestamp(now) if now is not None else datetime.now()
    stamp = moment.strftime("%Y%m%d%H%M%S") + f"{moment.microsecond // 1000:03d}"
    return f"{user}_{stamp}"


def save(data: dict[str, Any], draft_id: str = "") -> dict[str, Any]:
    if draft_id and "label" not in data:
        # the assistant re-saves a draft without knowing its name: keep the one the user gave
        with contextlib.suppress(CaseError):
            data = {**data, "label": load(draft_id).get("label", "")}
    draft = clean(data)
    if draft["mode"] == "new" and not draft["fields"].get("CustomerTrackingNumber"):
        # Never empty: keep the number this draft already had (a re-save by the assistant leaves
        # it out), else make one. A value the user typed always wins.
        kept = ""
        if draft_id:
            with contextlib.suppress(CaseError):
                kept = str(load(draft_id).get("fields", {}).get("CustomerTrackingNumber") or "")
        number = kept or default_tracking_number()
        if number:
            draft["fields"]["CustomerTrackingNumber"] = number
    draft["id"] = draft_id or uuid.uuid4().hex
    path = _path(draft["id"])
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    return with_missing(draft)


def with_missing(draft: dict[str, Any]) -> dict[str, Any]:
    return {**draft, "missing": missing(draft)}


def load(draft_id: str) -> dict[str, Any]:
    path = _path(draft_id)
    if not path.is_file():
        raise CaseError("Draft not found.")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise CaseError("The draft file could not be read.") from None


def delete(draft_id: str) -> None:
    path = _path(draft_id)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        raise CaseError("The draft file could not be read.") from None


def list_all() -> list[dict[str, Any]]:
    """Every readable draft, the most recently changed first (``updated_at`` is epoch seconds)."""
    items = []
    for path in _dir().glob("*.json"):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            updated = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not _ID.fullmatch(str(d.get("id") or "")):
            continue
        fields = d.get("fields") or {}
        items.append(
            {
                "id": d["id"],
                "mode": d.get("mode"),
                "target_case": d.get("case_number") or "" if d.get("mode") == "existing" else "",
                "label": d.get("label") or "",
                "title": fields.get("subject") or d.get("case_number") or "",
                "missing": len(missing(d)),
                "updated_at": updated,
            }
        )
    items.sort(key=lambda item: item["updated_at"], reverse=True)
    return items
