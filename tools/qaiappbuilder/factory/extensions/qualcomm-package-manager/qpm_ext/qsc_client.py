# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: BLE001, PLR0912, PLR0915, PLR2004, PLW0603, S310 - ported runtime: HTTP status codes and small limits read better inline; a process-wide client singleton; a skill turns any failure into an ok=False result; net.open_url only opens https:// URLs; one branch per outcome; ported linear flow

"""
qsc_client.py - HTTP client for the QSC Public API
================================================

This is the only network layer of the extension. Every skill calls it
and never touches urllib directly.

Design
--------
1. **No third-party dependency**: plain stdlib urllib.
2. **Transparent authentication**: callers never deal with headers.
3. **Transparent paging**: list endpoints are merged into one complete list.
4. **Transparent retries**: 429 / 5xx are retried with exponential back-off.
5. **Clear errors**: named exceptions tell "key expired", "rate limited" and
   "bad parameter" apart, so the layer above can give different advice
   instead of a flat "request failed".

Filter syntax (pending verification)
------------------------------------
The Usage Guide documents repeated filter parameters in field=value format.
This port retains its previously used colon/comma syntax pending read-only verification
of this discrepancy; neither syntax is declared universally correct.

Legacy modifiers retained by this port (not verified here):
    field:value          exact match
    field:value_cnt      contains
    field:value_gt       greater than
    field:value_lt       less than

build_filter() in this module builds the filter string;
callers pass a dict and never assemble the string by hand.

Authentication (QSC Public API)
--------------------------
Authorization: <api-key>          <- the raw key, not "Bearer xxx"
X-QCOM-TokenType: apikey
X-QCOM-AppName: QPMSkill
X-QCOM-ClientType: App
X-QCOM-TracingId: <uuid4>         <- random per request, for tracing

Exception hierarchy
--------
QSCError                  base class
  +-- QSCAuthError        401 - the key is invalid or expired
  +-- QSCForbiddenError   403 - no permission
  +-- QSCNotFoundError    404 - the resource does not exist
  +-- QSCRateLimitError   429 - rate limit exceeded (still failing after retries)
  +-- QSCClientError      4xx (other) - bad request parameters
  +-- QSCServerError      5xx - server error (still failing after retries)
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from . import log, net
from .config import (
    QSC_APP_NAME,
    QSC_BASE_URL,
    QSC_CLIENT_TYPE,
    QSC_TOKEN_TYPE,
    RETRY_BACKOFF_BASE,
    read_api_key,
    read_max_retries,
    read_timeout,
)

# ------------------------------------------------------------------------------
# What the server said
# ------------------------------------------------------------------------------
_SERVER_TEXT_MAX = 300
_TRACE_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")


_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _clean(text: str) -> str:
    """One line, no control characters, no URLs, bounded: safe to show and to log.

    A gateway error can quote the backend URL it called (a 404 from cr search names an internal
    host); that address means nothing to the user and must not leave through the chat.
    """
    flat = "".join(ch if ch.isprintable() else " " for ch in text)
    flat = _URL_RE.sub("<internal endpoint>", flat)
    return " ".join(flat.split())[:_SERVER_TEXT_MAX]


def server_fields(body: str) -> tuple[str, str]:
    """``(message, traceId)`` from a QSC error body, or ``("", "")``.

    Only these two fields are read; nothing else of the body is passed on (it is not trusted:
    it may carry anything the server or a gateway put there).
    """
    try:
        data = json.loads(body) if body and body.strip() else None
    except ValueError:
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    message = data.get("message")
    trace = data.get("traceId")
    text = _clean(message) if isinstance(message, str) else ""
    trace_id = trace if isinstance(trace, str) and _TRACE_ID_RE.fullmatch(trace) else ""
    return text, trace_id


# ------------------------------------------------------------------------------
# Exceptions
# ------------------------------------------------------------------------------
class QSCError(Exception):
    """Base class of every failed QSC API call."""

    def __init__(self, message: str, status_code: int = 0, body: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.body = body  # raw response body, for debugging
        self.server_message, self.trace_id = server_fields(body)

    def __str__(self) -> str:
        # Every place that prints the error (`{e}`, `str(e)`) also shows what QSC said, so the
        # server's own message and traceId are never lost on the way to the user.
        base = super().__str__()
        said = self.server_text()
        if said and said not in base:
            base = f"{base} {said}".strip()
        if self.status_code:
            return f"[HTTP {self.status_code}] {base}"
        return base

    def server_text(self) -> str:
        """What QSC itself said: its message and trace id, or "" when it said nothing usable."""
        parts = []
        if self.server_message:
            parts.append(f'QSC said: "{self.server_message}"')
        if self.trace_id:
            parts.append(f"traceId: {self.trace_id}")
        return " ".join(parts)


class QSCAuthError(QSCError):
    """401 - the API key is invalid or expired. A new key is needed."""


class QSCForbiddenError(QSCError):
    """403 - no permission to access the resource."""


class QSCNotFoundError(QSCError):
    """404 - the resource does not exist (wrong ST/SR/CR number?)."""


class QSCRateLimitError(QSCError):
    """429 - the API rate limit was exceeded and retrying did not help."""


class QSCClientError(QSCError):
    """4xx (other than 401/403/404/429) - bad request parameters."""


class QSCServerError(QSCError):
    """5xx - server error that persisted after retries."""


# ------------------------------------------------------------------------------
# filter builder
# ------------------------------------------------------------------------------
def build_filter(conditions: dict[str, str]) -> str:
    """
    Build the QSC API filter string from a {field: value} dict.

    Syntax: field:value, several conditions separated by commas.
    Legacy syntax retained pending verification against documented repeated field=value filters.

    Example:
        build_filter({"requester": "<USER_ID>", "softwareProduct": "<SOFTWARE_PRODUCT>"})
        -> "requester:<USER_ID>,softwareProduct:<SOFTWARE_PRODUCT>"

    A condition with a modifier carries it in the value:
        build_filter({"requestDate": "2024-01-01_gt"})
        -> "requestDate:2024-01-01_gt"
    """
    if not conditions:
        return ""
    return ",".join(f"{k}:{v}" for k, v in conditions.items())


# ------------------------------------------------------------------------------
# Per-endpoint fallback hints
# ------------------------------------------------------------------------------
# endpoint path prefix -> advice when it keeps failing
# Convention: "retry with back-off -> per-endpoint fallback -> stop and report after 30 minutes"
_ENDPOINT_FALLBACK: dict[str, str] = {
    "/softwarerequest": "Listing SRs: look at the SR status on the QPM web page instead",
    "/serviceRequests": "ST/build lookups: find the ST on the QPM web page by hand",
    "/changeRequests": "CR details: search the CR number on the QPM web page",
    "/softwareProducts": "Diff status: download the diff package from the QPM web page",
    "/buildDelta": "Build delta: view the version difference on the QPM web page",
    "/knownIssues": "Known issues: read the Release Notes of that version",
    "/tools": "Tool lookups: search the tool library on the QPM web page",
}

# Global deadline: past this time one request chain (retries included) adds the fallback advice
_REQUEST_GLOBAL_DEADLINE_S = 1800  # 30 minutes


def _get_fallback_hint(path: str) -> str:
    """Find the fallback advice by endpoint path prefix; a generic one when none matches."""
    for prefix, hint in _ENDPOINT_FALLBACK.items():
        if path.startswith(prefix):
            return hint
    return "Retry later, or do it by hand on the QPM web page (https://qpm.qualcomm.com)"


class QSCClient:
    """
    Client of the QSC Public API.

    Usage:
        client = QSCClient()                    # the key is read from the secret store
        client = QSCClient(api_key="xxx")       # an explicit key (tests)

    Every method raises a QSCError subclass on failure and returns a Python object
    (dict or list) on success; callers never deal with JSON parsing.
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = QSC_BASE_URL,
        timeout: int | None = None,
        max_retries: int | None = None,
    ) -> None:
        self._explicit_key = api_key or ""
        self._base_url = base_url.rstrip("/")
        # None = follow the Settings value on every request (like the key), so a change applies at once
        self._timeout = timeout
        self._max_retries = max_retries if max_retries is not None else read_max_retries()

        if not (self._explicit_key or read_api_key()):
            raise QSCAuthError(
                "The QSC API key is not saved. Ask the user to click the Settings button under the "
                "chat box and save their QSC API key there (the Get started dialog shows how to "
                "get one)."
            )

    # -- internals -------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        """The standard headers of every request. The TracingId is random each time."""
        return {
            "Authorization": self._explicit_key or read_api_key(),  # the raw key, no Bearer
            "X-QCOM-TokenType": QSC_TOKEN_TYPE,
            "X-QCOM-AppName": QSC_APP_NAME,
            "X-QCOM-ClientType": QSC_CLIENT_TYPE,
            "X-QCOM-TracingId": str(uuid.uuid4()),
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _url(self, path: str) -> str:
        """Join the full URL. The path may or may not start with /."""
        return f"{self._base_url}/{path.lstrip('/')}"

    def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        body: dict | None = None,
        *,
        retry: bool = True,
    ) -> Any:
        """
        Send one HTTP request, retrying with exponential back-off.

        Returns: the parsed JSON object (dict or list).
        Fails:   raises the matching QSCError subclass.

        Retry policy:
          - 429 (rate limit): wait the seconds in the Retry-After header, or back off exponentially
          - 5xx (server error): back off exponentially
          - any other 4xx: no retry, raise at once

        Global deadline:
          when one request chain (retries included) exceeds _REQUEST_GLOBAL_DEADLINE_S,
          the error carries the per-endpoint fallback advice.
        """
        url = self._url(path)
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        body_bytes = json.dumps(body).encode("utf-8") if body is not None else None

        last_exc: QSCError | None = None
        request_start = time.time()  # start of the global deadline clock

        max_retries = self._max_retries if retry else 0
        for attempt in range(max_retries + 1):
            # Deadline check before every attempt
            elapsed = time.time() - request_start
            if elapsed >= _REQUEST_GLOBAL_DEADLINE_S:
                hint = _get_fallback_hint(path)
                raise QSCError(
                    f"The request chain passed the global deadline ({elapsed:.0f}s >= "
                    f"{_REQUEST_GLOBAL_DEADLINE_S}s). "
                    f"Fallback: {hint}"
                )

            if attempt > 0:
                wait = RETRY_BACKOFF_BASE**attempt
                log.info("retry %s %s attempt=%d wait=%ds", method, path, attempt, wait)
                time.sleep(wait)

            req = urllib.request.Request(
                url,
                data=body_bytes,
                headers=self._headers(),
                method=method,
            )

            try:
                wait = self._timeout if self._timeout is not None else read_timeout()
                with net.open_url(req, timeout=wait) as resp:
                    raw = resp.read().decode("utf-8")
                    log.debug("%s %s -> %s", method, path, resp.status)
                    if not raw.strip():
                        return {}
                    return json.loads(raw)

            except urllib.error.HTTPError as e:
                status = e.code
                try:
                    body_text = e.read().decode("utf-8")
                except Exception:
                    body_text = ""

                # 4xx that are not retried. Log the method, path and status only: never the query
                # string, request body or response body.
                if status not in (429,) and status < 500:
                    log.warning(
                        "%s %s -> HTTP %d %s",
                        method,
                        path,
                        status,
                        QSCError("", status, body_text).server_text(),
                    )
                if status == 401:
                    raise QSCAuthError(
                        "The API key is invalid or expired. Generate a new one in QSC and save it "
                        "with the Settings button under the chat box.",
                        status_code=status,
                        body=body_text,
                    ) from e
                if status == 403:
                    raise QSCForbiddenError(
                        "QSC refused access to this resource (no permission).",
                        status_code=status,
                        body=body_text,
                    ) from e
                if status == 404:
                    raise QSCNotFoundError(
                        f"The resource does not exist: {path}. Check the ST/SR/CR number.",
                        status_code=status,
                        body=body_text,
                    ) from e
                if status == 400:
                    raise QSCClientError(
                        "Invalid request parameters (400).",
                        status_code=status,
                        body=body_text,
                    ) from e

                # Retryable errors
                if status == 429:
                    # Try the Retry-After header
                    retry_after = int(e.headers.get("Retry-After", 0) or 0)
                    wait = retry_after or (RETRY_BACKOFF_BASE ** (attempt + 1))
                    log.warning("%s %s -> HTTP 429, wait %ds", method, path, wait)
                    last_exc = QSCRateLimitError(
                        f"API rate limit (429); retrying in {wait}s.",
                        status_code=status,
                        body=body_text,
                    )
                    if attempt < max_retries:
                        time.sleep(wait)
                        continue
                    raise last_exc from e

                if status >= 500:
                    last_exc = QSCServerError(
                        f"QSC returned a server error after {attempt + 1} attempt(s).",
                        status_code=status,
                        body=body_text,
                    )
                    log.warning(
                        "%s %s -> HTTP %d (attempt %d) %s",
                        method,
                        path,
                        status,
                        attempt,
                        last_exc.server_text(),
                    )
                    if attempt < max_retries:
                        continue
                    raise last_exc from e

                # Any other 4xx
                raise QSCClientError(
                    f"Request failed ({status}).",
                    status_code=status,
                    body=body_text,
                ) from e

            except urllib.error.URLError as e:
                # Network-level error (DNS failure, refused connection ...). Log the exception
                # type only, not the reason: it can carry a proxy address or an internal host name.
                log.warning(
                    "%s %s -> network error %s (attempt %d)",
                    method,
                    path,
                    type(e.reason).__name__,
                    attempt,
                )
                last_exc = QSCError(f"Network error: {e.reason}")
                if attempt < max_retries:
                    continue
                raise last_exc from e

        # Not expected to be reached, but kept for safety
        raise last_exc or QSCError("Unknown error")

    # -- public HTTP methods ---------------------------------------------------

    def get(self, path: str, params: dict | None = None) -> Any:
        """Send a GET request."""
        return self._request("GET", path, params=params)

    def post(
        self,
        path: str,
        body: dict | None = None,
        params: dict | None = None,
        *,
        retry: bool = True,
    ) -> Any:
        """Read-only POSTs may retry; writes must explicitly use retry=False."""
        return self._request("POST", path, params=params, body=body or {}, retry=retry)

    def patch(self, path: str, body: dict | None = None, *, retry: bool = True) -> Any:
        """PATCH; writes must explicitly use retry=False."""
        return self._request("PATCH", path, body=body or {}, retry=retry)

    # -- paging ----------------------------------------------------------------

    def get_all_pages(
        self,
        path: str,
        params: dict | None = None,
        page_size: int = 100,
        max_items: int = 5000,
    ) -> list[dict]:
        """
        Page through the endpoint and merge every result.

        QSC paging parameters: pageNumber (from 0) and pageSize.
        Response shape: {"total": N, "data": [...]} or {"content": [...]}.

        Arguments:
            max_items: a safety cap that stops an accidental huge download (default 5000 rows).
        """
        params = dict(params or {})
        params["pageSize"] = page_size
        params["pageNumber"] = 0

        all_items: list[dict] = []

        while True:
            resp = self.get(path, params)

            # Accept several response shapes
            if isinstance(resp, list):
                items = resp
                total = len(resp)
            elif isinstance(resp, dict):
                items = (
                    resp.get("data") or resp.get("content") or resp.get("spBuildCrDetails") or []
                )
                total = resp.get("total", len(items))
            else:
                break

            all_items.extend(items)

            # Is there another page?
            fetched = len(all_items)
            if fetched >= total or fetched >= max_items or not items:
                break

            params["pageNumber"] += 1

        return all_items[:max_items]

    # -- async job helper ------------------------------------------------------

    def poll_async(
        self,
        status_path: str,
        result_path: str,
        poll_interval: int = 30,
        max_wait: int = 600,
    ) -> dict:
        """
        Poll an async job until it finishes and return the final result.

        The QSC async pattern:
          POST to submit -> get a requestId
          GET  status_path -> {"status": "IN_PROGRESS"|"COMPLETED"|"FAILED"}
          GET  result_path -> the final result

        Arguments:
            status_path:   status polling URL (already containing the requestId)
            result_path:   result URL (already containing the requestId)
            poll_interval: seconds between polls (the service asks for >= 30 s)
            max_wait:      maximum seconds to wait

        Returns: the result dict.
        Raises:  QSCError (timeout or a failed job).
        """
        deadline = time.time() + max_wait
        while time.time() < deadline:
            status_resp = self.get(status_path)
            status = (status_resp.get("searchStatus") or status_resp.get("status") or "").upper()

            if status in ("COMPLETE", "COMPLETED"):
                return status_resp if status_path == result_path else self.get(result_path)

            if status in ("FAILED", "DELETED"):
                raise QSCError(
                    f"The async job failed. Status response: {status_resp}",
                    body=json.dumps(status_resp),
                )

            # IN_PROGRESS or anything else -> keep waiting
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))

        raise QSCError(
            f"The async job timed out (waited more than {max_wait}s). "
            f"You can query it later by hand: GET {result_path}"
        )


# ------------------------------------------------------------------------------
# Convenience factory (for the skills above)
# ------------------------------------------------------------------------------
_default_client: QSCClient | None = None


def get_client() -> QSCClient:
    """
    Return the shared QSCClient (a lazily created singleton).

    Most skills call this instead of building a QSCClient themselves.
    Build QSCClient(api_key=...) directly when another configuration is needed (tests, several
    keys).
    """
    global _default_client
    if _default_client is None:
        _default_client = QSCClient()
    return _default_client


def reset_client() -> None:
    """
    Drop the shared singleton (tests).

    The client reads the key per request, but tests that inject an explicit key start from a fresh
    one.
    """
    global _default_client
    _default_client = None
