# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""LLM-backed title generator adapters (PR-402 / S7.5 lane L4).

Migrates :func:`backend.title_generator.generate_title` (98 LOC) into
the chat bounded context as two :class:`TitleGeneratorPort`
implementations:

* :class:`HttpLLMTitleGenerator` — production adapter; one-shot
  ``POST /chat/completions`` against an OpenAI-compatible endpoint
  (``httpx.AsyncClient``, configurable timeout).  When the upstream is
  unconfigured (no ``base_url``) or the call fails, returns ``None`` so
  the use case falls back to :func:`fallback_title`.
* :class:`OfflineTitleGenerator` — silent adapter that always returns
  ``None``, used by tests and by deployments that never want to call
  the LLM.  Rather than wiring the HTTP adapter with an empty config
  (which produces noisy logs), the offline adapter is the canonical
  "do nothing" choice.

The adapters strictly comply with the port contract: NEVER raise.
Title generation is observability-grade per legacy
``backend/title_generator.py`` module docstring; an exception leaking
into the chat use case would block the actual chat reply.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from qai.chat.application.ports import (
    ModelResolverPort,
    TitleGenerationRequest,
    TitleGeneratorPort,
)
from qai.platform.qgenie_user_agent import apply_qgenie_user_agent
from qai.platform.logging import get_logger
from qai.platform.logging.llm_request_log import log_llm_request as _log_llm_request

_log = get_logger(__name__)


def _is_loopback_endpoint(base_url: str | None) -> bool:
    """True when ``base_url`` points at the local machine (loopback host).

    Used to enforce "title generation never uses a LOCAL model" (user
    2026-06-17): a title request must never be sent to the on-device service,
    even via the statically-configured default endpoint. Mirrors
    ``model_resolver._is_loopback_host`` but kept self-contained here so the
    adapter has no cross-module dependency.
    """
    if not base_url:
        return False
    try:
        host = (urlparse(base_url).hostname or "").strip("[]")
    except (ValueError, AttributeError):
        return False
    if not host:
        return False
    if host.lower() == "local" + "host":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# System instruction pinning the model to the "title generator" role.
#
# Root cause fixed (2026-07-12): the title request used to be a SINGLE
# ``role: user`` message carrying "generate a title ... User message: <text>".
# When the resolved cloud endpoint is an AGENT / tool-calling gateway (not a
# plain completion model), it treated the embedded user message as a TASK to
# execute and replied with an action narration (e.g. "我将安排一个子 Agent ...
# 让我启动它。<tool_calls> ...") or an unrelated chat turn. Truncated to
# ``max_tokens`` that garbage was stored verbatim as the conversation title.
# A dedicated ``system`` role that forbids task execution steers a
# well-behaved model back to emitting only a title; the ``_looks_like_title``
# guard in ``_clean_title`` is the backstop for models that still misbehave.
_TITLE_SYSTEM_PROMPT: str = (
    "You are a title generator. Your ONLY job is to output a short title "
    "(3-7 words) summarising the user's message, in the same language as the "
    "message. Do NOT answer, do NOT execute any task, do NOT call tools, do "
    "NOT explain. Output ONLY the title text: no quotes, no trailing "
    "punctuation, no newlines, no tool calls."
)

# Legacy prompt template — copied verbatim from
# ``backend/title_generator.py:TITLE_PROMPT`` so the LLM produces the
# same output distribution on the same upstream.
_TITLE_PROMPT_TEMPLATE: str = (
    "Based on the following user message, generate a concise title (3-7 words) "
    "in the same language as the message.\n"
    "Return ONLY the title text, no quotes, no punctuation at the end.\n"
    "\n"
    "User message:\n"
    "{user_message}"
)

# Cleaning constants.
_QUOTE_CHARS: tuple[str, ...] = (
    '"', "'", "\u201c", "\u201d", "\u2018", "\u2019",
)
_TITLE_HARD_CHAR_CAP: int = 50  # match legacy line 95
_TITLE_MIN_CHARS: int = 2       # match legacy line 100
# Raised from the legacy 30: a model that still reasons a little would spend
# the whole budget on reasoning and return empty content (finish=length).
_DEFAULT_MAX_TOKENS: int = 100
_DEFAULT_TEMPERATURE: float = 0.3  # match legacy line 61

