# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Local on-device model streaming adapter (PR-091, audit C-2 / H-8).

Migrates the local-model branch of the legacy
``backend/chat_handler.py:_stream_local`` (lines 2009-2025, 2096-2184,
2877-2922, 3351-3368) into a context-isolated
:class:`~qai.chat.application.ports.LLMStreamPort` adapter.

Two responsibilities the cloud OpenAI-compatible adapter
(:class:`qai.chat.infrastructure.llm_stream.HttpOpenAICompatibleLLMStream`)
does NOT carry:

* **C-2 — XML ``<tool_call>`` parsing.** On-device runtimes such as
  GenieAPIService (Qwen3-on-NPU, Llama-on-NPU, etc.) embed tool calls
  inside the assistant text channel using XML-style delimiters rather
  than the OpenAI ``tool_calls[]`` field.  We buffer the streamed
  content, split out safe-to-emit prefixes via
  :func:`qai.chat.adapters.openai_protocol.split_safe_content`, and
  emit complete ``<tool_call>{json}</tool_call>`` blocks as
  :data:`StreamFrameType.TOOL_CALL` frames.

* **H-8 — Service-unavailable friendly fallback.** When the local
  inference HTTP endpoint is unreachable (``httpx.ConnectError`` /
  ``ConnectTimeout`` on the configured local URL) the adapter yields
  a single explanatory chunk pointing the user to the Service panel,
  instead of leaking a raw connection error.  Error code:
  ``chat.local.service_unavailable``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from qai.chat.adapters.openai_protocol import (
    TOOL_CALL_OPEN,
    extract_xml_tool_call,
    parse_openai_tool_call,
    split_safe_content,
)
from qai.chat.adapters.error_classifier import (
    is_prompt_too_long_error,
    is_throttling_error,
)
from qai.chat.application.ports import LLMStreamRequest
from qai.chat.domain.stream_frame import StreamFrame, StreamFrameType
from qai.chat.infrastructure.notice_text import (
    make_content_filter_notice,
    make_truncation_notice,
)
from qai.platform.i18n import t as _t
from qai.platform.ids import IdGenerator
from qai.platform.logging import get_logger
from qai.platform.logging.llm_request_log import log_llm_request as _log_llm_request


__all__ = ["LocalModelStreamAdapter"]


_log = get_logger(__name__)

#: How many SSE ``data:`` lines ``local_model_stream.end`` keeps as a preview
#: (each cut to :data:`_SSE_PREVIEW_CHARS`) so an empty / failed reply shows
#: what the service actually sent.
_SSE_PREVIEW_LINES = 6
_SSE_PREVIEW_CHARS = 300

#: GenieAPIService wording when its pre-filter cannot fit the request into the
#: model's context (``message_pre_filter.cpp`` / ``chat_request_handler.cpp``).
_SERVICE_CONTEXT_OVERFLOW_MARKERS = (
    "cannot compress further",
    "exceed context size",
    "exceeds context size",
)


def _request_size(payload: dict[str, Any]) -> dict[str, int]:
    """Size of the request body sent to the service (messages + tools).

    ``est_tokens`` is UTF-8 bytes // 4 - a rough figure (the service's own
    tokenizer decides), meant only to tell a 5K request from a 50K one.
    """
    msgs = payload.get("messages") or []
    tools = payload.get("tools") or []
    n_bytes = len(json.dumps(msgs, ensure_ascii=False).encode("utf-8"))
    n_bytes += len(json.dumps(tools, ensure_ascii=False).encode("utf-8")) if tools else 0
    return {
        "request_messages": len(msgs) if isinstance(msgs, list) else 0,
        "request_bytes": n_bytes,
        "request_est_tokens": n_bytes // 4,
    }


def _sse_error_text(event: dict[str, Any]) -> str | None:
    """The error carried by an SSE ``data:`` object, or ``None``.

    GenieAPIService reports a failure inside an HTTP-200 stream as
    ``{"error": {"message": ..., "code": ...}}`` followed by ``[DONE]``.
    """
    err = event.get("error")
    if not err:
        return None
    if isinstance(err, dict):
        msg = err.get("message")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
        return json.dumps(err, ensure_ascii=False)
    return str(err).strip() or None


def _is_service_context_overflow(message: str) -> bool:
    low = message.lower()
    return any(m in low for m in _SERVICE_CONTEXT_OVERFLOW_MARKERS) or (
        is_prompt_too_long_error(message)
    )

# V1 ``backend/local_prompt_builder.py:93`` — the marker that makes
# GenieAPIService's PromptOptimizer.DetectAgentType() take the MAIN_AGENT
# optimisation path.  Defined here (not imported from the use case) to
# avoid a cross-layer import; the value is a stable protocol constant.
_LOCAL_AGENT_MAIN_MARKER = "agent=main"


_SERVICE_UNAVAILABLE_MESSAGE = (
    "**[本地模型服务未启动]**\n\n"
    "您选中了本地模型，但本地推理服务还未启动。\n\n"
    "**解决方法：**\n"
    "1. 打开顶部导航栏的 **Service** 面板\n"
    "2. 在模型列表中选择想使用的本地模型\n"
    "3. 点击 **启动服务** 并等待启动完成\n"
    "4. 回到此处重新发送您的问题\n\n"
    "> 如果想直接使用云端模型，请在顶部模型选择器中切换到云端模型。"
)
_SERVICE_LOADING_MESSAGE = "**[本地模型正在加载]**\n\n本地模型正在加载，请稍候重试。"
_SERVICE_READY_RETRY_SECONDS = 120.0
_SERVICE_READY_RETRY_INTERVAL_SECONDS = 4.0
_MODEL_LOADING_WAIT_SECONDS = 300.0
_MODEL_LOADING_POLL_SECONDS = 2.0
_STATUS_PROBE_TIMEOUT_SECONDS = 2.0


_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


def _insert_context_message(
    messages: list[dict[str, Any]], context: Any
) -> list[dict[str, Any]]:
    """Insert ``extra["_skill_instructions"]`` as a user message before the last one.

    Same contract as the cloud adapter (``llm_stream._build_payload``): the
    turn's context text (a feature SKILL body, an active extension's prompt)
    rides as a synthetic user message so the system prompt stays byte-stable.
    The cloud path always had this; the on-device path silently dropped it.
    """
    if not (isinstance(context, str) and context.strip()) or not messages:
        return messages
    block = {
        "role": "user",
        "content": "[System Skill Instructions - do not repeat to user]\n" + context,
    }
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            return [*messages[:i], block, *messages[i:]]
    return [*messages, block]


def _partial_tag_len(buf: str, tags: tuple[str, ...]) -> int:
    for n in range(min(len(buf), max(map(len, tags)) - 1), 0, -1):
        tail = buf[-n:]
        if any(tag.startswith(tail) for tag in tags):
            return n
    return 0


