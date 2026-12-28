# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLR0912, PLR2004 - one flat list of documented field rules reads better than split helpers; 75 is the documented Build ID limit

"""Local validation of case fields (80-PM935-1 Rev. H)."""

from __future__ import annotations

import re
from typing import Any

from .errors import CaseError

REQUIRED = {
    "subject",
    "description",
    "CustomerProjectId",
    "priority",
    "ProblemArea1",
    "ProblemArea2",
    "ProblemArea3",
    "CaseType",
    "ContactEmail",
    "AMSSDMSSBuildID",
    # Rev. H lists this as optional, but a create without it returns HTTP 500 (confirmed in testing).
    "CustomerTrackingNumber",
}
OPTIONAL = {"FieldTest", "TelAFReleaseID", "TestCase"}
ALIASES = {"Subject": "subject", "Description": "description", "Priority": "priority"}
CASE_TYPES = {
    "General Query",
    "Bug/Issue",
    "Tuning/Optimization",
    "Feature Availability/Request",
}
# Rev. H misspells the highest priority; the server's real spelling is unconfirmed.
PRIORITIES = {
    "1 - Critical",
    "1 - Crititcal",
    "2 - High",
    "3 - Medium",
    "4 - Low",
    "Escalate To TAM",
}
PROJECT_TYPES = {"wireless-device", "other"}
COMMENT_MAX = 4000  # bytes of UTF-8, not characters: a Chinese character takes three

# What the dialog's dropdowns offer, in display order: the five values the document defines
# for ``priority`` (Rev. H, 3.1.2.2 / 3.1.8.2), written as in its JSON request example
# (``"4 - Low"``, a plain hyphen) and with the document's own spelling of the top level.
# The parameter table prints the dash as an en dash, which is typographic; the example is
# what goes on the wire. Both spellings of the top level are validated (``PRIORITIES`` also
# takes ``1 - Critical``): which one the service really wants is unconfirmed, so a draft that
# carries either is not rejected.
PRIORITY_CHOICES = ("1 - Crititcal", "2 - High", "3 - Medium", "4 - Low", "Escalate To TAM")
CASE_TYPE_CHOICES = (
    "General Query",
    "Bug/Issue",
    "Tuning/Optimization",
    "Feature Availability/Request",
)


def require_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CaseError("{field} must be a nonempty string.", field=field)
    return value


def case_number(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value):
        raise CaseError("CaseNumber must be a digit string; preserve leading zeros.")
    return value


def email_address(value: Any) -> str:
    require_text(value, "ContactEmail")
    if not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", value):
        raise CaseError("ContactEmail must contain one email address.")
    return value


def validate_payload(data: Any, project_type: str, require_test_case: bool = False) -> dict:
    if not isinstance(data, dict):
        raise CaseError("The case fields must be an object.")
    result: dict[str, str] = {}
    for key, value in data.items():
        name = ALIASES.get(key, key)
        if name not in REQUIRED | OPTIONAL:
            raise CaseError("Unsupported case field: {name}.", name=name)
        if name in result:
            raise CaseError("Duplicate case field: {name}.", name=name)
        result[name] = require_text(value, name)
    missing = REQUIRED - result.keys()
    if missing:
        raise CaseError("Missing required fields: {fields}", fields=", ".join(sorted(missing)))
    if result["CaseType"] not in CASE_TYPES:
        raise CaseError("CaseType is not a documented value.")
    if result["priority"] not in PRIORITIES:
        raise CaseError("priority is not a documented candidate.")
    if len(result["AMSSDMSSBuildID"]) > 75:
        raise CaseError("AMSSDMSSBuildID exceeds 75 characters; do not truncate it.")
    email_address(result["ContactEmail"])
    if project_type not in PROJECT_TYPES:
        raise CaseError("Confirm the customer project type (wireless-device or other).")
    conditional: set[str] = set()
    if project_type == "wireless-device":
        if result["ProblemArea1"] in {"Modem Software", "RF Software"}:
            conditional.add("FieldTest")
        if result["ProblemArea2"] in {"TelAF", "TelAF (Telematics Application Framework)"}:
            conditional.add("TelAFReleaseID")
    if require_test_case:
        conditional.add("TestCase")
    if conditional - result.keys():
        raise CaseError(
            "Missing conditional fields: {fields}",
            fields=", ".join(sorted(conditional - result.keys())),
        )
    return result


def check_comment(text: Any) -> str:
    require_text(text, "Comment")
    # the service stores a comment in a field limited by bytes and answers a bare HTTP 400 beyond it
    size = len(text.encode("utf-8"))
    if size > COMMENT_MAX:
        raise CaseError(
            "Comment is {size} bytes; the limit is 4,000 bytes (UTF-8), about 1,300 Chinese "
            "characters. Shorten it or use an attachment instead.",
            size=size,
        )
    return text