# --- "does this look like a title, not a chat/agent reply?" guard ---------
#
# Root cause (2026-07-12): a title request routed to an agent/tool-calling
# endpoint comes back as an ACTION narration or a full chat turn instead of a
# title, and the old ``_clean_title`` (quote-strip + 50-char truncate only)
# stored that garbage verbatim (observed DB titles: ``我将安排一个子 Agent 自动
# 完成整个流程。让我启动它。\n\n<tool_`` and an unrelated ``你发现旧形式的文件``).
# These markers reject such replies so the use case falls back to
# ``fallback_title`` (first user message truncated) — a faithful title source.

# Tool-call / markup leakage — a real title never contains these.
_NON_TITLE_MARKERS: tuple[str, ...] = (
    "<tool", "</tool", "[tool_call", "[tool_result",
    "```", "<function", "<|",
)

# Action / conversational openers (case-insensitive, matched at the START of
# the reply after stripping). A title summarises; it does not narrate an
# action or address the user. Kept bilingual (the endpoints seen misbehaving
# replied in zh/en).
_NON_TITLE_PREFIXES: tuple[str, ...] = (
    # Chinese action / reply openers
    "我将", "我会", "我来", "让我", "好的", "好，", "首先", "接下来",
    "当然", "明白", "收到", "这是", "以下是", "根据", "我可以", "我需要",
    "抱歉", "请稍", "正在",
    # English action / reply openers
    "i will", "i'll", "i am going", "i'm going", "let me", "sure,", "sure ",
    "okay", "ok,", "here is", "here's", "here are", "first,", "certainly",
    "i can ", "i need ", "based on", "to ",
)


_QWEN_RE = re.compile(r"qwen", re.I)
_QWEN_THINKING_ONLY_RE = re.compile(r"qwq|qvq|qwen.*think", re.I)
_GLM_RE = re.compile(r"(^|[/:._-])glm", re.I)
_DEEPSEEK_RE = re.compile(r"deepseek", re.I)
_GPT_REASONING_RE = re.compile(r"(^|[/:._-])(gpt-?[5-9]|o[1-9])", re.I)
# qai-service routing aliases (``route-1`` ...) front Qwen3 (response model
# was qwen3.7-max); the name itself never says "qwen".
_QAI_ROUTE_ALIAS_RE = re.compile(r"^route-\d+$", re.I)


def _reasoning_off_candidates(
    model_name: str, base_url: str | None = None
) -> list[dict[str, object]]:
    """Per-family "turn reasoning off" attempts for a title call.

    A title needs no reasoning; leaving it on made qwen take ~6s and gpt/glm
    burn the whole ``max_tokens`` budget on reasoning (empty content).
    Gateways disagree on the field, so it is chosen per model family from what
    was verified (qai-service / QGenie): qwen and deepseek
    ``enable_thinking: false`` (deepseek-v4.1-flash answered 200 with it); glm
    ``reasoning_effort: low`` (it 400s on every other spelling); gpt
    ``reasoning_effort: none``. Any other model gets nothing, so no unsupported
    param is sent.

    The list ends with ``{}``: it is only walked past the first entry when the
    upstream still answers 400, as a safety net for an unexpected gateway.
    """
    on_qai_service = bool(base_url) and "qai-service" in base_url.lower()
    if _QWEN_RE.search(model_name) and not _QWEN_THINKING_ONLY_RE.search(model_name):
        return [{"enable_thinking": False}, {}]
    if on_qai_service and _QAI_ROUTE_ALIAS_RE.match(model_name):
        return [{"enable_thinking": False}, {}]
    if on_qai_service and _DEEPSEEK_RE.search(model_name):
        return [{"enable_thinking": False}, {}]
    if on_qai_service and _GLM_RE.search(model_name):
        return [{"reasoning_effort": "low"}, {}]
    if _GPT_REASONING_RE.search(model_name):
        return [{"reasoning_effort": "none"}, {}]
    return [{}]


