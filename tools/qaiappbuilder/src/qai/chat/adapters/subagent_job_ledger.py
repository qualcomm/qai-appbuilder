# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The async-job bookkeeping behind one sub-agent's lifetime.

Split out of :mod:`qai.chat.adapters.subagent_bridge` because "which job
belongs to which sub-agent, and what terminal state did it reach" is a
distinct concern from "how a sub-agent is started".  Every interaction with
:class:`AsyncJobManager` on the spawn path goes through here, which is what
makes the one-terminal-transition-per-run guarantee checkable in a single
place instead of spread across the spawn code.

The ledger also owns the ``subagent_id -> job_id`` index.  The job manager
stamps the sub-agent id onto ``AsyncJob.agent_id`` so a job is discoverable
from the sub-agent alone, but that is a scan; this index makes the common
per-sub-agent lookup (status, cancel) direct.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import TYPE_CHECKING

from qai.chat.adapters.async_job_manager import AsyncJobKind
from qai.chat.domain.sub_agent_error import SubAgentError, SubAgentErrorKind
from qai.platform.logging import get_logger

if TYPE_CHECKING:
    from qai.chat.adapters.async_job_manager import AsyncJob, AsyncJobManager

__all__ = ["SubAgentJobLedger"]

_log = get_logger(__name__)

#: How many sub-agents' delivery history the ledger remembers (oldest dropped).
_HISTORY_MAX = 4096


