# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLR2004, TRY301, S310 - HTTP status ranges and a 32-char control limit are clearer inline; one raise per failure outcome; the opener is HTTPS-only (net.open_url) and the S3 host is validated

"""Qualcomm Case API client (HTTP Basic, JSON). No automatic retries."""

from __future__ import annotations

import base64
import json
import os
import re
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request

from . import config, net, quota
from .errors import CaseError, redact
from .messages import Msg
from .payload import case_number

_S3_HOST = re.compile(r"(?:[a-z0-9.-]+\.)?s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com(?:\.cn)?")


_SNIPPET_MAX = 300
UPLOAD_IDLE_TIMEOUT = 300  # seconds of silence tolerated while a file is on its way to S3

INTERNAL_ERROR_READ = (
    "The service returned an internal error. Nothing was changed. This service also answers "
    "this way when the account or password is not accepted: check the user name spelling and "
    "the password, and ask your Qualcomm TAM to confirm the account is a service account with "
    "the QCCASE_API_USER role. If it persists, give the time and these details to your TAM."
)


NETWORK_FAILED = "The network or TLS request failed; nothing was retried."
NETWORK_FAILED_NO_PROXY = (
    "The network or TLS request failed; nothing was retried. If your network needs a proxy to "
    "reach {host}, enter it in the app under App Config > Network Proxy > Proxy URL."
)
NETWORK_FAILED_PAC = (
    "The network or TLS request failed; nothing was retried. This computer finds its proxy with "
    "a script (PAC), which is not read here: enter the proxy needed for {host} in the app under "
    "App Config > Network Proxy > Proxy URL."
)


def _error_detail(raw: bytes) -> dict[str, Any]:
    """What the service said about an error: its own fields only, never the whole body.

    The Case API answers ``Message``/``Errors``; the API gateway answers
    ``errorResponse.errorMessage``. Anything else is shown as a short text snippet.
    """
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        text = raw.decode("utf-8", "replace").strip()
        return {"Body": text[:_SNIPPET_MAX]} if text else {}
    if not isinstance(body, dict):
        return {}
    found: dict[str, Any] = {k: body[k] for k in ("Message", "Errors") if k in body}
    gateway = body.get("errorResponse")
    if isinstance(gateway, dict):
        for key in ("errorCode", "errorMessage", "erorDescription", "errorDescription", "traceId"):
            if key in gateway:
                found[key] = gateway[key]
    if not found:
        found["Body"] = json.dumps(body, ensure_ascii=False)[:_SNIPPET_MAX]
    return found


def _network_error(request: Request, exc: Exception) -> CaseError:
    """A request that got no answer. The exception text may contain a whole pre-signed URL, so
    only type names and the host name are passed on."""
    host = urlsplit(request.full_url).hostname or ""
    details = {"failure_type": type(exc).__name__, "host": host}
    reason = getattr(exc, "reason", None)
    if isinstance(reason, BaseException):
        details["cause"] = type(reason).__name__
    message = NETWORK_FAILED
    if not isinstance(exc, ValueError) and not config.read_proxy_url():
        message = NETWORK_FAILED_PAC if net.uses_pac() else NETWORK_FAILED_NO_PROXY
    return CaseError(message, uncertain=True, details=details, host=host)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