def _looks_like_title(title: str) -> bool:
    """Heuristic: is *title* a genuine short title (not a chat/agent reply)?

    Returns ``False`` for replies that leaked tool-call markup, span multiple
    lines, or open with an action/conversational phrase — the shapes an
    agent/tool endpoint produces when it mistakes the title prompt for a task.
    A ``False`` result makes :func:`_clean_title` return ``None`` so the use
    case falls back to :func:`fallback_title`. Conservative by design: only
    clear non-title shapes are rejected, so ordinary short titles pass.
    """
    lowered = title.lower()
    # 1. Tool-call / code / markup leakage — never present in a real title.
    for marker in _NON_TITLE_MARKERS:
        if marker in lowered:
            return False
    # 2. Multi-line output — a title is a single line; a reply/narration wraps.
    if "\n" in title or "\r" in title:
        return False
    # 3. Action / conversational opener — a title summarises, it does not
    #    narrate ("我将...", "Let me ...", "Here is ...").
    for prefix in _NON_TITLE_PREFIXES:
        if lowered.startswith(prefix):
            return False
    return True


@dataclass(slots=True)
class HttpLLMTitleGenerator(TitleGeneratorPort):
    """Production :class:`TitleGeneratorPort` that calls an
    OpenAI-compatible ``/chat/completions`` endpoint.

    All five tunable knobs default to the legacy production values; an
    integration test or a non-OpenAI deployment may override them.

    When ``base_url`` is empty / ``None`` the adapter immediately
    returns ``None`` without attempting any HTTP call — useful for the
    "no chat settings configured" case where production wires the
    adapter but the deployment has no upstream.

    Provider-aware endpoint resolution
    ----------------------------------
    Like :class:`~qai.chat.adapters.prompt_enhancer.HttpPromptEnhancer`,
    the adapter accepts an optional :class:`ModelResolverPort` (the same
    provider-aware resolver the chat hot path uses).  When wired, the
    request is routed to the resolved model's provider ``base_url`` /
    ``api_key`` — so title summarisation works against a configured cloud
    model (e.g. cloud LLM service) even when the static ``llm_base_url`` is
    empty (V1 ``main.py:6830-6849`` resolved the upstream from the cloud
    model registry rather than a single hard-wired endpoint).  The static
    ``base_url`` / ``api_key`` / ``model_name`` remain the fallback default
    (used when no resolver is wired or resolution yields no endpoint).
    """

    base_url: str | None = None
    api_key: str | None = None
    model_name: str = "qai-default"
    max_tokens: int = _DEFAULT_MAX_TOKENS
    temperature: float = _DEFAULT_TEMPERATURE
    model_resolver: ModelResolverPort | None = None
    # Verify TLS certificates for the outbound title-summarisation HTTPS call.
    # Threaded from the unified ``Settings.ssl_verify`` switch (edition-derived
    # default); False relaxes TLS for internal / enterprise MITM gateways.
    ssl_verify: bool = True
    # Live Settings.ssl_verify provider (apps/api._global_proxy
    # .build_ssl_verify_provider). When set it is read at client-build time so a
    # runtime SSL toggle hot-applies to every new title-generation client; the
    # ``ssl_verify`` bool above is the back-compat fallback.
    ssl_verify_provider: Callable[[], bool] | None = None

    async def _resolve_endpoint(
        self,
        request: TitleGenerationRequest,
    ) -> tuple[str | None, str | None, str, dict[str, object] | None]:
        """Pick (base_url, api_key, model, params) for this title request.

        ``params`` is the resolved model's catalog ``params`` dict, carried
        out so the caller can set the QGenie metering ``User-Agent`` — a title
        request must be billed to the same quota bucket as the conversation
        it titles, not silently to the other one.

        Prefers the provider-aware resolver, routing the title request to
        the SAME cloud model the conversation is using (``request.model_id``)
        — V1 parity: title summarisation ran against a cloud model, never the
        local on-device service.  Guards (user 2026-06-17 — "local models
        never use a model to generate the title; never silently use a cloud
        model for a local chat"):

        * **Refuse local** — if the resolved endpoint is ``is_local`` OR the
          finally-chosen ``base_url`` is a loopback host, we return no
          base_url so ``generate`` skips the HTTP call and the use case falls
          back to :func:`fallback_title` (first-message truncation).  A local
          chat is therefore titled by truncation, never by a model — and the
          local NPU is never occupied by a title request.
        * **Real model id** — we only use the resolver's endpoint when it
          carries a concrete ``base_url``; otherwise we fall back to the
          statically-configured default endpoint + the caller's model id (or
          the static default model name).
        """
        if self.model_resolver is not None and request.model_id:
            try:
                resolved = await self.model_resolver.resolve(request.model_id)
                _log.info(
                    "chat.title_generator.resolved",
                    requested_model_id=request.model_id,
                    is_local=resolved.is_local,
                    has_base_url=bool(resolved.base_url),
                    base_url=resolved.base_url,
                    has_api_key=bool(resolved.api_key),
                    api_model_id=resolved.api_model_id or resolved.model_id,
                )
                if resolved.is_local:
                    # Local model — refuse and let the use case fall back to
                    # the heuristic title (user 2026-06-17).
                    _log.info(
                        "chat.title_generator.skip_local",
                        requested_model_id=request.model_id,
                    )
                    return (None, None, request.model_id, None)
                if resolved.base_url:
                    return (
                        resolved.base_url,
                        resolved.api_key,
                        resolved.api_model_id
                        or resolved.model_id
                        or request.model_id,
                        resolved.params
                        if isinstance(resolved.params, dict)
                        else None,
                    )
            except Exception as exc:  # noqa: BLE001 — degrade to default
                _log.warning("chat.title_generator_resolve_failed", error=str(exc))
        # Fallback: static default endpoint + caller-supplied model override.
        # But never send a title request to a LOCAL (loopback) default endpoint
        # — a local deployment titles by truncation, not by the on-device model.
        if _is_loopback_endpoint(self.base_url):
            _log.info(
                "chat.title_generator.skip_loopback_default",
                requested_model_id=request.model_id,
                static_base_url=self.base_url,
            )
            return (None, None, request.model_id or self.model_name, None)
        _log.info(
            "chat.title_generator.use_static_default",
            requested_model_id=request.model_id,
            static_base_url=self.base_url,
            has_resolver=self.model_resolver is not None,
        )
        return (
            self.base_url,
            self.api_key,
            request.model_id or self.model_name,
            None,
        )

    async def generate(
        self,
        request: TitleGenerationRequest,
    ) -> str | None:
        base_url, api_key, model_name, model_params = (
            await self._resolve_endpoint(request)
        )
        if not base_url:
            _log.info(
                "chat.title_generator.no_base_url",
                requested_model_id=request.model_id,
            )
            return None
        url = f"{base_url.rstrip('/')}/chat/completions"
        headers: dict[str, str] = {
            "Content-Type": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        # QGenie bills a request to one of two independent daily allowances
        # based on this header alone. Without it a title request lands in the
        # ``Api`` bucket regardless of which one the user chose, so the gauge
        # would show ``IDE/CLI`` in use while part of the spend accrued to the
        # other side — and the switch decision would rest on incomplete
        # numbers. A no-op for every non-QGenie endpoint.
        apply_qgenie_user_agent(headers, base_url, model_params)
        prompt = _TITLE_PROMPT_TEMPLATE.format(user_message=request.user_message)
        base_payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": _TITLE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "max_tokens": self.max_tokens,
            # temperature is not sent to cloud models (see CLOUD_UNSENT_SAMPLING_KEYS in model_param_resolver);
            # ``self.temperature`` is kept only for configuration compatibility.
        }
        attempts = _reasoning_off_candidates(model_name, base_url)
        _log.info(
            "chat.title_generator.request",
            url=url,
            model=model_name,
            has_api_key=bool(api_key),
            timeout_seconds=request.timeout_seconds,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )

        raw: str | None = None
        for idx, extra in enumerate(attempts):
            payload = {**base_payload, **extra}
            _log_llm_request(
                payload=payload, url=url, requested_model=request.model_id, kind="title"
            )
            _t0 = time.monotonic()
            try:
                raw = await asyncio.wait_for(
                    self._post_once(url=url, headers=headers, payload=payload,
                                    timeout=request.timeout_seconds),
                    timeout=request.timeout_seconds,
                )
                break
            except asyncio.TimeoutError:
                _log.warning(
                    "chat.title_generator_timeout",
                    elapsed_ms=int((time.monotonic() - _t0) * 1000),
                    payload_keys=sorted(payload.keys()),
                    timeout_seconds=request.timeout_seconds,
                    url=url,
                    model=model_name,
                )
                return None
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 400 and idx < len(attempts) - 1:
                    # Upstream rejected this reasoning-off field: try the next.
                    _log.info(
                        "chat.title_generator.reasoning_field_rejected",
                        rejected=extra,
                        next=attempts[idx + 1],
                        model=model_name,
                        body=exc.response.text[:200],
                    )
                    continue
                _log.warning(
                    "chat.title_generator_http_error",
                    status_code=exc.response.status_code,
                    url=url,
                    model=model_name,
                    body=exc.response.text[:500],
                )
                return None
            except Exception as exc:  # noqa: BLE001 — port must never raise
                _log.warning(
                    "chat.title_generator_failed",
                    error=str(exc),
                    error_type=type(exc).__name__,
                    url=url,
                    model=model_name,
                )
                return None

        cleaned = _clean_title(raw) if raw is not None else None
        _log.info(
            "chat.title_generator.response",
            raw_present=raw is not None,
            raw_preview=(raw or "")[:80],
            cleaned_title=cleaned,
        )
        return cleaned

    async def _post_once(
        self,
        *,
        url: str,
        headers: dict[str, str],
        payload: dict[str, object],
        timeout: float,
    ) -> str | None:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            # Live read so a runtime Settings.ssl_verify toggle hot-applies to
            # each new client; falls back to the frozen bool when no provider.
            verify=(
                self.ssl_verify_provider()
                if self.ssl_verify_provider is not None
                else self.ssl_verify
            ),
        ) as client:
            started = time.monotonic()
            resp = await client.post(url, json=payload, headers=headers)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or []
            # Diagnostics: why is the title empty / late? Log the SHAPE of the
            # reply only (never the key, never the user text).
            first = choices[0] if choices and isinstance(choices[0], dict) else {}
            message = first.get("message")
            if not isinstance(message, dict):
                message = {}
            content_val = message.get("content")
            reasoning_val = message.get("reasoning_content") or message.get("reasoning")
            usage = data.get("usage") if isinstance(data, dict) else None
            _log.info(
                "chat.title_generator.reply_shape",
                elapsed_ms=elapsed_ms,
                status_code=resp.status_code,
                n_choices=len(choices),
                finish_reason=first.get("finish_reason"),
                message_keys=sorted(message.keys()),
                content_len=len(content_val) if isinstance(content_val, str) else None,
                reasoning_len=len(reasoning_val) if isinstance(reasoning_val, str) else None,
                has_tool_calls=bool(message.get("tool_calls")),
                usage=usage if isinstance(usage, dict) else None,
                response_model=data.get("model") if isinstance(data, dict) else None,
            )
            if not choices:
                return None
            content = (
                (choices[0].get("message") or {}).get("content") or ""
            )
            if not isinstance(content, str):
                return None
            return content.strip() or None