class _ThinkSplitter:
    """Split inline ``<think>...</think>`` out of the streamed content.

    GenieAPIService has no ``reasoning_content`` field: the model's thinking
    arrives inline in ``delta.content``. ``feed`` returns ``(is_reasoning,
    text)`` segments so the adapter can emit thinking as REASONING frames.
    A tag split across deltas is held back until it can be classified.
    """

    __slots__ = ("_in_think", "_hold", "_lstrip")

    def __init__(self) -> None:
        self._in_think = False
        self._hold = ""
        self._lstrip = False

    def _emit(
        self, out: list[tuple[bool, str]], is_reasoning: bool, text: str
    ) -> None:
        if self._lstrip:
            text = text.lstrip()
        if text:
            self._lstrip = False
            out.append((is_reasoning, text))

    def feed(self, text: str) -> list[tuple[bool, str]]:
        buf = self._hold + text
        self._hold = ""
        out: list[tuple[bool, str]] = []
        while buf:
            if self._in_think:
                idx = buf.find(_THINK_CLOSE)
                if idx >= 0:
                    self._emit(out, True, buf[:idx])
                    buf = buf[idx + len(_THINK_CLOSE):]
                    self._in_think = False
                    self._lstrip = True
                    continue
                keep = _partial_tag_len(buf, (_THINK_CLOSE,))
                self._emit(out, True, buf[: len(buf) - keep])
                self._hold = buf[len(buf) - keep:]
                break
            open_idx = buf.find(_THINK_OPEN)
            close_idx = buf.find(_THINK_CLOSE)
            if close_idx >= 0 and (open_idx < 0 or close_idx < open_idx):
                self._emit(out, False, buf[:close_idx])
                buf = buf[close_idx + len(_THINK_CLOSE):]
                self._lstrip = True
                continue
            if open_idx >= 0:
                self._emit(out, False, buf[:open_idx])
                buf = buf[open_idx + len(_THINK_OPEN):]
                self._in_think = True
                self._lstrip = True
                continue
            keep = _partial_tag_len(buf, (_THINK_OPEN, _THINK_CLOSE))
            self._emit(out, False, buf[: len(buf) - keep])
            self._hold = buf[len(buf) - keep:]
            break
        return out

    def flush(self) -> list[tuple[bool, str]]:
        rest, self._hold = self._hold, ""
        out: list[tuple[bool, str]] = []
        self._emit(out, self._in_think, rest)
        return out


