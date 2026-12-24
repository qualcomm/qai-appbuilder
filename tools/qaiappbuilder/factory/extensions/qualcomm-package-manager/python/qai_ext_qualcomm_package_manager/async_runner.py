# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: BLE001, PLC0415, PLR0911, PLR0917 - ported runtime: a skill turns any failure into an ok=False result; keyword-style skill signatures; lazy imports break import cycles between the skill modules; one exit per outcome
"""
async_runner.py - background poller for QSC async jobs
======================================================

QSC has three async endpoints (delta / knownIssues / search) that share one pattern:
  1. POST to submit -> get a requestId
  2. GET status -> poll until Complete / Failed
  3. GET results -> fetch the final result

The service asks for >= 30 s between polls and a job takes minutes.
Search chat calls wait for the final result; delta / knownIssues remain non-blocking.

Design
------
A Python thread polls in the background and the caller gets the job_id at once.
The caller can:
  - take the job_id and tell the user "submitted, check back later"
  - query the state any time with the job_id (get_job_status)
  - fetch the result when it is ready (get_job_result)

State machine
-------------
  PENDING -> RUNNING -> DONE
                    -> FAILED

Design note
-----------
This is a single-user tool with few async jobs (a handful per conversation), so no fair
scheduling is needed. A light threading + dict design keeps the package dependency-free
and easy to follow.

"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from . import log
from .config import POLL_MAX_CONSECUTIVE_ERRORS

# ------------------------------------------------------------------------------
# Job state constants
# ------------------------------------------------------------------------------
STATE_PENDING = "pending"  # submitted, waiting for the background thread
STATE_RUNNING = "running"  # the background thread is polling
STATE_DONE = "done"  # finished (success)
STATE_FAILED = "failed"  # failed (API error or timeout)


# ------------------------------------------------------------------------------
# Job data
# ------------------------------------------------------------------------------
@dataclass
class AsyncJob:
    """The complete state of one async job."""

    job_id: str
    description: str  # human-readable text, e.g. "CR differences between builds .9 and .12"
    state: str = STATE_PENDING
    result: Any = None  # the result on success (a SkillResult)
    error: str = ""  # the error message on failure
    submitted_at: float = field(default_factory=time.time)
    completed_at: float = 0.0
    kind: str = ""  # machine-readable job type, e.g. "search_cr"
    build_id: str = ""  # the build a search_cr job asked about
    poll_count: int = 0  # polls so far, for debugging

    @property
    def elapsed(self) -> float:
        """Seconds the job has been running."""
        end = self.completed_at or time.time()
        return end - self.submitted_at

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "description": self.description,
            "kind": self.kind,
            "build_id": self.build_id,
            "state": self.state,
            "elapsed_s": round(self.elapsed, 1),
            "poll_count": self.poll_count,
            "error": self.error,
            "has_result": self.result is not None,
        }


# ------------------------------------------------------------------------------
# Job registry (one per process)
# ------------------------------------------------------------------------------
_lock: threading.Lock = threading.Lock()
_jobs: dict[str, AsyncJob] = {}
_stop = threading.Event()
_threads: list[threading.Thread] = []


def shutdown(timeout: float = 5.0) -> None:
    """Stop every background poller (extension unload / reload).

    Pollers wait on an event rather than sleeping, so they notice at once.
    """
    _stop.set()
    with _lock:
        threads = list(_threads)
    deadline = time.time() + timeout
    for th in threads:
        th.join(max(0.0, deadline - time.time()))
    with _lock:
        _threads[:] = [th for th in _threads if th.is_alive()]
    log.info("async pollers stopped")


def restart() -> None:
    """Allow new jobs again after :func:`shutdown`."""
    _stop.clear()


# How long a finished job is kept in memory (seconds)
_JOB_TTL = 3600  # 1 hour

# Cooperative deadline: checked around calls; in-flight network I/O may exceed it
# Convention: "retry with back-off -> per-endpoint fallback -> stop and report after 30 minutes"
#: Set by the tool handler; set() when the user stops the turn.
current_cancel: ContextVar[threading.Event | None] = ContextVar("qpm_cancel", default=None)

GLOBAL_DEADLINE_S = 1800  # 30 minutes
_MAX_RESULT_ITEMS = 5000
_MAX_RESULT_PAGES = 100

# Per-endpoint fallback advice (kept in line with qsc_client._ENDPOINT_FALLBACK)
_ASYNC_FALLBACK: dict[str, str] = {
    "delta": "Build delta: view the version difference on the QPM web page",
    "knownIssues": "Known issues: read the Release Notes of that version",
    "search": "CR search: look up the CR inclusion status on the QPM web page",
}


_BODY_LOG_MAX = 1500


def _top_keys(resp: Any) -> str:
    """Top-level keys of a poll answer (names only, never values) for the INFO log."""
    if isinstance(resp, dict):
        return ",".join(sorted(str(k)[:40] for k in list(resp)[:20]))
    return type(resp).__name__


def _body_for_log(resp: Any) -> str:
    """One-line, bounded rendering of a poll answer for the DEBUG log."""
    try:
        text = json.dumps(resp, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(resp)
    flat = "".join(ch if ch.isprintable() else " " for ch in text)
    return " ".join(flat.split())[:_BODY_LOG_MAX]


_REASON_LOG_MAX = 200
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _reason_for_log(text: Any) -> str:
    """A failure message as one short line with URLs removed (they can name internal hosts)."""
    flat = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    flat = _URL_RE.sub("<url>", flat)
    return " ".join(flat.split())[:_REASON_LOG_MAX]


def _outcome_of(job: AsyncJob, result: Any) -> tuple[str, str]:
    """``(outcome, reason)`` of a finished job, for the one-line end log."""
    if job.state == STATE_FAILED:
        return "error", _reason_for_log(job.error)
    if getattr(result, "ok", False):
        return "ok", ""
    message = _reason_for_log(getattr(result, "message", ""))
    low = message.lower()
    if "timed out" in low:
        return "timeout", message
    if "stopped because" in low:
        return "stopped", message
    return "failed", message


def _async_fallback_hint(result_path: str) -> str:
    """Match the fallback advice by a keyword of the result path."""
    for key, hint in _ASYNC_FALLBACK.items():
        if key.lower() in result_path.lower():
            return hint
    return "Look it up by hand on the QPM web page (https://qpm.qualcomm.com)"


def _register(description: str) -> AsyncJob:
    """Create and register a new job and return the AsyncJob."""
    job = AsyncJob(job_id=str(uuid.uuid4())[:8], description=description)
    with _lock:
        _jobs[job.job_id] = job
        _evict_expired()
    return job


def _evict_expired() -> None:
    """Drop finished jobs that are past their retention (call with _lock held)."""
    now = time.time()
    expired = [
        jid
        for jid, j in _jobs.items()
        if j.state in (STATE_DONE, STATE_FAILED)
        and j.completed_at
        and (now - j.completed_at) > _JOB_TTL
    ]
    for jid in expired:
        del _jobs[jid]


def get_job_status(job_id: str) -> dict | None:
    """
    Read a job's state; None when it is not found.

    The returned dict holds: job_id / description / state / elapsed_s /
    poll_count / error / has_result
    """
    with _lock:
        job = _jobs.get(job_id)
    return job.to_dict() if job else None


def get_job_result(job_id: str) -> Any:
    """
    Get a job's result; None when the job is unfinished or unknown.
    The result is a SkillResult.
    """
    with _lock:
        job = _jobs.get(job_id)
    if job and job.state == STATE_DONE:
        return job.result
    return None


def list_jobs() -> list[dict]:
    """List every job (debugging)."""
    with _lock:
        return [j.to_dict() for j in _jobs.values()]


# ------------------------------------------------------------------------------
# Background poller
# ------------------------------------------------------------------------------
def submit_async_job(
    description: str,
    worker_fn: Callable[[AsyncJob], Any],
    on_done: Callable[[str, Any], None] | None = None,
    kind: str = "",
    build_id: str = "",
) -> str:
    """
    Run an async job in a background thread.

    Arguments:
        description : the job description (shown to the user)
        worker_fn   : a callable taking the AsyncJob, run in the background thread, returning a
                      SkillResult
                      it may update job.poll_count += 1 without a race
        on_done     : optional callback, called as on_done(job_id, result) when the job ends

    Returns:
        the job_id (a short 8-character UUID)

    Contract of worker_fn:
        - it blocks (it polls inside)
        - on success it returns SkillResult(ok=True, ...)
        - on failure it returns SkillResult(ok=False, ...)
        - it should not raise (an exception is caught and the job is marked FAILED)
    """
    job = _register(description)
    job.kind = kind
    job.build_id = build_id
    log.info("async job %s submitted: %s", job.job_id, description)

    def _run():
        with _lock:
            job.state = STATE_RUNNING

        try:
            result = worker_fn(job)  # the job object is passed directly: no race
            with _lock:
                job.state = STATE_DONE
                job.result = result
                job.completed_at = time.time()
        except Exception as e:
            with _lock:
                job.state = STATE_FAILED
                job.error = str(e)
                job.completed_at = time.time()
            result = None

        # The one line that says how the job ended; without it a failed or timed-out job only
        # shows up as ``ok=False`` on the tool line, with the reason stored nowhere but the chat.
        outcome, reason = _outcome_of(job, result)
        log.info(
            "async job %s ended outcome=%s polls=%d elapsed=%.0fs%s",
            job.job_id,
            outcome,
            job.poll_count,
            job.elapsed,
            f" reason={reason!r}" if reason else "",
        )

        if on_done:
            try:
                on_done(job.job_id, result)
            except Exception as exc:
                log.warning("on_done of job %s failed: %s", job.job_id, type(exc).__name__)

    t = threading.Thread(target=_run, daemon=True, name=f"qsc-async-{job.job_id}")
    with _lock:
        _threads.append(t)
    t.start()

    return job.job_id


# ------------------------------------------------------------------------------
# Poller dedicated to QSC async jobs
# ------------------------------------------------------------------------------
def poll_qsc_async(  # noqa: PLR0915 - lifecycle and bounded pagination
    client,
    submit_fn: Callable[[], dict],
    status_path_fn: Callable[[str], str],
    result_path_fn: Callable[[str], str],
    description: str,
    kind: str = "",
    build_id: str = "",
    poll_interval: int = 30,
    max_wait: int = 600,
    result_params: dict | None = None,
) -> str:
    """
    Submit a QSC async job, poll it in the background and return the job_id at once.

    Arguments:
        client          : a QSCClient
        submit_fn       : a no-argument function that calls the POST endpoint and returns a dict
                          holding the id
        status_path_fn  : takes the requestId and returns the status URL
        result_path_fn  : takes the requestId and returns the result URL
        description     : the job description
        poll_interval   : seconds between polls (the service asks for >= 30)
        max_wait        : maximum wait of one job (seconds), capped at GLOBAL_DEADLINE_S
        result_params   : extra query parameters when fetching the result (e.g. paging)

    Returns:
        the job_id (for later state / result queries)
    """
    from .skills.st_skills import SkillResult

    # The wait of one job is capped at the global deadline
    effective_max_wait = min(max_wait, GLOBAL_DEADLINE_S)

    def _worker(job: AsyncJob):  # noqa: PLR0912, PLR0915 - terminal and pagination states
        # Include submission time; network calls cannot guarantee a hard wall-clock cutoff.
        deadline = time.monotonic() + effective_max_wait
        # Step 1: submit (the job object is passed in by submit_async_job: no race)
        try:
            submit_resp = submit_fn()
        except Exception as e:
            return SkillResult(ok=False, message=f"Submitting the async job failed: {e}")

        request_id = submit_resp.get("id") or submit_resp.get("requestId", "")
        if not request_id:
            return SkillResult(
                ok=False, message=f"The job was submitted but no requestId came back: {submit_resp}"
            )

        # Ties our job id to QSC's own id, so a stuck job can be looked up on the server side.
        log.info("async job %s accepted requestId=%s", job.job_id, _reason_for_log(request_id)[:64])

        # Step 2: poll
        status_path = status_path_fn(request_id)
        result_path = result_path_fn(request_id)

        poll_errors = 0
        last_status = ""
        while time.monotonic() < deadline and not _stop.is_set():
            try:
                status_resp = client.get(status_path)
            except Exception as e:
                # One bad poll (e.g. a gateway 502 after the client's own retries) must not
                # throw away a job that has been running for minutes: try again next interval.
                poll_errors += 1
                if poll_errors >= POLL_MAX_CONSECUTIVE_ERRORS:
                    return SkillResult(
                        ok=False,
                        message=(
                            f"Polling the job state failed {poll_errors} times in a row "
                            f"(requestId: {request_id}): {e}"
                        ),
                    )
                log.warning(
                    "async job %s poll failed (%d in a row): %s",
                    job.job_id, poll_errors, type(e).__name__,
                )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if _stop.wait(min(poll_interval, remaining)):
                    return SkillResult(
                        ok=False,
                        message=(
                            "The job was stopped because the extension was reloaded or disabled."
                        ),
                    )
                continue
            poll_errors = 0

            # Update the poll count on the job object directly; no second lookup by job_id
            with _lock:
                job.poll_count += 1

            if time.monotonic() >= deadline:
                break
            status = (status_resp.get("status") or status_resp.get("searchStatus") or "").lower()
            last_status = status
            # Without this line a job that stays "in progress" is silent in the log until the
            # deadline. Only the status word and the key NAMES go to INFO; the (bounded) body is
            # DEBUG-only, since an answer may carry fields we have not seen.
            log.info(
                "job %s poll #%d status=%r keys=[%s] elapsed=%.0fs",
                job.job_id,
                job.poll_count,
                status[:40],
                _top_keys(status_resp),
                job.elapsed,
            )
            log.debug(
                "job %s poll #%d body=%s", job.job_id, job.poll_count, _body_for_log(status_resp)
            )

            if status in ("complete", "completed"):
                # Step 3: fetch the result
                try:
                    params = {"pageSize": 500, "pageNumber": 0}
                    if result_params:
                        params.update(result_params)
                    if status_path == result_path:
                        result_resp = dict(status_resp)  # no documented search pagination
                        rows = result_resp.get("data") or result_resp.get("changeRequests") or []
                        total = result_resp.get("total", len(rows))
                        if len(rows) < total:
                            result_resp["truncated"] = True
                            result_resp["incomplete"] = True
                            result_resp["truncation_reason"] = (
                                f"Incomplete search response: fetched {len(rows)} of {total} rows; "
                                "search pagination is not documented."
                            )
                    else:
                        result_resp = dict(client.get(result_path, params))
                        rows = list(result_resp.get("data") or [])
                        total = result_resp.get("total", len(rows))
                        pages = 1
                        while rows and len(rows) < total and len(rows) < _MAX_RESULT_ITEMS:
                            if (
                                pages >= _MAX_RESULT_PAGES
                                or time.monotonic() >= deadline
                                or _stop.is_set()
                            ):
                                break
                            params["pageNumber"] += 1
                            page = client.get(result_path, params)
                            items = page.get("data") or []
                            pages += 1
                            if not items:
                                break
                            rows.extend(items)
                            if time.monotonic() >= deadline or _stop.is_set():
                                break
                        result_resp["data"] = rows[:_MAX_RESULT_ITEMS]
                        if (
                            len(result_resp["data"]) < total
                            or time.monotonic() >= deadline
                            or _stop.is_set()
                        ):
                            result_resp["truncated"] = True
                            result_resp["incomplete"] = True
                            result_resp["truncation_reason"] = (
                                "Safety cap, deadline or incomplete pagination; "
                                f"fetched {len(result_resp['data'])} of {total} rows."
                            )
                    return SkillResult(
                        ok=True,
                        data={
                            "requestId": request_id,
                            "submitResp": submit_resp,
                            "result": result_resp,
                        },
                        message=f"The async job finished (requestId: {request_id})."
                        + (
                            f" [truncated] {result_resp.get('truncation_reason')}"
                            if result_resp.get("truncated")
                            else ""
                        ),
                    )
                except Exception as e:
                    return SkillResult(ok=False, message=f"Fetching the result failed: {e}")

            if status in ("failed", "deleted"):
                return SkillResult(
                    ok=False,
                    message=f"The async job failed (state: {status}): {status_resp}",
                )

            # InProgress -> wait
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if _stop.wait(min(poll_interval, remaining)):
                return SkillResult(
                    ok=False,
                    message="The job was stopped because the extension was reloaded or disabled.",
                )

        if _stop.is_set():
            return SkillResult(
                ok=False,
                message="The job was stopped because the extension was reloaded or disabled.",
            )
        # Timed out: add the per-endpoint fallback advice
        fallback = _async_fallback_hint(result_path)
        return SkillResult(
            ok=False,
            # Machine-readable for callers that react to a stalled job (cr search splits it).
            data={"timed_out": True, "request_id": request_id, "last_status": last_status},
            message=(
                f"The async job timed out (waited more than {effective_max_wait}s, "
                f"polled {job.poll_count} time(s)).\n"
                f"requestId: {request_id}; query it later by hand: GET {result_path}\n"
                f"Fallback: {fallback}"
            ),
        )

    return submit_async_job(
        description=description, kind=kind, build_id=build_id, worker_fn=_worker
    )


# ------------------------------------------------------------------------------
# Synchronous wait (search tool / tests / small scripts)
# ------------------------------------------------------------------------------
def wait_for_job(job_id: str, timeout: float = 700) -> Any:
    """
    Block until the job finishes and return its SkillResult; None on timeout.
    Search uses this inside one tool call. Unload and worker failures return errors.
    The caller's finite monotonic budget bounds waiting even during network overruns.
    """
    from .skills.st_skills import SkillResult

    cancel = current_cancel.get()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cancel is not None and cancel.is_set():
            return SkillResult(ok=False, message="The user stopped waiting for this job.")
        with _lock:
            job = _jobs.get(job_id)
        if job and job.state in (STATE_DONE, STATE_FAILED):
            return (
                job.result
                if job.state == STATE_DONE
                else SkillResult(ok=False, message=f"The async job failed: {job.error}")
            )
        if _stop.wait(min(2, max(0.0, deadline - time.monotonic()))):
            return SkillResult(
                ok=False,
                message="The job was stopped because the extension was reloaded or disabled.",
            )
    return None