class SubAgentJobLedger:
    """Registers, settles and cancels the jobs tracking sub-agent runs."""

    __slots__ = (
        "_ajm",
        "_delivered",
        "_fingerprints",
        "_job_ids",
        "_latest_run",
        "_resume_jobs",
    )

    def __init__(self, async_job_manager: AsyncJobManager) -> None:
        self._ajm = async_job_manager
        self._job_ids: dict[str, str] = {}
        #: subagent_id -> (agent type, normalised task) of what it was asked to do.
        self._fingerprints: dict[str, str] = {}
        #: subagent_id -> the job of its latest RESUME run (a resumed run reuses
        #: the session's id, so this is what tells its run apart from the first).
        self._resume_jobs: dict[str, str] = {}
        #: subagent_id -> job id of the run whose result the parent already holds.
        #: Kept HERE, not only on the job: the job manager drops a finished job
        #: ~30 s after it completes, and the answer to "was this delivered?" has to
        #: outlive that - otherwise a ``wait_any`` a minute later hands the same
        #: result back again. Keyed by run, so a resume (a new run of the same id)
        #: is not mistaken for the one already delivered.
        self._delivered: OrderedDict[str, str] = OrderedDict()
        #: subagent_id -> job id of its latest run (survives the job's eviction).
        self._latest_run: OrderedDict[str, str] = OrderedDict()

    async def register(
        self,
        *,
        conv_id: str,
        subagent_id: str,
        fingerprint: str | None = None,
        resumed: bool = False,
    ) -> str:
        """Open a job for ``subagent_id``; returns its job id.

        ``owner_id`` is the CONVERSATION, not the tab: a conversation outlives
        its tab, so a completion always has somewhere to be delivered.

        Raises:
            SubAgentError: kind ``ISOLATION`` — the run was never launched, so
                the spawn must fail rather than silently go untracked.
        """
        try:
            job_id = await self._ajm.register_job(
                kind=AsyncJobKind.SUBAGENT,
                owner_id=conv_id,
                agent_id=subagent_id,
            )
        except Exception as exc:
            _log.warning(
                "subagent.bridge.spawn_failed",
                extra={"subagent_id": subagent_id, "error": str(exc)},
            )
            raise SubAgentError(
                kind=SubAgentErrorKind.ISOLATION,
                message=f"Cannot spawn: job registration failed ({exc})",
                subagent_id=subagent_id,
                recovery_hint=(
                    "Retry; if it persists the job registry is unhealthy."
                ),
            ) from exc
        self._job_ids[subagent_id] = job_id
        self._latest_run[subagent_id] = job_id
        self._latest_run.move_to_end(subagent_id)
        while len(self._latest_run) > _HISTORY_MAX:
            self._latest_run.popitem(last=False)
        if fingerprint is not None:
            self._fingerprints[subagent_id] = fingerprint
        if resumed:
            self._resume_jobs[subagent_id] = job_id
        else:
            self._resume_jobs.pop(subagent_id, None)
        return job_id

    async def complete(self, job_id: str, result: str | None) -> None:
        """Settle ``job_id`` successfully with the run's final text."""
        await self._ajm.complete_job(job_id, result=result)

    async def fail(
        self,
        job_id: str,
        *,
        subagent_id: str,
        kind: SubAgentErrorKind,
        message: str,
    ) -> None:
        """Settle ``job_id`` as failed, carrying a typed error."""
        await self._ajm.complete_job(
            job_id,
            error=SubAgentError(
                kind=kind, message=message, subagent_id=subagent_id
            ),
        )

    async def fail_with(self, job_id: str, error: SubAgentError) -> None:
        """Settle ``job_id`` with an already-typed error."""
        await self._ajm.complete_job(job_id, error=error)

    def job_of(self, subagent_id: str) -> AsyncJob | None:
        """The job tracking ``subagent_id``, or ``None`` if not tracked.

        The index entry deliberately outlives the run — a just-finished
        sub-agent is exactly what callers ask about — so ``None`` means either
        "never registered here" or "already dead-letter evicted".  An evicted
        key is dropped on the way out so the index cannot outgrow the registry
        it mirrors.
        """
        job_id = self._job_ids.get(subagent_id)
        if job_id is None:
            return None
        job = self._ajm.get(job_id)
        if job is None:
            self._job_ids.pop(subagent_id, None)
            self._fingerprints.pop(subagent_id, None)
            self._resume_jobs.pop(subagent_id, None)
        return job

    def unsettled_for(self, conv_id: str) -> list[tuple[str, AsyncJob]]:
        """``(subagent_id, job)`` of this conversation's not-yet-settled runs.

        ``QUEUED`` and ``RUNNING`` both count: a queued sub-agent has made no
        progress yet but its result is still owed. Registration order.
        """
        out: list[tuple[str, AsyncJob]] = []
        for job in self._ajm.list_by_owner(conv_id, kind=AsyncJobKind.SUBAGENT):
            if job.agent_id is not None and not job.is_terminal:
                out.append((job.agent_id, job))
        return out

    def mark_delivered(self, subagent_id: str, job_id: str | None = None) -> None:
        """Record that this sub-agent's result already reached its parent.

        ``job_id`` names the run that was delivered; by default the latest one.
        """
        run = job_id or self._latest_run.get(subagent_id)
        if run is None:
            return
        self._delivered[subagent_id] = run
        self._delivered.move_to_end(subagent_id)
        while len(self._delivered) > _HISTORY_MAX:
            self._delivered.popitem(last=False)
        self._ajm.mark_delivery_suppressed(run)

    def is_delivered(self, subagent_id: str) -> bool:
        """Whether the sub-agent's LATEST run has already been handed to its parent."""
        run = self._latest_run.get(subagent_id)
        return run is not None and self._delivered.get(subagent_id) == run

    def is_running(self, conv_id: str, subagent_id: str) -> bool:
        """Whether ``subagent_id`` has a run that is still queued or running."""
        return any(sa_id == subagent_id for sa_id, _ in self.unsettled_for(conv_id))

    def run_tag(self, subagent_id: str) -> str:
        """Suffix that tells this sub-agent's CURRENT run's notice key apart.

        A resumed run reuses the session's id, so ``subagent:<id>:done`` would
        be the first run's key again - already persisted, already delivered -
        and the resumed run's completion would be taken for a repeat and
        dropped. Only resumed runs carry a tag; a first run keeps the plain
        key, so everything already stored stays valid.
        """
        job = self.job_of(subagent_id)
        if job is not None and self._resume_jobs.get(subagent_id) == job.id:
            return f":{job.id[:12]}"
        return ""

    def unsettled_duplicate(self, conv_id: str, fingerprint: str) -> str | None:
        """Id of an unsettled sub-agent of ``conv_id`` already doing exactly this task.

        ``None`` when there is none. Only still-queued/running runs count: a
        finished one is a legitimate thing to run again (a re-test after a fix).
        """
        for sa_id, _job in self.unsettled_for(conv_id):
            if self._fingerprints.get(sa_id) == fingerprint:
                return sa_id
        return None

    async def cancel(self, subagent_id: str) -> bool:
        """Cancel just this sub-agent's job; ``True`` when it transitioned.

        Siblings sharing the conversation are untouched, which is why this is
        a per-job cancellation rather than an owner-wide one.
        """
        job_id = self._job_ids.get(subagent_id)
        if job_id is None:
            return False
        return await self._ajm.cancel_job(job_id)