@dataclass(slots=True)
class OfflineTitleGenerator(TitleGeneratorPort):
    """No-op :class:`TitleGeneratorPort` — always returns ``None``.

    Used by the chat DI when no LLM upstream is configured, so the
    chat use case skips the round-trip and falls straight to the
    fallback heuristic.
    """

    async def generate(
        self,
        request: TitleGenerationRequest,
    ) -> str | None:
        return None


def _clean_title(raw: str) -> str | None:
    """Strip surrounding quotes, reject non-title replies, truncate, min-check.

    Public function (not just a method) so PR-401c-style adapters that
    plug a different transport can re-use the cleaning rules without
    duplicating them.  Returns ``None`` when:

    * the reply does not look like a title (:func:`_looks_like_title` —
      tool-call markup / multi-line / action opener → fall back to
      :func:`fallback_title`), or
    * the cleaned title is shorter than :data:`_TITLE_MIN_CHARS`
      (matching legacy behaviour).

    The non-title guard runs on the de-quoted but PRE-truncation text so a
    50-char cut cannot hide a trailing ``<tool_`` marker or a second line.
    """
    title = raw.strip()
    for q in _QUOTE_CHARS:
        if title.startswith(q):
            title = title[1:]
        if title.endswith(q):
            title = title[:-1]
    title = title.strip()
    # Reject agent/chat replies mis-returned as titles BEFORE truncation, so
    # the use case falls back to the first-user-message heuristic.
    if not _looks_like_title(title):
        return None
    if len(title) > _TITLE_HARD_CHAR_CAP:
        title = title[:_TITLE_HARD_CHAR_CAP]
    if len(title) < _TITLE_MIN_CHARS:
        return None
    return title


__all__ = [
    "HttpLLMTitleGenerator",
    "OfflineTitleGenerator",
]