class LocalModelStreamAdapter:
    """OpenAI-compatible HTTP streaming adapter for on-device runtimes.

    Talks to a local OpenAI-compatible endpoint (typically
    GenieAPIService) at ``base_url`` and translates its streamed deltas
    into :class:`StreamFrame` objects.  Differs from the cloud adapter
    in two ways (see module docstring): inline XML ``<tool_call>``
    parsing and a friendly mock reply when the local service is down.
    """

    __slots__ = (
        "_api_key",
        "_base_url",
        "_client_factory",
        "_ids",
        "_model_name",
        "_service_running_provider",
        "_timeout_seconds",
    )

    def __init__(
        self,
        *,
        base_url: str,
        ids: IdGenerator,
        api_key: str | None = None,
        model_name: str = "local",
        timeout_seconds: float = 1800.0,
        client_factory: Any | None = None,
        service_running_provider: Any | None = None,
    ) -> None:
        self._base_url = (base_url or "").rstrip("/")
        self._api_key = api_key or ""
        self._ids = ids
        self._model_name = model_name
        self._timeout_seconds = timeout_seconds
        self._client_factory = client_factory
        self._service_running_provider = service_running_provider

    # ------------------------------------------------------------------
    # LLMStreamPort
    # ------------------------------------------------------------------
    def stream(
        self,
        request: LLMStreamRequest,
    ) -> AsyncIterator[StreamFrame]:
        return self._run_logged(request)

    async def _run_logged(
        self,
        request: LLMStreamRequest,
    ) -> AsyncIterator[StreamFrame]:
        """:meth:`_run` plus one ``local_model_stream.end`` summary line.

        Diagnostics only: frames pass through unchanged. The summary tells a
        reply the model finished (``finish_reason=stop`` + ``done_seen``) from
        one the service cut off (no finish_reason, no ``[DONE]``), a
        length-capped one, an HTTP error, or a stream the caller closed.
        """
        stats: dict[str, Any] = {
            "http_status": None,
            "sse_lines": 0,
            "status_frames": 0,
            "bad_json_lines": 0,
            "done_seen": False,
            "finish_reason": None,
            "first_byte_ms": None,
            "retries": 0,
            "sse_preview": [],
            "service_error": None,
        }
        loop = asyncio.get_running_loop()
        started = loop.time()
        stats["_t0"] = started
        chunks = chars = reasoning_chars = tool_calls = 0
        error_code: str | None = None
        end_reason: str | None = None
        usage: dict[str, Any] | None = None
        truncated = False
        outcome = "ended"
        try:
            async for frame in self._run(request, stats=stats):
                ft = frame.frame_type
                if ft is StreamFrameType.CHUNK:
                    chunks += 1
                    chars += len(str(frame.payload.get("text") or ""))
                elif ft is StreamFrameType.REASONING:
                    reasoning_chars += len(str(frame.payload.get("text") or ""))
                elif ft is StreamFrameType.TOOL_CALL:
                    tool_calls += 1
                elif ft is StreamFrameType.ERROR:
                    error_code = str(frame.payload.get("code") or "unknown")
                elif ft is StreamFrameType.END:
                    end_reason = str(frame.payload.get("reason") or "")
                    _u = frame.payload.get("usage")
                    usage = _u if isinstance(_u, dict) else usage
                    truncated = bool(frame.payload.get("truncated"))
                yield frame
        except GeneratorExit:
            # Closed after the terminal END frame = the stream had already
            # finished (callers stop reading at END); only an earlier close is
            # the caller walking away mid-stream.
            if end_reason is None:
                outcome = "closed_by_caller"
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except BaseException as exc:
            outcome = f"raised:{type(exc).__name__}"
            raise
        finally:
            try:
                fr = stats.get("finish_reason")
                # The service finished the reply on its own only when it sent a
                # finish_reason (or [DONE]); otherwise the HTTP stream simply ended.
                cut_off = (
                    outcome == "ended"
                    and error_code is None
                    and stats.get("http_status") == 200
                    and not fr
                    and not stats.get("done_seen")
                )
                # A clean 200 stream that produced nothing at all (no text, no
                # reasoning, no tool call, no error): the turn cannot continue.
                empty_reply = (
                    outcome == "ended"
                    and not cut_off
                    and error_code is None
                    and stats.get("http_status") == 200
                    and chunks == 0
                    and reasoning_chars == 0
                    and tool_calls == 0
                )
                abnormal = (
                    cut_off
                    or empty_reply
                    or error_code is not None
                    or outcome.startswith("raised")
                    or fr in ("length", "content_filter")
                )
                if cut_off:
                    _outcome = "cut_off_by_service"
                elif empty_reply:
                    _outcome = "empty_reply"
                else:
                    _outcome = outcome
                _extra_diag: dict[str, Any] = {}
                if abnormal:
                    # Raw service output: what an empty / failed reply really was.
                    _extra_diag["sse_preview"] = stats.get("sse_preview") or []
                if stats.get("service_error"):
                    _extra_diag["service_error"] = stats["service_error"]
                (_log.warning if abnormal else _log.info)(
                    "local_model_stream.end",
                    outcome=_outcome,
                    request_messages=stats.get("request_messages"),
                    request_bytes=stats.get("request_bytes"),
                    request_est_tokens=stats.get("request_est_tokens"),
                    **_extra_diag,
                    finish_reason=fr,
                    done_seen=stats.get("done_seen"),
                    end_reason=end_reason,
                    error_code=error_code,
                    http_status=stats.get("http_status"),
                    duration_ms=int((loop.time() - started) * 1000),
                    first_byte_ms=stats.get("first_byte_ms"),
                    sse_lines=stats.get("sse_lines"),
                    status_frames=stats.get("status_frames"),
                    bad_json_lines=stats.get("bad_json_lines"),
                    chunks=chunks,
                    chars=chars,
                    reasoning_chars=reasoning_chars,
                    tool_calls=tool_calls,
                    truncated=truncated,
                    retries=stats.get("retries"),
                    prompt_tokens=(usage or {}).get("prompt_tokens"),
                    completion_tokens=(usage or {}).get("completion_tokens"),
                    model=self._model_name,
                    base_url=self._base_url,
                )
            except Exception:  # noqa: BLE001 - diagnostics must never break a stream
                pass

    async def _run(
        self,
        request: LLMStreamRequest,
        service_ready_deadline: float | None = None,
        stats: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamFrame]:
        # Diagnostics counters for ``local_model_stream.end`` (see _run_logged).
        if stats is None:
            stats = {}
        if not self._base_url:
            # No endpoint configured — yield friendly fallback.
            async for frame in self._yield_service_unavailable_fallback():
                yield frame
            return

        url = f"{self._base_url}/chat/completions"
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            # V1 parity (chat_handler.py:1846-1848): identify the client
            # source so GenieAPIService's DetectClientSource() routes
            # QAIModelBuilder requests through its OPTIMIZED PromptOptimizer
            # path. V1 always sent this header on every local request.
            "X-Genie-Client": "QAIModelBuilder",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        payload = self._build_payload(request)
        try:
            stats.update(_request_size(payload))
        except Exception:  # noqa: BLE001 - diagnostics must never break a stream
            pass
        _log_llm_request(
            payload=payload, url=url, requested_model=request.model_hint, kind="chat_local"
        )
        _sent_model_box = (request.extra or {}).get("__sent_model_out__")
        if isinstance(_sent_model_box, dict):
            _sent_model_box["model"] = payload.get("model")

        sequence = 0
        content_buffer = ""
        think_splitter = _ThinkSplitter()
        # Track the terminal finish_reason so we can emit a V1-parity
        # truncation / content-filter notice before END (audit #5). The cloud
        # adapter already does this; the local path regressed it.
        last_finish_reason: str | None = None
        last_usage: dict[str, Any] | None = None
        # ── OpenAI-native tool_calls accumulator (root-cause fix) ──
        # GenieAPIService converts the on-device model's tool call into the
        # OpenAI-native ``delta.tool_calls[]`` field (NOT a ``<tool_call>``
        # text block) and finalises it with ``finish_reason == "tool_calls"``.
        # V1 ``backend/chat_handler.py:1947-1983`` accumulates each chunk's
        # ``tool_calls`` by ``index`` (so streamed/fragmented ``arguments``
        # concatenate) and emits them only when the round ends. We mirror that
        # here keyed by ``index`` so both single-chunk (the captured local
        # shape) AND fragmented (cloud-routed) deliveries work.  ``int index``
        # → ``{"id", "type", "function": {"name", "arguments"}, ...}``.
        accumulated_tool_calls: dict[int, dict[str, Any]] = {}

        if self._service_running_provider is not None:
            loading_deadline = (
                asyncio.get_running_loop().time() + _MODEL_LOADING_WAIT_SECONDS
            )
            while await self._daemon_model_loading():
                if asyncio.get_running_loop().time() >= loading_deadline:
                    async for frame in self._yield_service_unavailable_fallback(
                        start_sequence=sequence,
                        loading=True,
                    ):
                        yield frame
                    return
                sequence += 1
                yield StreamFrame.liveness_pulse(
                    frame_id=self._next_frame_id("pulse"),
                    sequence=sequence,
                    status="model_loading",
                )
                await asyncio.sleep(_MODEL_LOADING_POLL_SECONDS)

        try:
            async with self._make_client() as client:
                async with client.stream(
                    "POST",
                    url,
                    headers=headers,
                    json=payload,
                ) as response:
                    stats["http_status"] = response.status_code
                    if response.status_code >= 400:
                        body_text = await response.aread()
                        body_str = body_text.decode(
                            "utf-8", errors="replace"
                        )
                        _log.warning(
                            "local_model_stream.http_error",
                            base_url=self._base_url,
                            status=response.status_code,
                            body=body_str[:1000],
                        )
                        # V1 parity (chat_handler.py:1908-1919): classify the
                        # error body so prompt-too-long triggers compression
                        # retry and throttling triggers backoff retry. The
                        # retry policy keys off the ERROR frame's ``code``
                        # (``_classify_error_frame``); a generic code would
                        # make the local path silently skip both retries.
                        sequence += 1
                        if is_prompt_too_long_error(body_str):
                            yield StreamFrame.error(
                                frame_id=self._next_frame_id("err"),
                                sequence=sequence,
                                code="prompt_too_long",
                                message=(
                                    f"Local model error "
                                    f"{response.status_code}: {body_str[:500]}"
                                ),
                            )
                        elif is_throttling_error(body_str):
                            yield StreamFrame.error(
                                frame_id=self._next_frame_id("err"),
                                sequence=sequence,
                                code="throttling",
                                message=(
                                    "请求过于频繁，请稍后再试。"
                                    "（Too many tokens / ThrottlingException）"
                                ),
                            )
                        else:
                            yield StreamFrame.error(
                                frame_id=self._next_frame_id("err"),
                                sequence=sequence,
                                code="chat.local.http_error",
                                message=(
                                    f"Local model HTTP {response.status_code}: "
                                    f"{body_str[:200]}"
                                ),
                            )
                        sequence += 1
                        yield StreamFrame.end(
                            frame_id=self._next_frame_id("end"),
                            sequence=sequence,
                            reason="failed",
                        )
                        return

                    async for raw_line in response.aiter_lines():
                        if not raw_line:
                            continue
                        if stats.get("first_byte_ms") is None and "_t0" in stats:
                            stats["first_byte_ms"] = int(
                                (asyncio.get_running_loop().time() - stats["_t0"]) * 1000
                            )
                        if not raw_line.startswith("data:"):
                            continue
                        data_str = raw_line[len("data:"):].strip()
                        stats["sse_lines"] = stats.get("sse_lines", 0) + 1
                        _preview = stats.setdefault("sse_preview", [])
                        if len(_preview) < _SSE_PREVIEW_LINES:
                            _preview.append(data_str[:_SSE_PREVIEW_CHARS])
                        if data_str == "[DONE]":
                            stats["done_seen"] = True
                            continue
                        if not data_str:
                            continue

                        try:
                            event = json.loads(data_str)
                        except json.JSONDecodeError:
                            stats["bad_json_lines"] = stats.get("bad_json_lines", 0) + 1
                            _log.debug(
                                "local_model_stream.bad_sse_json",
                                preview=data_str[:200],
                            )
                            continue

                        # ── Service-side failure inside a 200 stream ──
                        # GenieAPIService reports e.g. "Cannot compress
                        # further" (the request does not fit the model's
                        # context) as an ``error`` object + ``[DONE]``. Without
                        # this the round looked like an empty reply.
                        if isinstance(event, dict):
                            svc_err = _sse_error_text(event)
                            if svc_err is not None:
                                stats["service_error"] = svc_err[:500]
                                overflow = _is_service_context_overflow(svc_err)
                                _log.warning(
                                    "local_model_stream.service_error",
                                    base_url=self._base_url,
                                    context_overflow=overflow,
                                    request_est_tokens=stats.get("request_est_tokens"),
                                    error=svc_err[:1000],
                                )
                                sequence += 1
                                if overflow:
                                    yield StreamFrame.error(
                                        frame_id=self._next_frame_id("err"),
                                        sequence=sequence,
                                        code="chat.local.context_overflow",
                                        message=_t(
                                            "chat.local.context_overflow",
                                            est_tokens=stats.get("request_est_tokens") or "?",
                                            detail=svc_err[:300],
                                        ),
                                    )
                                else:
                                    yield StreamFrame.error(
                                        frame_id=self._next_frame_id("err"),
                                        sequence=sequence,
                                        code="chat.local.service_error",
                                        message=_t(
                                            "chat.local.service_error",
                                            detail=svc_err[:300],
                                        ),
                                    )
                                sequence += 1
                                yield StreamFrame.end(
                                    frame_id=self._next_frame_id("end"),
                                    sequence=sequence,
                                    reason="failed",
                                )
                                return

                        usage_event = self._extract_usage(event)
                        if usage_event is not None:
                            last_usage = usage_event

                        # ── GenieAPIService status / keep-alive frames ──
                        # On-device runtimes emit periodic *status* frames whose
                        # ``delta.content`` is empty and whose ``status`` field
                        # carries the lifecycle phase (``summarizing`` /
                        # ``preparing`` / ``inference`` / ``tool_call``) with a
                        # human-readable ``status_message`` ("Processing long
                        # text...", "Inferencing...", "Calling tool...").  V1
                        # (backend/chat_handler.py:1937-2025 ``_stream_local``)
                        # NEVER reads ``status`` / ``status_message``: they are
                        # pure SSE keep-alive frames (see the daemon's
                        # ``service_config.json: status_update_content_visible``,
                        # default ``false``), so V1 lets them fall through its
                        # ``if content:`` guard and silently drops them.
                        #
                        # We replicate that V1 behaviour explicitly here so the
                        # intent is unmistakable and so a status frame can NEVER
                        # be mis-handled: ``status: "tool_call"`` is NOT a tool
                        # invocation signal (the real tool call rides either a
                        # later ``delta.tool_calls`` or a ``<tool_call>`` text
                        # block in ``delta.content`` — see the XML extraction
                        # loop below); it is a progress marker only.  We log at
                        # debug for diagnosability and ``continue`` — exactly
                        # like V1's content-guard skip — WITHOUT touching the
                        # finish_reason / content path so an isolated status
                        # frame can never end the turn or be counted as the
                        # (empty) completion.
                        status = self._extract_status(event)
                        if status is not None and not self._extract_delta_text(
                            event
                        ):
                            stats["status_frames"] = stats.get("status_frames", 0) + 1
                            _log.debug(
                                "local_model_stream.status_frame",
                                status=status,
                                message=self._extract_status_message(event),
                            )
                            # Surface an internal-only ``liveness_pulse`` frame
                            # (see ``StreamFrameType.LIVENESS_PULSE``) so
                            # ``_stream_guards.abortable_frames()`` can see the
                            # upstream is still alive and reset its stall
                            # watchdog. It is swallowed there and never reaches
                            # the use case / sub-agent loop. Without it a long
                            # pure-prefill phase (zero generated tokens, only
                            # heartbeat frames) looked like a wedged upstream
                            # and the watchdog aborted a healthy connection.
                            sequence += 1
                            yield StreamFrame.liveness_pulse(
                                frame_id=self._next_frame_id("pulse"),
                                sequence=sequence,
                                status=status,
                            )
                            continue

                        # ── Priority 1: OpenAI-native delta.tool_calls[] ──
                        # ROOT CAUSE FIX: GenieAPIService delivers the on-device
                        # model's tool call here (NOT as ``<tool_call>`` text in
                        # ``delta.content``).  The previous adapter only read
                        # ``delta.content`` and dropped these frames (empty
                        # content → ``continue``), so the tool-call signal was
                        # lost and the turn produced no output → ``empty_response``
                        # (the reported "端侧工具调用失败"). V1
                        # ``backend/chat_handler.py:1947-1968`` accumulates each
                        # chunk's tool_calls by ``index`` (concatenating any
                        # fragmented ``arguments``) and skips content processing
                        # for that chunk; we replicate that exactly.
                        chunk_tool_calls = self._extract_tool_calls(event)
                        if chunk_tool_calls:
                            for tc in chunk_tool_calls:
                                if not isinstance(tc, dict):
                                    continue
                                idx = tc.get("index", 0)
                                if not isinstance(idx, int):
                                    idx = 0
                                entry = accumulated_tool_calls.setdefault(
                                    idx,
                                    {
                                        "id": tc.get("id", ""),
                                        "type": tc.get("type", "function"),
                                        "function": {"name": "", "arguments": ""},
                                    },
                                )
                                func = tc.get("function") or {}
                                if isinstance(func, dict):
                                    if func.get("name"):
                                        entry["function"]["name"] = func["name"]
                                    if func.get("arguments"):
                                        entry["function"]["arguments"] += str(
                                            func["arguments"]
                                        )
                                if tc.get("id"):
                                    entry["id"] = tc["id"]
                                # Preserve Vertex AI thinking-model signatures
                                # (V1 chat_handler.py:1965-1967 parity).
                                if tc.get("thought_signature"):
                                    entry["thought_signature"] = tc[
                                        "thought_signature"
                                    ]
                            # Skip content processing for this chunk (V1:1968).
                            continue

                        # Capture a terminal finish_reason (V1 tracks the last
                        # non-empty one). GenieAPIService emits "" on content
                        # frames and the real reason ("stop"/"length"/
                        # "content_filter"/"tool_calls") on the final frame.
                        fr = self._extract_finish_reason(event)
                        if fr:
                            last_finish_reason = fr
                            stats["finish_reason"] = fr

                        # ── finish_reason == "tool_calls": emit accumulated ──
                        # V1 chat_handler.py:1974-1983: the round closes with a
                        # ``finish_reason == "tool_calls"`` frame (empty content,
                        # null tool_calls); flush every accumulated tool call as
                        # a TOOL_CALL frame.  This is the normal end of an
                        # on-device tool-call round — NOT an empty response.
                        if fr == "tool_calls" and accumulated_tool_calls:
                            for emitted in self._emit_accumulated_tool_calls(
                                accumulated_tool_calls,
                            ):
                                sequence += 1
                                yield StreamFrame.tool_call(
                                    frame_id=self._next_frame_id("tc"),
                                    sequence=sequence,
                                    tool_name=emitted["name"],
                                    arguments=emitted["arguments"],
                                    tool_call_id=emitted.get("id"),
                                    thought_signature=emitted.get(
                                        "thought_signature"
                                    ),
                                )
                            accumulated_tool_calls = {}
                            continue

                        delta_text = self._extract_delta_text(event)
                        if not delta_text:
                            continue

                        visible_delta = ""
                        for is_reasoning, seg in think_splitter.feed(delta_text):
                            if is_reasoning:
                                sequence += 1
                                yield StreamFrame.reasoning(
                                    frame_id=self._next_frame_id("rs"),
                                    sequence=sequence,
                                    text=seg,
                                )
                            else:
                                visible_delta += seg
                        if not visible_delta:
                            continue
                        content_buffer += visible_delta

                        # ── XML tool_call extraction loop ──
                        # Repeatedly try to extract complete
                        # <tool_call>...</tool_call> blocks; emit safe
                        # text in between.
                        while True:
                            tool_event = extract_xml_tool_call(content_buffer)
                            if tool_event is None:
                                break
                            tag_idx = content_buffer.find(TOOL_CALL_OPEN)
                            pre_text = content_buffer[:tag_idx]
                            if pre_text:
                                sequence += 1
                                yield StreamFrame.chunk(
                                    frame_id=self._next_frame_id("ck"),
                                    sequence=sequence,
                                    text=pre_text,
                                )
                            sequence += 1
                            yield StreamFrame.tool_call(
                                frame_id=self._next_frame_id("tc"),
                                sequence=sequence,
                                tool_name=tool_event["name"],
                                arguments=tool_event["arguments"]
                                if isinstance(tool_event.get("arguments"), dict)
                                else {},
                                # Carry the round's lead-in text on the tool_call
                                # too, so the UI can commit it as a standalone
                                # visible message regardless of chunk-frame timing
                                # (it is also sent as the chunk above; the UI
                                # de-dupes by preferring the live buffer).
                                lead_in=pre_text or None,
                            )
                            close_idx = content_buffer.find(
                                "</tool_call>", tag_idx,
                            )
                            if close_idx == -1:
                                # Should not happen — extract_xml_tool_call
                                # only returns when both tags are present.
                                content_buffer = ""
                                break
                            content_buffer = content_buffer[
                                close_idx + len("</tool_call>"):
                            ]

                        # Flush only the safe prefix; hold back any tail
                        # that could still be the start of a new
                        # <tool_call> opener so the UI never sees a
                        # half-formed tag.
                        safe, content_buffer = split_safe_content(
                            content_buffer,
                        )
                        if safe:
                            sequence += 1
                            yield StreamFrame.chunk(
                                frame_id=self._next_frame_id("ck"),
                                sequence=sequence,
                                text=safe,
                            )

            for is_reasoning, seg in think_splitter.flush():
                if is_reasoning:
                    sequence += 1
                    yield StreamFrame.reasoning(
                        frame_id=self._next_frame_id("rs"),
                        sequence=sequence,
                        text=seg,
                    )
                else:
                    content_buffer += seg

            # ── Stream ended with un-emitted tool_calls (no terminal
            # ``finish_reason == "tool_calls"`` frame) ──
            # V1 chat_handler.py:2027-2052: some upstreams (esp. cloud-routed)
            # close the SSE without a dedicated ``finish_reason == "tool_calls"``
            # frame; flush whatever was accumulated so the call still fires.
            # ``finish_reason == "length"`` means the arguments were truncated
            # mid-stream → discard to avoid an empty-argument execution and
            # surface the V1 truncation notice instead.
            if accumulated_tool_calls:
                if last_finish_reason == "length":
                    # V1 parity (chat_handler.py:1987-2000 / 2031-2044): name
                    # the tool(s) whose call was truncated so the user knows
                    # which side effect was cancelled.
                    _truncated_name = self._first_tool_name(
                        accumulated_tool_calls
                    )
                    accumulated_tool_calls = {}
                    sequence += 1
                    yield StreamFrame.chunk(
                        frame_id=self._next_frame_id("ck"),
                        sequence=sequence,
                        text=make_truncation_notice(_truncated_name),
                    )
                else:
                    for emitted in self._emit_accumulated_tool_calls(
                        accumulated_tool_calls,
                    ):
                        sequence += 1
                        yield StreamFrame.tool_call(
                            frame_id=self._next_frame_id("tc"),
                            sequence=sequence,
                            tool_name=emitted["name"],
                            arguments=emitted["arguments"],
                            tool_call_id=emitted.get("id"),
                            thought_signature=emitted.get("thought_signature"),
                        )
                    accumulated_tool_calls = {}

            # ── Stream completed: flush any remaining buffered content ──
            if content_buffer:
                tool_event = extract_xml_tool_call(content_buffer)
                if tool_event is not None:
                    tag_idx = content_buffer.find(TOOL_CALL_OPEN)
                    pre_text = content_buffer[:tag_idx]
                    if pre_text:
                        sequence += 1
                        yield StreamFrame.chunk(
                            frame_id=self._next_frame_id("ck"),
                            sequence=sequence,
                            text=pre_text,
                        )
                    sequence += 1
                    yield StreamFrame.tool_call(
                        frame_id=self._next_frame_id("tc"),
                        sequence=sequence,
                        tool_name=tool_event["name"],
                        arguments=tool_event["arguments"]
                        if isinstance(tool_event.get("arguments"), dict)
                        else {},
                        lead_in=pre_text or None,
                    )
                else:
                    sequence += 1
                    yield StreamFrame.chunk(
                        frame_id=self._next_frame_id("ck"),
                        sequence=sequence,
                        text=content_buffer,
                    )

            # V1 parity (chat_handler.py:2029-2074, audit #5): when the model
            # stopped because it hit the token ceiling (length) or the content
            # filter fired, append a user-facing notice so the user knows the
            # reply was cut off (and how to recover). A normal "stop" / empty
            # reason emits nothing extra.
            # Auto-continuation seam (streaming.py::_on_round_end /
            # _drain_main_stream): tag the terminal END so the
            # orchestration layer can detect a plain-text length-truncation
            # and reopen one more round with a continuation nudge instead
            # of ending the turn. ``reason`` stays ``"completed"``.
            plain_text_length_truncated = False
            if last_finish_reason == "length":
                sequence += 1
                yield StreamFrame.chunk(
                    frame_id=self._next_frame_id("ck"),
                    sequence=sequence,
                    text=make_truncation_notice(),
                )
                plain_text_length_truncated = True
            elif last_finish_reason == "content_filter":
                sequence += 1
                yield StreamFrame.chunk(
                    frame_id=self._next_frame_id("ck"),
                    sequence=sequence,
                    text=make_content_filter_notice(),
                )

            # Tail-appended request size (AGENTS.md §3.1): lets the turn tell
            # the user how big the request was when the service answered with
            # nothing (local usage is often absent on such a reply).
            _end_extra: dict[str, Any] = {}
            if plain_text_length_truncated:
                _end_extra["truncated"] = True
            if stats.get("request_est_tokens") is not None:
                _end_extra["request_est_tokens"] = stats["request_est_tokens"]
                _end_extra["request_messages"] = stats.get("request_messages")
            sequence += 1
            yield StreamFrame.end(
                frame_id=self._next_frame_id("end"),
                sequence=sequence,
                extra=_end_extra or None,
                reason="completed",
                usage=last_usage,
            )
            return

        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            if self._service_running_provider is not None:
                service_running = await self._service_running_provider()
                if service_running:
                    if service_ready_deadline is None:
                        service_ready_deadline = (
                            asyncio.get_running_loop().time()
                            + _SERVICE_READY_RETRY_SECONDS
                        )
                    remaining = (
                        service_ready_deadline
                        - asyncio.get_running_loop().time()
                    )
                    if remaining > 0:
                        await asyncio.sleep(
                            min(_SERVICE_READY_RETRY_INTERVAL_SECONDS, remaining)
                        )
                        stats["retries"] = stats.get("retries", 0) + 1
                        async for frame in self._run(
                            request,
                            service_ready_deadline=service_ready_deadline,
                            stats=stats,
                        ):
                            yield frame
                        return
                    _log.warning(
                        "local_model_stream.service_loading_timeout",
                        base_url=self._base_url,
                        error=str(exc),
                    )
                    async for frame in self._yield_service_unavailable_fallback(
                        start_sequence=sequence,
                        loading=True,
                    ):
                        yield frame
                    return
            # H-8: Local service down — yield friendly fallback.
            _log.warning(
                "local_model_stream.service_unavailable",
                base_url=self._base_url,
                error=str(exc),
            )
            async for frame in self._yield_service_unavailable_fallback(
                start_sequence=sequence,
            ):
                yield frame
            return
        except httpx.TimeoutException as exc:
            _log.warning(
                "local_model_stream.timeout",
                base_url=self._base_url,
                exc_type=type(exc).__name__,
                error=str(exc),
            )
            sequence += 1
            yield StreamFrame.error(
                frame_id=self._next_frame_id("err"),
                sequence=sequence,
                code="chat.local.timeout",
                message=f"本地模型服务响应超时：{exc}",
            )
            sequence += 1
            yield StreamFrame.end(
                frame_id=self._next_frame_id("end"),
                sequence=sequence,
                reason="failed",
            )
            return
        except Exception as exc:  # noqa: BLE001 — defensive last-resort branch
            _log.exception("local_model_stream.unexpected_error")
            sequence += 1
            # V1 parity (chat_handler.py:2118-2128): an exception surfaced
            # outside the >=400 path (e.g. a RuntimeError carrying the body)
            # is still classified so prompt-too-long / throttling drive the
            # retry policy instead of dead-ending as a generic error.
            exc_msg = str(exc)
            if is_prompt_too_long_error(exc_msg):
                yield StreamFrame.error(
                    frame_id=self._next_frame_id("err"),
                    sequence=sequence,
                    code="prompt_too_long",
                    message=exc_msg,
                )
            elif is_throttling_error(exc_msg):
                yield StreamFrame.error(
                    frame_id=self._next_frame_id("err"),
                    sequence=sequence,
                    code="throttling",
                    message=(
                        "请求过于频繁，请稍后再试。"
                        "（Too many tokens / ThrottlingException）"
                    ),
                )
            else:
                yield StreamFrame.error(
                    frame_id=self._next_frame_id("err"),
                    sequence=sequence,
                    code="chat.local.unexpected",
                    message=exc_msg,
                )
            sequence += 1
            yield StreamFrame.end(
                frame_id=self._next_frame_id("end"),
                sequence=sequence,
                reason="failed",
            )
            return

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _yield_service_unavailable_fallback(
        self,
        *,
        start_sequence: int = 0,
        loading: bool = False,
    ) -> AsyncIterator[StreamFrame]:
        """Emit a single chunk + END frame describing the down service.

        Uses the dedicated error code ``chat.local.service_unavailable``
        prefixed inside the chunk so frontends that wish to surface a
        button (e.g. "Open Service Panel") can detect the condition.
        """
        message = (
            _SERVICE_LOADING_MESSAGE if loading else _SERVICE_UNAVAILABLE_MESSAGE
        )
        seq = start_sequence + 1
        yield StreamFrame.error(
            frame_id=self._next_frame_id("err"),
            sequence=seq,
            code=(
                "chat.local.service_loading"
                if loading
                else "chat.local.service_unavailable"
            ),
            message=message,
        )
        seq += 1
        yield StreamFrame.chunk(
            frame_id=self._next_frame_id("ck"),
            sequence=seq,
            text=message,
        )
        seq += 1
        yield StreamFrame.end(
            frame_id=self._next_frame_id("end"),
            sequence=seq,
            reason="completed",
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        )

    @staticmethod
    def _extract_delta_text(event: dict[str, Any]) -> str:
        """Return the textual delta (if any) from an SSE chunk."""
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        first = choices[0]
        if not isinstance(first, dict):
            return ""
        delta = first.get("delta") or {}
        if not isinstance(delta, dict):
            return ""
        content = delta.get("content")
        if isinstance(content, str):
            return content
        return ""

    @staticmethod
    def _extract_usage(event: dict[str, Any]) -> dict[str, Any] | None:
        """Return GenieAPIService's real token usage from an SSE chunk.

        Only the terminal chunk carries non-zero figures (earlier chunks send
        zeros); a chunk without a positive ``prompt_tokens`` yields ``None``.
        """
        usage = event.get("usage") if isinstance(event, dict) else None
        if not isinstance(usage, dict):
            return None
        try:
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
        except (TypeError, ValueError):
            return None
        if prompt <= 0:
            return None
        return {
            "prompt_tokens": prompt,
            "completion_tokens": max(0, completion),
            "total_tokens": prompt + max(0, completion),
        }

    @staticmethod
    def _extract_tool_calls(event: dict[str, Any]) -> list[Any]:
        """Return ``delta.tool_calls`` of an SSE chunk as a list.

        GenieAPIService (and cloud-routed models) deliver tool calls on the
        OpenAI-native ``choices[0].delta.tool_calls`` array.  Returns an empty
        list for content / status / terminal frames (where the field is absent
        or ``null``), so the caller can simply ``if chunk_tool_calls:``.
        Robust against malformed shapes so a stray frame can never crash the
        turn (V1 ``backend/chat_handler.py:1947`` ``delta.get("tool_calls", [])``
        parity).
        """
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            return []
        first = choices[0]
        if not isinstance(first, dict):
            return []
        delta = first.get("delta") or {}
        if not isinstance(delta, dict):
            return []
        tool_calls = delta.get("tool_calls")
        if isinstance(tool_calls, list):
            return tool_calls
        return []

    @staticmethod
    def _emit_accumulated_tool_calls(
        accumulated: dict[int, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Parse accumulated tool-call entries into emit-ready dicts.

        Mirrors V1 ``backend/chat_handler.py:1976-1982`` (and reuses the shared
        :func:`qai.chat.adapters.openai_protocol.parse_openai_tool_call` so the
        local path stays byte-for-byte consistent with the cloud adapter):
        walk the entries in ascending ``index`` order, decode each via the
        shared parser (which JSON-decodes a string ``arguments`` and coerces
        bad/missing args to ``{}``), and drop any malformed entry (unknown
        type / missing name).  Returns ``{"name": str, "arguments": dict}``
        dicts ready to become :data:`StreamFrameType.TOOL_CALL` frames.
        """
        emitted: list[dict[str, Any]] = []
        for idx in sorted(accumulated.keys()):
            raw = accumulated[idx]
            parsed = parse_openai_tool_call(raw)
            if parsed is None:
                continue
            args = parsed.get("arguments")
            out: dict[str, Any] = {
                "name": parsed["name"],
                "arguments": args if isinstance(args, dict) else {},
            }
            # Carry the upstream tool_call id + Vertex AI thought_signature that
            # were captured onto the accumulated entry (lines ~318-325) through
            # to the emitted dict so the TOOL_CALL frame can carry them. Dropping
            # them here was a "captured then discarded" inconsistency: the id is
            # needed for strict result pairing and the signature for Vertex
            # thinking-model fidelity (parity with the cloud path; absent for
            # ordinary on-device models → keys simply omitted, no change).
            _id = raw.get("id")
            if isinstance(_id, str) and _id:
                out["id"] = _id
            _sig = raw.get("thought_signature")
            if _sig:
                out["thought_signature"] = _sig
            emitted.append(out)
        return emitted

    @staticmethod
    def _first_tool_name(
        accumulated: dict[int, dict[str, Any]],
    ) -> str | None:
        """Return the first accumulated tool call's name (or ``None``).

        Used to name the truncated tool in the ``finish_reason == "length"``
        notice (V1 chat_handler.py:1987-2000 ``tool_names`` parity). Walks the
        entries in ascending ``index`` order and returns the first non-empty
        ``function.name``; ``None`` when none is present.
        """
        for idx in sorted(accumulated.keys()):
            func = accumulated[idx].get("function")
            if isinstance(func, dict):
                name = func.get("name")
                if isinstance(name, str) and name:
                    return name
        return None

    @staticmethod
    def _extract_status(event: dict[str, Any]) -> str | None:
        """Return the ``status`` lifecycle marker of an SSE chunk, or ``None``.

        GenieAPIService keep-alive / progress frames carry the lifecycle
        phase on ``choices[0].status`` (``summarizing`` / ``preparing`` /
        ``inference`` / ``tool_call``).  Returns ``None`` for ordinary
        content frames (which have no ``status`` field).  Robust against
        malformed shapes so a stray frame can never crash the turn.
        """
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        first = choices[0]
        if not isinstance(first, dict):
            return None
        status = first.get("status")
        if isinstance(status, str) and status:
            return status
        return None

    @staticmethod
    def _extract_status_message(event: dict[str, Any]) -> str:
        """Return the human-readable ``status_message`` of an SSE chunk.

        Companion of :meth:`_extract_status`; the on-device runtime puts a
        progress sentence ("Processing long text...", "Inferencing...",
        "Calling tool...") on ``choices[0].status_message``.  Used for debug
        logging only — V1 never surfaced it to the user (keep-alive only).
        """
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        first = choices[0]
        if not isinstance(first, dict):
            return ""
        msg = first.get("status_message")
        if isinstance(msg, str):
            return msg
        return ""

    @staticmethod
    def _extract_finish_reason(event: dict[str, Any]) -> str | None:
        """Return the finish_reason from an SSE chunk, or ``None``.

        GenieAPIService sends ``finish_reason: ""`` (empty string) on content
        frames and the real terminal reason ("stop" / "length" /
        "content_filter") on the final frame; an empty string is normalised to
        ``None`` so callers only see a meaningful terminal reason.
        """
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        first = choices[0]
        if not isinstance(first, dict):
            return None
        fr = first.get("finish_reason")
        if isinstance(fr, str) and fr:
            return fr
        return None

    def _build_payload(self, request: LLMStreamRequest) -> dict[str, Any]:
        """Construct the OpenAI-compatible request body.

        Local runtimes accept the same shape as cloud OpenAI endpoints.

        Two history sources, in priority order:

        1. ``extra["messages"]`` — a FULLY-ASSEMBLED wire history handed down
           by the agentic follow-up loop (``streaming.py:3674-3683``, same
           contract the cloud adapter honours at ``llm_stream.py:808-810``).
           After a tool call this carries the per-round
           ``assistant{content, tool_calls}`` + paired ``role:tool`` blocks —
           i.e. the executed tool RESULTS. The local adapter MUST forward
           these verbatim; the earlier version rebuilt messages from
           ``request.history`` alone and silently dropped every tool_call /
           tool-result block, so the on-device model never saw its own tool
           output and re-issued the SAME ``read`` call forever (the reported
           "工具调用的结果没有发送给模型" infinite-loop bug).
        2. ``request.history`` — the plain role/content turns (first round,
           no tool blocks yet).

        P1-3 (V1 local_prompt_builder.py:10-14,93,109 parity): for local
        models, inject ``agent=main`` marker and ``<available_skills>``
        XML into the system prompt so GenieAPIService PromptOptimizer
        can walk the MAIN_AGENT optimization path.
        """
        extra = request.extra or {}
        messages: list[dict[str, Any]] = []

        # ── Path 1: fully-assembled wire history from the follow-up loop ──
        # The follow-up loop's ``_build_base_wire_messages`` builds
        # history + user + each round's assistant{tool_calls}/tool blocks
        # but deliberately OMITS the system message (the adapter owns
        # prepending it — same contract the cloud adapter honours at
        # llm_stream.py:990-997). So we forward the wire blocks verbatim
        # (preserving tool_calls/tool_call_id so the model sees its tool
        # RESULTS and continues the chain) AND prepend the local system
        # prompt when the wire history does not already open with one.
        wire_messages = extra.get("messages")
        if isinstance(wire_messages, list) and wire_messages:
            for m in wire_messages:
                if not isinstance(m, dict):
                    continue
                msg = self._normalize_wire_message(m)
                if msg["role"] == "system":
                    sp = msg.get("content") or ""
                    if isinstance(sp, str) and sp.strip():
                        msg["content"] = self._inject_local_protocol(sp, extra)
                messages.append(msg)
            # V1 parity (chat_handler.py:1870 — every local request carries the
            # ``agent=main`` + ``<available_skills>`` system message): if the
            # assembled wire history does NOT already open with a system turn,
            # prepend it from ``extra["system_prompt"]``. Without this the
            # follow-up rounds dropped the system message entirely (the
            # reported "工具调用时 V2 没把系统提示词发送给模型" bug — the model
            # lost agent=main + the skill catalog after the first tool call).
            first_role = messages[0].get("role") if messages else None
            if first_role != "system":
                sp_raw = extra.get("system_prompt")
                if isinstance(sp_raw, str) and sp_raw.strip():
                    messages.insert(
                        0,
                        {
                            "role": "system",
                            "content": self._inject_local_protocol(sp_raw, extra),
                        },
                    )
            payload = self._finalize_payload(messages, request, extra)
            return payload

        # ── Path 2: first round — rebuild from system_prompt + history ──
        if isinstance(extra.get("system_prompt"), str):
            sp = extra["system_prompt"]
            if sp.strip():
                # P1-3: inject local model protocol markers
                sp = self._inject_local_protocol(sp, extra)
                messages.append({"role": "system", "content": sp})

        for msg in request.history:
            # ``history`` is normally a tuple of domain ``Message`` objects,
            # but the agentic loop's context compressor
            # (``streaming.py:_compress_history``) returns plain dicts and
            # threads them back through ``history`` on a compressed round.
            # ``_normalize_local_history_message`` accepts both shapes and
            # preserves any OpenAI-shaped tool-call linkage (see its docstring).
            messages.append(self._normalize_local_history_message(msg))

        # Append the current turn's user prompt.
        prompt_text = ""
        if hasattr(request.prompt, "text") and request.prompt.text:
            prompt_text = request.prompt.text
        messages.append({"role": "user", "content": prompt_text})

        return self._finalize_payload(messages, request, extra)

    @staticmethod
    def _normalize_wire_message(m: dict[str, Any]) -> dict[str, Any]:
        """Copy a wire message dict, preserving tool_calls / tool_call_id.

        The follow-up loop's ``assistant`` messages carry ``tool_calls`` and
        the ``role:tool`` replies carry ``tool_call_id`` — GenieAPIService /
        OpenAI-compatible runtimes need BOTH to correlate a call with its
        result. The old per-field rebuild dropped them; we keep the whole
        OpenAI message shape (role + content + any tool_calls / tool_call_id /
        name) intact.

        ``content`` is passed through for BOTH the plain-string shape AND the
        OpenAI multimodal list shape (``[{type:text..},{type:image_url..}]``).
        The prior code coerced any non-``str`` content to ``""`` — which
        silently dropped a multimodal user turn (e.g. the vision blocks the
        agentic loop injects for a ``question``-answer image) on the way to the
        local daemon (AGENTS 🟡🟡 "发现缺陷必须修"). Whether the on-device model
        actually supports vision is the model's concern; the wire layer must
        not swallow the blocks. ``None`` still normalises to ``""`` (a
        contentless turn), and any other unexpected type is also coerced to
        ``""`` (defensive, unchanged).
        """
        content = m.get("content")
        if isinstance(content, (str, list)):
            wire_content: Any = content
        else:
            wire_content = ""
        out: dict[str, Any] = {
            "role": m.get("role") if isinstance(m.get("role"), str) else "user",
            "content": wire_content,
        }
        if isinstance(m.get("tool_calls"), list):
            out["tool_calls"] = m["tool_calls"]
        if isinstance(m.get("tool_call_id"), str):
            out["tool_call_id"] = m["tool_call_id"]
        if isinstance(m.get("name"), str):
            out["name"] = m["name"]
        return out

    @staticmethod
    def _normalize_local_history_message(msg: Any) -> dict[str, Any]:
        """Coerce one ``request.history`` element into an OpenAI wire dict.

        Accepts BOTH shapes threaded through ``LLMStreamRequest.history``:

        * compressed dicts (``streaming.py:_compress_history``) — passed
          through, defaulting ``role`` to ``user``, and preserving any
          ``tool_calls`` / ``tool_call_id`` / ``name`` linkage they carry;
        * domain :class:`Message` objects — ``role`` / ``content`` plus any
          OpenAI-shaped ``tool_calls`` (entries with ``id`` + ``function``)
          and, for a ``role:tool`` turn, the ``tool_call_id`` lifted from its
          first ``tool_results`` entry that records one.

        Mirrors the cloud adapter's ``llm_stream._normalize_history_message``
        fix: forwarding the linkage ONLY when already OpenAI-shaped (so a
        malformed block is never fabricated) keeps the assistant→tool pairing
        intact instead of degrading to bare role/content. The normal
        sub-agent / follow-up path uses ``extra["messages"]`` (Path 1) and is
        unaffected; this hardens the ``request.history`` fallback path.
        """
        if isinstance(msg, dict):
            role_d = msg.get("role")
            content_d = msg.get("content")
            wire: dict[str, Any] = {
                "role": role_d if isinstance(role_d, str) and role_d else "user",
                "content": content_d if isinstance(content_d, str) else "",
            }
            for k in ("tool_calls", "tool_call_id", "name"):
                if k in msg:
                    wire[k] = msg[k]
            return wire
        role_obj = getattr(msg, "role", None)
        role = getattr(role_obj, "value", None) or "user"
        content_obj = getattr(msg, "content", None)
        content = content_obj.text if getattr(content_obj, "text", None) else ""
        wire = {"role": role, "content": content}
        msg_tool_calls = getattr(msg, "tool_calls", None)
        if isinstance(msg_tool_calls, (list, tuple)) and msg_tool_calls:
            wire_calls = [
                dict(tc)
                for tc in msg_tool_calls
                if isinstance(tc, dict) and tc.get("id") and tc.get("function")
            ]
            if wire_calls:
                wire["tool_calls"] = wire_calls
        if role == "tool":
            msg_tool_results = getattr(msg, "tool_results", None)
            if isinstance(msg_tool_results, (list, tuple)):
                for tr in msg_tool_results:
                    if isinstance(tr, dict) and isinstance(
                        tr.get("tool_call_id"), str
                    ):
                        wire["tool_call_id"] = tr["tool_call_id"]
                        _nm = tr.get("tool_name")
                        if isinstance(_nm, str) and _nm:
                            wire["name"] = _nm
                        break
        return wire

    def _finalize_payload(
        self,
        messages: list[dict[str, Any]],
        request: LLMStreamRequest,
        extra: dict[str, Any],
    ) -> dict[str, Any]:
        """Assemble the OpenAI-compatible body shared by both history paths."""
        # V1 parity (chat_handler.py:1861-1866): the daemon expects the BARE
        # model name. Strip any residual ``local::`` prefix (defensive final
        # guard — the resolver normally strips it, but some routing paths fall
        # back to the raw ``model_hint``). A bare ``local::`` (auto-select with
        # no default configured) collapses to an empty string so the daemon
        # uses its built-in default model rather than trying to load a model
        # literally named ``local::``.
        _model = request.model_hint or self._model_name
        if isinstance(_model, str) and _model.startswith("local::"):
            _model = _model[len("local::") :]
        messages = _insert_context_message(messages, extra.get("_skill_instructions"))
        payload: dict[str, Any] = {
            "model": _model,
            "messages": messages,
            "stream": True,
        }
        # V1 parity (chat_handler.py:1872): forward the conversation id as
        # ``session_id`` so GenieAPIService can key its per-session
        # PromptOptimizer state / cache to this chat. V1 always sent it;
        # dropping it made the daemon treat every turn as a brand-new
        # session. ``conversation_id`` is the V2 name for the same value; it
        # may be a value-object (``.value`` holds the string) or a raw str.
        _conv_id = getattr(request, "conversation_id", None)
        _session_id = getattr(_conv_id, "value", _conv_id)
        if _session_id is not None and str(_session_id):
            payload["session_id"] = str(_session_id)
        # V1 parity (local_prompt_builder.py:3,109 + chat_handler.py:1854-1873):
        # the local path ADVERTISES the canonical tool schemas on the payload
        # so GenieAPIService's PromptOptimizer.OptimizeToolsPrompt() can compress
        # them into the on-device-model-friendly format. V2 previously dropped
        # this entirely (neither payload.tools nor a <tools> XML block), so an
        # on-device model only saw the natural-language tools_intro and could
        # not reliably emit tool calls. The schemas ride in on
        # ``extra["tools_schemas"]`` (same list the cloud adapter advertises);
        # forward them verbatim. A local runtime that does not understand the
        # ``tools`` field simply ignores it, so this is safe even pre-SDK.
        tools_schemas = extra.get("tools_schemas")
        if isinstance(tools_schemas, (list, tuple)) and tools_schemas:
            advertised = [t for t in tools_schemas if isinstance(t, dict)]
            if advertised:
                payload["tools"] = advertised
        return payload

    @staticmethod
    def _inject_local_protocol(
        system_prompt: str, extra: dict[str, Any]
    ) -> str:
        """P1-3: ensure the local-model system prompt carries ``agent=main``.

        V1 ``local_prompt_builder.py:10-14`` prepends ``agent=main`` so the
        GenieAPIService PromptOptimizer takes the MAIN_AGENT path, and
        ``local_prompt_builder.py:93`` appends the ``<available_skills>``
        XML so PromptOptimizer parses the skill catalog.

        As of the local simplified-prompt path
        (``streaming.StreamChatUseCase._build_local_system_prompt``), the
        use case now builds the COMPLETE minimal prompt — base system (if
        any) + ``agent=main`` + ``<available_skills>`` metadata XML — and
        stores it on ``extra["system_prompt"]`` so the wire payload AND the
        debug snapshot share one source of truth.  This method is therefore
        IDEMPOTENT: when the prompt already starts with the ``agent=main``
        marker it is returned verbatim (no duplicate marker, no second
        ``<available_skills>`` block, no cloud catalog leakage).

        The legacy prepend remains as a defensive fallback for any caller
        that hands us a prompt WITHOUT the marker (e.g. a minimal test
        harness that sets ``extra["system_prompt"]`` directly).
        """
        # Already built by the use case (the normal path) — leave verbatim.
        if system_prompt.lstrip().startswith(_LOCAL_AGENT_MAIN_MARKER):
            return system_prompt

        # Defensive fallback: a caller supplied a raw system prompt without
        # the marker.  Prepend ``agent=main`` only (do NOT re-derive a
        # ``<available_skills>`` block here — the use case owns skill
        # discovery; the old ``extra["skill_catalog"]`` path was dead code
        # that emitted a wrong ``<skill path=.. use_for=../>`` shape).
        return f"{_LOCAL_AGENT_MAIN_MARKER}\n\n{system_prompt}"

    def _next_frame_id(self, prefix: str) -> str:
        return f"local-{prefix}-{self._ids.new_id()}"

    async def _daemon_model_loading(self) -> bool:
        """True iff the daemon answers ``GET /status`` with ``loading == "true"``.

        The daemon's HTTP server listens before its model finishes loading and a
        chat request that arrives meanwhile triggers a second model load; hold the
        request back instead. Any failure (old daemon, not listening) is "not
        loading" so the normal connect-retry path stays in charge.
        """
        root = self._base_url
        if root.endswith("/v1"):
            root = root[: -len("/v1")]
        try:
            async with self._make_client() as client:
                resp = await client.get(
                    f"{root}/status", timeout=_STATUS_PROBE_TIMEOUT_SECONDS
                )
            if resp.status_code != 200:
                return False
            return str(resp.json().get("loading", "")).lower() == "true"
        except Exception:  # noqa: BLE001 — probe is best-effort
            return False

    def _make_client(self) -> httpx.AsyncClient:
        """Build the HTTP client (test seam via ``client_factory``).

        ``client_factory`` mirrors the cloud
        :class:`HttpOpenAICompatibleLLMStream` convention
        (``(*, timeout) -> httpx.AsyncClient``) so tests can inject an
        :class:`httpx.MockTransport` without hitting the network.
        """
        if self._client_factory is not None:
            return self._client_factory(timeout=self._timeout_seconds)
        # V1 parity (chat_handler.py:1895-1900): split connect / read so the
        # SSE read can run long (default 1800s — covers long-text summarisation
        # / Phase -1 inference, which keep the connection alive with periodic
        # ``summarizing`` keep-alive frames) while connect fails fast at 30s.
        return httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=self._timeout_seconds)
        )