class CaseClient:
    def __init__(self) -> None:
        username, password = config.read_username(), config.read_password()
        if not username or not password:
            raise CaseError(
                "The Case API account is not configured. Open Settings and save the "
                "service account user name and password."
            )
        if ":" in username or any(c in username for c in "\r\n"):
            raise CaseError("The user name cannot contain a colon or a line break.")
        token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        self._auth = "Basic " + token
        self._secrets = (password, token)
        self.timeout = config.read_timeout()

    def safe(self, value: Any) -> Any:
        return redact(value, self._secrets)

    # -- transport -----------------------------------------------------------

    def send(self, request: Request, timeout: float | None = None) -> bytes:
        try:
            with net.open_url(request, timeout or self.timeout) as response:
                if not 200 <= response.status < 300:
                    raise CaseError(
                        "Unexpected HTTP status.",
                        uncertain=True,
                        details={"http_status": response.status},
                    )
                return response.read()
        except HTTPError as exc:
            detail: dict[str, Any] = {"http_status": exc.code}
            if exc.headers and exc.headers.get("Retry-After"):
                detail["RetryAfter"] = exc.headers["Retry-After"]
            try:
                raw = exc.read()
            except (OSError, HTTPException):
                raw = b""
            finally:
                exc.close()
            detail.update(_error_detail(raw))
            if exc.code == 429:
                quota.record_limited(detail.get("RetryAfter"))
            read_only = request.get_method() == "GET"
            guidance = {
                400: "Check the fields and conditional requirements.",
                401: "The service account credentials were rejected.",
                403: "The account lacks the API role or access to the project.",
                429: "Quota exceeded: stop and follow the server's recovery guidance.",
            }.get(
                exc.code,
                INTERNAL_ERROR_READ
                if read_only
                else "Check the server state before writing again.",
            )
            raise CaseError(
                "HTTP {code}. {guidance}",
                code=exc.code,
                guidance=Msg(guidance),
                uncertain=exc.code not in {400, 401, 403, 404, 429},
                details=self.safe(detail),
            ) from None
        except CaseError:
            raise
        except (URLError, TimeoutError, OSError, HTTPException, ValueError) as exc:
            raise _network_error(request, exc) from None

    def api(self, method: str, path: str, body: Any = None) -> dict:
        data = None if body is None else _json_bytes(body)
        request = Request(
            config.API_ROOT + path,
            data=data,
            method=method,
            headers={
                "Authorization": self._auth,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        raw = self.send(request)
        try:
            response = json.loads(raw)
        except (ValueError, UnicodeError):
            raise CaseError("The API returned an unreadable response.", uncertain=True) from None
        if isinstance(response, dict):
            quota.record(response.get("RemainingAPICalls"))
        if not isinstance(response, dict) or not isinstance(response.get("IsSuccess"), bool):
            raise CaseError("The API response lacks a boolean IsSuccess.", uncertain=True)
        if not response["IsSuccess"]:
            detail = {
                k: response[k] for k in ("Message", "Errors", "RemainingAPICalls") if k in response
            }
            raise CaseError("The API rejected the operation.", details=self.safe(detail))
        return response

    def rows(self, method: str, path: str, body: Any = None) -> list[dict]:
        rows = self.api(method, path, body).get("Content")
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise CaseError("The API did not return the expected list.", uncertain=True)
        return rows

    # -- reads ---------------------------------------------------------------

    def projects(self) -> dict:
        return self.api("GET", "/customerprojects")

    def problem_areas(self) -> dict:
        return self.api("GET", "/ValidProblemAreas")

    def contacts(self, emails: list[str]) -> dict:
        return self.api("POST", "/contacts", {"ContactEmails": emails, "ActiveOnly": True})

    def list_cases(self, start: str = "", end: str = "", tracking: str = "") -> dict:
        query = {k: v for k, v in (("startDate", start), ("endDate", end)) if v}
        response = self.api("GET", "/cases" + ("?" + urlencode(query) if query else ""))
        if tracking:
            rows = response.get("Content")
            if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
                raise CaseError("The API did not return the expected case list.")
            response["Content"] = [r for r in rows if r.get("CustomerTrackingNumber") == tracking]
        return response

    def get_case(self, number: str) -> dict:
        number = case_number(number)
        response = self.api("GET", "/cases/" + number)
        content = response.get("Content")
        detail = content.get("CaseDetail") if isinstance(content, dict) else None
        if not isinstance(detail, dict) or detail.get("CaseNumber") != number:
            raise CaseError("The case detail did not confirm the requested number.", uncertain=True)
        return response

    def check_contact(self, email: str) -> None:
        rows = self.rows("POST", "/contacts", {"ContactEmails": [email], "ActiveOnly": True})
        if not any(str(r.get("Email", "")).casefold() == email.casefold() for r in rows):
            raise CaseError("ContactEmail is not an active contact for this account.")

    def check_routing(self, payload: dict) -> None:
        if not any(
            str(r.get("CustomerProjectId")) == payload["CustomerProjectId"]
            for r in self.rows("GET", "/customerprojects")
        ):
            raise CaseError("CustomerProjectId is not an active project of this account.")
        areas = self.rows("GET", "/ValidProblemAreas")
        keys = ("ProblemArea1", "ProblemArea2", "ProblemArea3")
        if not any(all(r.get(k) == payload[k] for k in keys) for r in areas):
            raise CaseError("The ProblemArea1/2/3 combination is not valid.")
        self.check_contact(payload["ContactEmail"])

    # -- attachments ---------------------------------------------------------

    def upload_bytes(self, url: Any, path: Path, content_type: str) -> None:
        if not isinstance(url, str) or any(ord(c) < 32 for c in url):
            raise CaseError("Invalid upload URL.")
        try:
            t = urlsplit(url)
            valid = bool(
                t.scheme == "https"
                and t.port in (None, 443)
                and not t.username
                and not t.password
                and not t.fragment
                and _S3_HOST.fullmatch(t.hostname or "")
                and {"Signature", "X-Amz-Signature"}.intersection(parse_qs(t.query))
            )
        except ValueError:
            valid = False
        if not valid:
            raise CaseError("The upload URL must be a signed HTTPS Amazon S3 URL from the API.")
        with Path(path).open("rb") as stream:
            request = Request(
                url,
                data=stream,
                method="PUT",
                headers={
                    "Content-Type": content_type,
                    "Content-Length": str(os.fstat(stream.fileno()).st_size),
                },
            )
            # deliberately no Case API Authorization header. The timeout is how long a single
            # network read/write may stay silent, not the whole transfer, so a big file still
            # goes through on a slow link; a stalled one fails after UPLOAD_IDLE_TIMEOUT.
            self.send(request, timeout=max(self.timeout, UPLOAD_IDLE_TIMEOUT))

    def finalize(self, number: str, key: str) -> dict:
        response = self.api("PUT", f"/cases/{number}/attachments", {"FileKey": key})
        c = response.get("Content")
        if (
            not isinstance(c, dict)
            or c.get("Status") != "Completed"
            or not isinstance(c.get("AttachmentId"), str)
            or not c["AttachmentId"].strip()
            or c.get("RelatedCaseNumber") != number
            or c.get("FileKey") != key
        ):
            raise CaseError(
                "Attachment completion was not confirmed; inspect the case.", uncertain=True
            )
        return response
