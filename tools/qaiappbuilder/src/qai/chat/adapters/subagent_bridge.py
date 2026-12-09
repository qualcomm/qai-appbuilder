# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``SubAgentBridge`` — the ONE way a sub-agent is spawned.

Spawning is asynchronous by construction: :meth:`SubAgentBridge.spawn`
preflights, opens a tracking job, launches the run on a background task and
returns a :class:`SubAgentHandle` — it never awaits the sub-agent.  The parent
agent therefore gets its tool result at t=0 and keeps streaming, and the
result arrives later through the job manager's completion fan-out.  This
replaces a synchronous drain that consumed the sub-agent's event iterator
inline and raced a park gate against it to fake non-blocking behaviour —
hence no park gate, no while-loop and no synthetic "done" frame here.

Responsibilities are split so each moves for its own reason: admission policy
in :class:`SpawnPreflight`, execution in :class:`SubAgentRunner`, job
bookkeeping in :class:`SubAgentJobLedger`.  What remains here is the
composition — mint the id, admit, launch, settle exactly once, cancel by id.
Live progress belongs to none of them: ``iter_events`` already fans events out
to the sub-agent stream broadcaster, so the standalone sub-agent tab keeps
working untouched.

``SubAgentHandle.subagent_id`` is minted HERE, before the run starts, and
handed down so the persisted session adopts it — one id serves as handle id,
session id, broadcaster key and abort key, so a caller holding a handle can
cancel, inspect and subscribe with no further lookup.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from qai.chat.adapters.subagent_job_ledger import SubAgentJobLedger
from qai.chat.adapters.subagent_preflight import SpawnPreflight
from qai.chat.adapters.subagent_runner import (
    SubAgentRun,
    SubAgentRunner,
    classify_failure,
)
from qai.chat.domain.sub_agent_error import SubAgentError, SubAgentErrorKind
from qai.chat.domain.sub_agent_spawn_request import (
    SubAgentHandle,
    SubAgentSpawnRequest,
)
from qai.platform.ids.ports import IdGenerator, UlidGenerator
from qai.platform.logging import get_logger
from qai.platform.logging.redact_log import redact_log_text

if TYPE_CHECKING:
    from qai.chat.adapters.async_job_manager import AsyncJob, AsyncJobManager
    from qai.chat.adapters.sub_agent_abort_registry import (
        InMemorySubAgentAbortRegistry,
    )

__all__ = ["SubAgentBridge"]

_log = get_logger(__name__)

#: Upper bound a fresh spawn waits for its RUNNING session row before it returns
#: the handle anyway. Same value as the internal edition
#: (``SPAWN_PERSIST_TIMEOUT_SECONDS = SUBAGENT_START_GRACE_SECONDS = 10.0``); the
#: row normally lands in well under a second (logged as
#: ``subagent.spawn.persist_latency_ms``). On expiry the run is NOT cancelled.
SPAWN_PERSIST_TIMEOUT_SECONDS: float = 10.0


def _task_fingerprint(spawn_request: SubAgentSpawnRequest) -> str:
    """What a spawn is asked to do: agent type + the task with whitespace collapsed."""
    task = " ".join((spawn_request.prompt or "").split())
    return f"{spawn_request.agent_type}\x00{task}"


def _log_run_failed(run: SubAgentRun, error: SubAgentError, *, traceback: bool = False) -> None:
    """Log a run failure. ``traceback=True`` only from inside the ``except`` block."""
    _log.warning(
        "subagent.bridge.run_failed",
        subagent_id=run.subagent_id,
        job_id=run.job_id,
        conversation_id=run.conv_id,
        agent_type=run.request.agent_type,
        kind=error.kind.value,
        error=redact_log_text(str(error.message))[:500],  # mask first, then cut
        exc_info=traceback,
    )


