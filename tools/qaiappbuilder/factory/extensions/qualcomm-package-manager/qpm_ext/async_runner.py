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

The service asks for >= 30 s between polls and a job takes minutes. A chat cannot wait for it.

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

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import log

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

# Global deadline: no single async job may run longer
# Convention: "retry with back-off -> per-endpoint fallback -> stop and report after 30 minutes"
GLOBAL_DEADLINE_S = 1800  # 30 minutes

# Per-endpoint fallback advice (kept in line with qsc_client._ENDPOINT_FALLBACK)
_ASYNC_FALLBACK: dict[str, str] = {
    "delta": "Build delta: view the version difference on the QPM web page",
    "knownIssues": "Known issues: read the Release Notes of that version",
    "search": "CR search: look up the CR inclusion status on the QPM web page",
}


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
def poll_qsc_async(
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

    def _worker(job: AsyncJob):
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

        # Step 2: poll
        status_path = status_path_fn(request_id)
        result_path = result_path_fn(request_id)
        deadline = time.time() + effective_max_wait

        while time.time() < deadline and not _stop.is_set():
            try:
                status_resp = client.get(status_path)
            except Exception as e:
                return SkillResult(ok=False, message=f"Polling the job state failed: {e}")

            # Update the poll count on the job object directly; no second lookup by job_id
            with _lock:
                job.poll_count += 1

            status = (status_resp.get("status") or status_resp.get("searchStatus") or "").lower()

            if status in ("complete", "completed"):
                # Step 3: fetch the result
                try:
                    params = {"pageSize": 500, "pageNumber": 0}
                    if result_params:
                        params.update(result_params)
                    result_resp = client.get(result_path, params)
                    return SkillResult(
                        ok=True,
                        data={
                            "requestId": request_id,
                            "submitResp": submit_resp,
                            "result": result_resp,
                        },
                        message=f"The async job finished (requestId: {request_id}).",
                    )
                except Exception as e:
                    return SkillResult(ok=False, message=f"Fetching the result failed: {e}")

            if status in ("failed", "deleted"):
                return SkillResult(
                    ok=False,
                    message=f"The async job failed (state: {status}): {status_resp}",
                )

            # InProgress -> wait
            remaining = deadline - time.time()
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
# Synchronous wait (tests / small scripts)
# ------------------------------------------------------------------------------
def wait_for_job(job_id: str, timeout: float = 700) -> Any:
    """
    Block until the job finishes and return its SkillResult; None on timeout.
    For tests and small scripts only: never use it in a chat (it blocks).
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _lock:
            job = _jobs.get(job_id)
        if job and job.state in (STATE_DONE, STATE_FAILED):
            return job.result if job.state == STATE_DONE else None
        if _stop.wait(2):
            break
    return None