class SubAgentBridge:
    """Spawn, track and cancel background sub-agent runs.

    Args:
        async_job_manager: registry owning admission control and completion
            delivery for every async job.
        agent_tool_handler_factory: zero-arg callable returning the
            ``AgentToolHandler`` that runs a sub-agent.  A FACTORY rather than
            the handler itself, because the handler is constructed with a
            reference to this bridge — the callable breaks that cycle.
        subagent_abort_registry: cooperative-abort registry :meth:`cancel`
            signals so a running task notices immediately.
        ids: mints the sub-agent id before the run starts.
        chat_settings: read by the preflight for the recursion ceiling.
        max_depth_reader: optional async ceiling override, per spawn.
    """

    __slots__ = (
        "_abort_registry",
        "_ids",
        "_jobs",
        "_preflight",
        "_runner",
        "_session_exists",
        "_tasks",
    )

    def __init__(
        self,
        *,
        async_job_manager: AsyncJobManager,
        agent_tool_handler_factory: Callable[[], Any],
        subagent_abort_registry: InMemorySubAgentAbortRegistry | None = None,
        ids: IdGenerator | None = None,
        chat_settings: Any | None = None,
        max_depth_reader: Callable[[], Awaitable[int]] | None = None,
        session_exists: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        #: Whether a persisted sub-agent session has this id. A resume hands out
        #: THAT id as its handle (it is the only id the session, its card and
        #: its stop flag are keyed by); without the check - unit stubs - the
        #: id is trusted.
        self._session_exists = session_exists
        self._abort_registry = subagent_abort_registry
        self._ids: IdGenerator = ids if ids is not None else UlidGenerator()
        self._jobs = SubAgentJobLedger(async_job_manager)
        self._preflight = SpawnPreflight(
            chat_settings=chat_settings, max_depth_reader=max_depth_reader
        )
        self._runner = SubAgentRunner(agent_tool_handler_factory)
        #: Strong references to in-flight runs.  The event loop keeps only a
        #: weak one, so without this a GC pass can collect a running
        #: sub-agent mid-flight.
        self._tasks: set[asyncio.Task[None]] = set()

    async def spawn(
        self,
        *,
        conv_id: str,
        parent_depth: int,
        parent_agent_type: str | None,
        spawn_request: SubAgentSpawnRequest,
        tab_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> SubAgentHandle:
        """Admit a sub-agent, start it in the background, return its handle.

        Returns as soon as the job is registered — the sub-agent's own
        runtime never contributes to this call's latency.

        Args:
            conv_id: owning conversation (the job's owner: it outlives tabs).
            parent_depth: the spawning agent's depth; the child gets one more.
            parent_agent_type: spawning agent's type, ``None`` for the main
                agent.
            spawn_request: what to run.
            tab_id: tab for display; defaults to ``conv_id``.
            extra: forwarded verbatim as ``iter_events`` kwargs.

        Raises:
            SubAgentError: ``PREFLIGHT`` when refused — no job is registered —
                or ``ISOLATION`` when the run could not be launched at all.
        """
        depth = parent_depth + 1
        await self._preflight.check(
            child_depth=depth,
            parent_agent_type=parent_agent_type,
            spawn_request=spawn_request,
        )
        fingerprint = _task_fingerprint(spawn_request)
        # A "wake" (``resume_session_id``) continues an existing sub-agent on
        # purpose, so it is exempt from the repeat check below - but only once
        # that sub-agent is idle. Anything else asking for the SAME task while
        # the first run is still going is a repeat that only burns tokens.
        resume_raw = extra.get("resume_session_id") if extra else None
        resume_sid = getattr(resume_raw, "value", resume_raw)
        reuse_id = await self._resumable_id(str(resume_sid)) if resume_sid else None
        if reuse_id is not None:
            # Two runs writing one session race on its version (conflict
            # errors). Waking a sub-agent only makes sense once its current run
            # has finished.
            if self._jobs.is_running(conv_id, reuse_id):
                _log.info(
                    "subagent.bridge.resume_refused_running",
                    extra={"conversation_id": conv_id, "subagent_id": reuse_id},
                )
                raise SubAgentError(
                    kind=SubAgentErrorKind.PREFLIGHT,
                    message=(
                        f"Not resumed: sub-agent {reuse_id} is still running "
                        "its current task."
                    ),
                    subagent_id=reuse_id,
                    recovery_hint=(
                        "Resume only works on a sub-agent that has finished. "
                        f"Call sub_agent(action=\"wait\", id=\"{reuse_id}\") "
                        "(or wait for its result to arrive), then resume it with "
                        "your new instructions. To run something in parallel, "
                        "start a new sub-agent without resume_subagent_id."
                    ),
                )
        if not resume_sid:
            twin = self._jobs.unsettled_duplicate(conv_id, fingerprint)
            if twin is not None:
                _log.info(
                    "subagent.bridge.duplicate_spawn_refused",
                    extra={"conversation_id": conv_id, "existing_subagent_id": twin},
                )
                raise SubAgentError(
                    kind=SubAgentErrorKind.PREFLIGHT,
                    message=(
                        f"Not started: sub-agent {twin} is already running "
                        "this exact task."
                    ),
                    subagent_id=twin,
                    recovery_hint=(
                        f"Its result will be delivered to you automatically; to "
                        f"get it now call sub_agent(action=\"wait\", id=\"{twin}\"). "
                        "Do not start it again. If you really need a second, "
                        "different run, change the task description."
                    ),
                )
        # A resume is the SAME sub-agent: its session, card, stop flag and
        # notices all live under the session's id, so that is the handle.
        subagent_id = reuse_id if reuse_id is not None else self._ids.new_id()
        job_id = await self._jobs.register(
            conv_id=conv_id,
            subagent_id=subagent_id,
            fingerprint=fingerprint,
            resumed=reuse_id is not None,
        )
        # Set by the run once its RUNNING session row is durable (or once the
        # run is past the point where it would have written one) — see
        # ``AgentToolHandler.iter_events(on_running_persisted=...)``.
        running_persisted = asyncio.Event()
        run_extra = dict(extra) if extra else {}
        run_extra["on_running_persisted"] = running_persisted.set
        run = SubAgentRun(
            job_id=job_id,
            subagent_id=subagent_id,
            conv_id=conv_id,
            tab_id=tab_id or conv_id,
            depth=depth,
            request=spawn_request,
            extra=run_extra,
        )
        started = asyncio.get_running_loop().time()
        task = asyncio.create_task(self._settle(run), name=f"sa-{job_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        _log.info(
            "subagent.bridge.spawn",
            extra={
                "subagent_id": subagent_id,
                "job_id": job_id,
                "depth": depth,
            },
        )
        await self._await_running_row(run, task, running_persisted, started)
        return SubAgentHandle(subagent_id=subagent_id, job_id=job_id)

    async def _resumable_id(self, session_id: str) -> str | None:
        """``session_id`` when a persisted session has it (or nothing can tell)."""
        if self._session_exists is None:
            return session_id
        try:
            return session_id if await self._session_exists(session_id) else None
        except Exception:  # noqa: BLE001 - an unknown id falls back to a fresh run
            return None

    async def _await_running_row(
        self,
        run: SubAgentRun,
        task: asyncio.Task[SubAgentError | None],
        running_persisted: asyncio.Event,
        started: float,
    ) -> None:
        """Hold the handle until the run's RUNNING session row is durable.

        Without this the handle — and the ``subagent_start`` card the caller
        builds from it — reached the UI before the session existed. A run that
        failed in that window (e.g. no usable task description) left a card
        whose every GET answered 404: it spun forever, Stop answered 404 too,
        and the card came back on every restart from the persisted message.

        Outcomes (same contract as the internal edition's
        ``_await_fresh_running_row``):

        * row confirmed -> return (logs ``subagent.spawn.persist_latency_ms``);
        * the run failed before that -> raise its :class:`SubAgentError`, so the
          caller reports the failure to the model and builds no card;
        * the bound expired -> return anyway and keep the run going (it reports
          like any started run; the frontend's 404 grace covers the rest).
        """
        waiter = asyncio.ensure_future(running_persisted.wait())
        try:
            await asyncio.wait(
                {task, waiter},
                timeout=SPAWN_PERSIST_TIMEOUT_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            waiter.cancel()
        latency_ms = int((asyncio.get_running_loop().time() - started) * 1000)
        if running_persisted.is_set():
            _log.info(
                "subagent.spawn.persist_latency_ms",
                subagent_id=run.subagent_id,
                job_id=run.job_id,
                latency_ms=latency_ms,
            )
            return
        if task.done() and not task.cancelled():
            failure = task.result()
            if failure is not None:
                # Already logged and the job already failed by ``_settle``.
                raise failure
            return  # finished cleanly without the signal: the handle is truthful
        _log.warning(
            "subagent.bridge.spawn_persist_timeout",
            subagent_id=run.subagent_id,
            job_id=run.job_id,
            timeout_seconds=SPAWN_PERSIST_TIMEOUT_SECONDS,
        )

    async def _settle(self, run: SubAgentRun) -> SubAgentError | None:
        """Run one sub-agent and drive its job to a terminal state.

        Every exit path settles the job.  An unsettled job would stay
        ``RUNNING`` forever, holding an admission slot that starves queued
        work and never ageing into a dead letter.

        Returns the failure (``None`` on success) so :meth:`spawn` can report a
        run that failed before its session existed. Every failure is logged
        (``subagent.bridge.run_failed``): it used to be recorded only on the
        in-memory job, so a run that died at start left no trace in the log.
        """
        try:
            result = await self._runner.run(run)
        except asyncio.CancelledError:
            # A cancelled run is still a settled job: record the interruption
            # before honouring the cancellation.
            await self._jobs.fail(
                run.job_id,
                subagent_id=run.subagent_id,
                kind=SubAgentErrorKind.INTERRUPTED,
                message="Sub-agent was interrupted before it finished.",
            )
            raise
        except SubAgentError as exc:
            _log_run_failed(run, exc)
            await self._jobs.fail_with(run.job_id, exc)
            return exc
        except Exception as exc:  # noqa: BLE001 — every failure gets a kind
            failure = SubAgentError(
                kind=classify_failure(exc),
                message=str(exc) or type(exc).__name__,
                subagent_id=run.subagent_id,
            )
            _log_run_failed(run, failure, traceback=True)
            await self._jobs.fail_with(run.job_id, failure)
            return failure
        else:
            await self._jobs.complete(run.job_id, result)
            return None

    def status(self, subagent_id: str) -> AsyncJob | None:
        """The tracked job of ``subagent_id``, or ``None`` if not tracked."""
        return self._jobs.job_of(subagent_id)

    def unsettled_for(self, conv_id: str) -> list[tuple[str, AsyncJob]]:
        """``(subagent_id, job)`` of ``conv_id``'s sub-agents still queued/running."""
        return self._jobs.unsettled_for(conv_id)

    def run_tag(self, subagent_id: str) -> str:
        """Notice-key suffix of ``subagent_id``'s current run ("" for a first run)."""
        return self._jobs.run_tag(subagent_id)

    def mark_delivered(self, subagent_id: str, job_id: str | None = None) -> None:
        """The parent has been handed this sub-agent's result (notice folded in)."""
        self._jobs.mark_delivered(subagent_id, job_id)

    def is_delivered(self, subagent_id: str) -> bool:
        """Whether the parent already holds this sub-agent's latest result."""
        return self._jobs.is_delivered(subagent_id)

    async def cancel(self, subagent_id: str) -> bool:
        """Stop ONE sub-agent; ``True`` when anything was actually stopped.

        Cancels the job so the parent stops expecting a result, AND signals
        the cooperative-abort flag so the running task unwinds promptly.  Both
        halves are required: cancelling only the job would leave the task
        running while its metadata claimed ``CANCELLED``.  Siblings sharing
        the conversation are untouched.
        """
        cancelled = await self._jobs.cancel(subagent_id)
        aborted = (
            self._abort_registry.abort(subagent_id)
            if self._abort_registry is not None
            else False
        )
        _log.info(
            "subagent.bridge.cancel",
            extra={
                "subagent_id": subagent_id,
                "success": cancelled or aborted,
            },
        )
        return cancelled or aborted
