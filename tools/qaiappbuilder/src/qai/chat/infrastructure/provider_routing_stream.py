# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Provider-aware :class:`LLMStreamPort` wrapper (block-2 routing fix).

The single-endpoint :class:`HttpOpenAICompatibleLLMStream` is constructed
once at DI time with a fixed ``base_url`` / ``api_key`` / ``model`` pulled
from the chat settings.  That means every chat turn — regardless of which
model the user picked in the dropdown — was sent to that single endpoint.
Cloud models (``cloud_llm`` / ``provider_b`` / ...) could be listed and
selected but the actual chat request never reached the model's real
provider.

:class:`ProviderRoutingLLMStream` closes that gap.  It implements
:class:`~qai.chat.application.ports.LLMStreamPort` and sits in front of the
HTTP transport:

1. On each :meth:`stream` call it reads the request's ``model_hint`` and
   asks the injected
   :class:`~qai.chat.application.ports.ModelResolverPort` to resolve it to
   a concrete :class:`~qai.chat.application.ports.ResolvedModel`
   (``base_url`` + ``api_key`` + ``model_id`` + ``is_local``).  The
   resolver is provider-aware (see
   :class:`qai.chat.adapters.model_resolver.ProviderAwareModelResolver`):
   a selected cloud model resolves to *its* provider's endpoint + key
   (the key sourced from the OS-keyring ``SecretStore`` via the apps
   bridge), while local models keep the local service endpoint.

2. It then delegates to the right transport for the resolved endpoint,
   forwarding the request **with the resolved ``model_id`` as the
   ``model_hint``** so the on-wire ``model`` field is the concrete id the
   provider expects:

   * **Cloud models** (``resolved.is_local == False``) go to a
     :class:`HttpOpenAICompatibleLLMStream` configured for the provider
     endpoint (function-calling-style ``tool_calls`` / ``finish_reason``
     handling).
   * **Local on-device models** (``resolved.is_local == True``,
     ``local::`` prefix) go to a per-endpoint
     :class:`~qai.chat.adapters.local_model_stream.LocalModelStreamAdapter`
     built by the injected ``local_stream_factory``.  The local adapter
     mirrors V1 ``backend/chat_handler.py:_stream_local`` — it ends the
     stream only on ``[DONE]`` (not on GenieAPIService's per-frame
     ``finish_reason: ""``, which the cloud adapter mis-reads as a normal
     end and truncates the reply at the first content token), parses inline
     XML ``<tool_call>`` blocks, and filters GenieAPIService status lines
     (``Processing long text...`` / ``Preparing inference...`` /
     ``Inferencing...``) out of the assistant body.  The factory is wired
     at the ``apps/api`` composition root because the concrete
     ``LocalModelStreamAdapter`` lives in the ``qai.chat.adapters`` layer
     (above ``qai.chat.infrastructure`` in the Clean-Architecture layering
     contract), so this module only ever sees the abstract
     :class:`LLMStreamPort` it returns.

Cross-context discipline
------------------------
This module depends only on the abstract ``ModelResolverPort`` /
``ResolvedModel`` (both defined in ``qai.chat.application.ports``) and on
the chat-local HTTP transport.  It imports **nothing** from
``qai.model_catalog`` / ``qai.platform``; the concrete provider-config +
``SecretStore`` reads live entirely behind the apps-layer bridge that the
resolver was wired with (see :mod:`apps.api._model_resolver_bridge`), so
the ``context-isolation`` import-linter contract is preserved.

Backward compatibility
-----------------------
* When no resolver is wired (``model_resolver=None``) the wrapper behaves
  exactly like the default single-endpoint stream — DI / tests that do not
  configure a resolver keep their prior behaviour byte-for-byte.
* When the resolver returns an empty ``base_url`` (offline / unconfigured)
  the wrapper delegates to the default stream, which already degrades to
  the deterministic ``"[no LLM endpoint configured]"`` offline notice.
* Resolver exceptions never crash a turn: the wrapper falls back to the
  default stream and logs a warning.

Per-endpoint transports are memoised by ``(base_url, api_key, model_id)``
so repeated turns against the same provider reuse one adapter instance
(the underlying ``httpx.AsyncClient`` is still minted per stream call by
the adapter's ``client_factory``, so there is no shared connection-state
hazard).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from qai.chat.application.ports import (
    LLMStreamPort,
    LLMStreamRequest,
    ModelResolverPort,
    ResolvedModel,
    RuntimeLimitStorePort,
)
from qai.platform.qgenie_user_agent import (
    DEFAULT_TRAFFIC_CLASS,
    TRAFFIC_CLASS_VALUES,
    configured_traffic_class as _configured_traffic_class,
    is_qgenie_host,
)
from qai.chat.domain.model_profiles import get_model_profile
from qai.chat.domain.stream_frame import StreamFrame, StreamFrameType
from qai.chat.infrastructure.llm_stream import HttpOpenAICompatibleLLMStream
from qai.platform.ids import IdGenerator
from qai.platform.logging import get_logger

__all__ = ["ProviderRoutingLLMStream"]

_log = get_logger(__name__)

# Reserved model-hint scheme prefix for query services (internal-only). A hint
# like ``query::cebot`` routes the turn to the injected query-service transport
# instead of a model-catalog provider — mirroring the ``local::`` prefix
# convention for on-device models, without polluting the provider registry with
# a non-model entry. See ``qai.chat.infrastructure.query_service``.
_QUERY_SERVICE_PREFIX = "query::"


# ---------------------------------------------------------------------------
# Vertex AI / Google Gemini "thinking" family detection (SIG-FLATTEN-GATE-1).
# ---------------------------------------------------------------------------
# Vertex AI / Google Gemini thinking models stream a ``thought_signature`` on
# each tool_call that the NEXT turn MUST echo back verbatim, or the API returns
# 400 ("content block is missing a thought_signature"). The flatten guard
# (``__flatten_no_signature__`` → ``flatten_tool_calls_without_signature``)
# degrades a signature-less historical tool round to plain text instead of
# 400ing. Historically that guard was PURELY opt-in (user had to declare
# ``params.thought_signature.required`` in ``cloud_models.json``), so a user who
# hand-added a Vertex Gemini model but forgot that field would get a hard 400
# instead of graceful degradation. We close that "config blind spot" by ALSO
# auto-inferring the requirement from the model id's family — WITHOUT touching
# the explicit-config path (an explicit declaration, including an explicit
# ``required: false``, always wins; see ``_thought_signature_required``).
#
# Conservative matcher (avoid误伤 non-Gemini models, whose tool rounds carry no
# signature and must NOT be folded to text): require BOTH a Vertex/Google
# provider marker AND a ``gemini`` model token. The model id may be the
# catalog ``provider::model`` form (e.g. a Vertex AI Gemini model id) or a
# bare wire id (``gemini-2.5-pro``); we scan both ``model_id`` and the optional
# ``api_model_id`` wire override.
_VERTEX_PROVIDER_RE = re.compile(r"(?:^|[:/\s])(?:vertex(?:ai)?|google)\b", re.I)
_GEMINI_MODEL_RE = re.compile(r"\bgemini\b", re.I)


def _is_vertex_gemini_family(*model_ids: str | None) -> bool:
    """True if any given id looks like a Vertex AI / Google Gemini model.

    Used ONLY to auto-enable the missing-signature flatten guard for the
    signature-requiring Gemini family. Deliberately narrow (provider marker +
    ``gemini`` token) so an ordinary non-Gemini cloud model is never matched
    (which would wrongly fold its signatureless tool rounds to text).
    """
    for mid in model_ids:
        if not mid:
            continue
        # A ``vertexai::``/``google::`` provider prefix alone is a strong signal;
        # otherwise require the ``gemini`` token to be present (a bare
        # ``gemini-2.5-pro`` wire id behind a generic OpenAI-compat proxy).
        if _VERTEX_PROVIDER_RE.search(mid) and _GEMINI_MODEL_RE.search(mid):
            return True
        if _VERTEX_PROVIDER_RE.search(mid) and "::" in mid:
            # ``vertexai::<anything>`` — the Vertex endpoint serves Gemini; the
            # provider prefix is authoritative even if the bare model token was
            # renamed (the user-warned "renamed id no longer matches" case).
            return True
    return False


def _thought_signature_required(
    model_params: dict[str, Any] | None,
    *model_ids: str | None,
) -> bool:
    """Decide whether to enable the missing-signature flatten guard.

    Precedence (SIG-FLATTEN-GATE-1):
    1. **Explicit config wins** — if ``params.thought_signature.required`` is
       declared (truthy OR explicit ``false``), honour it verbatim. This keeps
       the user's opt-in / opt-out authoritative and lets a user force-disable
       the guard on a Gemini model if they ever need to.
    2. **Family auto-inference** — otherwise, enable it when the model id looks
       like a Vertex/Google Gemini thinking model (closes the "forgot to
       declare it" blind spot).
    3. Else off (ordinary non-Gemini models — unchanged behaviour).
    """
    if isinstance(model_params, dict):
        ts = model_params.get("thought_signature")
        if isinstance(ts, dict) and "required" in ts:
            return bool(ts.get("required"))
    return _is_vertex_gemini_family(*model_ids)


#: Qwen models whose thinking can be switched off per request (Qwen3 hybrid thinking). The thinking-only
#: variants (QwQ / QVQ / "...-thinking") always reason and are excluded - same split as the
#: ``qwen_reasoner`` / ``qwen`` families in ``qai.chat.domain.model_profiles``.
_QWEN_RE = re.compile(r"qwen", re.I)
_QWEN_THINKING_ONLY_RE = re.compile(r"qwq|qvq|qwen.*think", re.I)


def is_qwen_thinking_switchable(*model_ids: str | None) -> bool:
    """True when any id names a Qwen model whose thinking can be turned off."""
    ids = [m for m in model_ids if m]
    return any(_QWEN_RE.search(m) for m in ids) and not any(
        _QWEN_THINKING_ONLY_RE.search(m) for m in ids
    )


def _qwen_thinking_disabled(
    model_params: dict[str, Any] | None,
    *model_ids: str | None,
) -> bool:
    """True when this request must switch Qwen thinking OFF.

    Only an explicit ``params.thinking.enabled: false`` (the cloud-model panel's toggle) does it; absent,
    thinking stays on (the model's own default). Ignored for non-Qwen / thinking-only models.
    """
    if not is_qwen_thinking_switchable(*model_ids):
        return False
    if isinstance(model_params, dict):
        th = model_params.get("thinking")
        if isinstance(th, dict) and th.get("enabled") is False:
            return True
    return False


# QGenie's dual-bucket metering lives in the platform shared kernel
# (``qai.platform.qgenie_user_agent``): the host gate, the stored-preference
# read and the outbound UA are needed by callers in two bounded contexts
# (``qai.chat`` here, ``qai.security`` for smart approval), and the
# import-linter contract only permits ``qai.** -> qai.platform.**``. Keeping ONE
# definition matters because the ``claude-cli`` marker is externally imposed and
# load-bearing: two copies would drift, and the failure is silent (usage keeps
# landing in one bucket while the UI claims the other).


def _qgenie_traffic_class(
    base_url: str | None, requested: Any
) -> str | None:
    """Resolve the traffic class for a QGenie endpoint, else ``None``.

    ``None`` means "not a QGenie endpoint" and leaves outbound headers exactly
    as they were for every other provider — this feature must not perturb
    qai-service or a user's own gateway.
    """
    if not base_url or not is_qgenie_host(base_url):
        return None
    return (
        requested
        if requested in TRAFFIC_CLASS_VALUES
        else DEFAULT_TRAFFIC_CLASS
    )


def _inject_family_sampling_defaults(
    extra: dict[str, Any],
    *,
    model_id: str,
    is_local: bool,
    explicit_params: dict[str, Any] | None = None,
    family_overrides: dict[str, Any] | None = None,
) -> None:
    """Backfill the family **lock / default** sampling params in place.

    SINGLE收口点 for "what sampling params does a turn get when the caller did
    NOT spell them out?".  Previously the main agent did this in
    ``StreamChatUseCase._apply_sampling_params`` (application layer) while the
    autonomous sub-agent re-did a partial copy in
    ``agent_tool._open_round_stream`` (adapter layer) and the discussion
    speaker / social / validator paths did NOT do it at all — so a cloud
    sub-agent / discussion speaker could silently drop ``max_tokens`` (gateway
    truncates at 4096) and a family-locked model (GPT-5 / o-series /
    DeepSeek-R1 force ``temperature``) could 400 from a sub-agent / discussion
    turn that never injected the lock.

    Routing every ``LLMStreamRequest`` through ``_select_target`` makes this
    the natural choke point: backfill here and all callers (main agent, sub
    agent, discussion speaker/social/validator) get the identical family policy
    with ZERO per-call duplication.

    Semantics — byte-for-byte parity with the legacy
    ``_apply_sampling_params`` (streaming.py) precedence:

    * **temperature**: ``resolve_temperature(user_value=extra.get("temperature"))``
      — family **lock** (``temperature_fixed``) overrides whatever the caller
      put in ``extra`` (the API enforces it); else the caller's value is
      respected; else the classic ``0.7`` default.  Always non-None for cloud,
      so it is always written.
    * **top_p**: ``resolve_top_p(user_value=extra.get("top_p"))`` — family lock
      wins; else caller value; else omit (None → leave unset).
    * **max_tokens**: ``resolve_max_tokens(user_value=extra.get("max_tokens"))``
      — caller value > family default; ``None`` / ``<=0`` (unknown / ``query::``
      route) leaves it unset (no regression).

    Because each ``resolve_*`` is fed the caller's existing ``extra`` value as
    its ``user_value``, an intentional caller override (compression
    ``max_tokens=3000`` / ``temperature=0.3``) is **preserved** — only a family
    **lock** ever overrides it (which is an API correctness requirement), and a
    family **default** only fills a key the caller left absent.  This also makes
    the helper **idempotent**: if the main agent already populated these top
    level keys, re-resolving with the same values is a no-op.

    ``explicit_params`` / ``family_overrides`` (2026-11, external-skill
    max_tokens bug, Q2): both are forwarded verbatim to
    :func:`get_model_profile` as the per-model / per-family override layers
    documented there. ``explicit_params`` is the resolved model's own catalog
    ``params`` dict (the same one the caller already threads onto
    ``extra["__model_params__"]`` for ``_build_payload``); ``family_overrides``
    is the process-wide table loaded once from
    ``config/model_family_overrides.json``. Neither does any I/O here — this
    function stays a plain dict-in, dict-mutate-out helper.

    Local-model gate (parity with the prior sub-agent ``_is_local_model_hint``
    skip): local on-device models self-manage their generation window, so a
    cloud family ``max_tokens`` default (e.g. 4096) would mis-limit them — skip
    ``max_tokens`` entirely for local.  temperature / top_p were likewise never
    injected for the local path historically (the local adapter does not route
    through ``_apply_sampling_params``), so they stay un-injected here too — no
    behaviour change for local turns.
    """
    if is_local:
        return

    try:
        profile = get_model_profile(
            model_id or "",
            explicit_params=explicit_params,
            family_overrides=family_overrides,
        )
    except Exception as exc:  # noqa: BLE001 — a profile lookup never breaks a turn
        _log.warning("chat.sampling_profile_failed", error=str(exc))
        return

    def _as_float(value: Any) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _as_int(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    resolved_temp = profile.resolve_temperature(
        user_value=_as_float(extra.get("temperature")),
    )
    if resolved_temp is not None:
        extra["temperature"] = resolved_temp

    resolved_top_p = profile.resolve_top_p(
        user_value=_as_float(extra.get("top_p")),
    )
    if resolved_top_p is not None:
        extra["top_p"] = resolved_top_p

    resolved_max_tokens = profile.resolve_max_tokens(
        user_value=_as_int(extra.get("max_tokens")),
    )
    if resolved_max_tokens is not None and resolved_max_tokens > 0:
        extra["max_tokens"] = resolved_max_tokens
        # 2026-11: tell the transport how high a one-shot retry may raise
        # ``max_tokens`` when a tool call is cut off by ``finish_reason=length``
        # (see ``HttpOpenAICompatibleLLMStream._iter_with_tool_truncation_retry``).
        # Adapter-internal ``__`` key (never sent on the wire). Absent when no
        # ceiling is known -> the transport simply does not retry.
        ceilings: list[int] = []
        if profile.max_tokens_max is not None and profile.max_tokens_max > 0:
            ceilings.append(int(profile.max_tokens_max))
        explicit_max = _as_int(profile.explicit_overrides.get("max"))
        if explicit_max is not None and explicit_max > 0:
            ceilings.append(explicit_max)
        if ceilings:
            extra["__max_tokens_ceiling__"] = min(ceilings)


class ProviderRoutingLLMStream:
    """Route each chat turn to its model's provider endpoint.

    Construction parameters:

    * ``default_stream`` — the fallback :class:`HttpOpenAICompatibleLLMStream`
      built from the chat settings.  Used when no resolver is wired, when
      resolution misses / fails, or when the resolved ``base_url`` is empty
      (offline mode).
    * ``model_resolver`` — abstract :class:`ModelResolverPort`; when
      provider-aware (the production wiring) it routes cloud model ids to
      their provider's ``base_url`` + ``api_key``.  ``None`` disables
      routing entirely (delegates to ``default_stream``).
    * ``ids`` — id generator forwarded to per-endpoint transports.
    * ``client_factory`` / ``timeout_seconds`` — forwarded to per-endpoint
      transports so tests can inject a mock transport that observes the
      ``base_url`` / ``Authorization`` actually used.
    * ``runtime_limit_store`` — the D2 :class:`RuntimeLimitStorePort`
      process singleton holding runtime-learned ``max_tokens`` ceilings.
      Forwarded to every per-endpoint transport so the learned limits are
      shared process-wide across providers (matching V1's process-global
      ``_runtime_limits`` dict).  ``None`` lets each transport fall back to
      its own per-instance store.
    * ``local_stream_factory`` — ``Callable[[ResolvedModel], LLMStreamPort]``
      producing the on-device streaming adapter for a resolved local model
      (``resolved.is_local == True``).  Wired at the ``apps/api`` composition
      root with :class:`~qai.chat.adapters.local_model_stream.LocalModelStreamAdapter`
      (the concrete adapter lives in the ``adapters`` layer above this
      ``infrastructure`` module, so it is injected rather than imported).
      ``None`` keeps the legacy behaviour where local models also go through
      the cloud HTTP transport (used by tests that don't wire local routing).
    * ``family_max_tokens_overrides`` — optional per-family ``max_tokens``
      override table (keyed by family name from
      ``qai.chat.domain.model_profiles``), loaded once at startup from
      ``config/model_family_overrides.json`` by the DI composition root.
      Forwarded to :func:`get_model_profile` on every routed request so an
      operator can retune (or, via an explicit ``null`` default, disable)
      a family's ``max_tokens`` default/ceiling without a code change
      (2026-11, external-skill max_tokens bug).

    Satisfies :class:`LLMStreamPort`.
    """

    __slots__ = (
        "_default",
        "_resolver",
        "_ids",
        "_client_factory",
        "_timeout",
        "_ssl_verify",
        "_ssl_verify_provider",
        "_cache",
        "_runtime_limit_store",
        "_local_stream_factory",
        "_local_cache",
        "_query_stream_factory",
        "_family_max_tokens_overrides",
        "_persist_model_param",
    )

    def __init__(
        self,
        *,
        default_stream: HttpOpenAICompatibleLLMStream,
        model_resolver: ModelResolverPort | None,
        ids: IdGenerator,
        client_factory: Any | None = None,
        timeout_seconds: float | None = None,
        ssl_verify: bool = True,
        ssl_verify_provider: Callable[[], bool] | None = None,
        runtime_limit_store: RuntimeLimitStorePort | None = None,
        local_stream_factory: Callable[[ResolvedModel], LLMStreamPort]
        | None = None,
        query_stream_factory: Callable[[str], LLMStreamPort | None]
        | None = None,
        family_max_tokens_overrides: dict[str, Any] | None = None,
        persist_model_param: Callable[[str, str, Any], Awaitable[None]] | None = None,
    ) -> None:
        # ``(display_model_id, param_name, value)`` -> write ``params[param_name]`` onto
        # that model's saved config. Wired at the composition root so this layer
        # never imports model_catalog; ``None`` keeps learning in-memory only.
        self._persist_model_param = persist_model_param
        self._default = default_stream
        self._resolver = model_resolver
        self._ids = ids
        self._client_factory = client_factory
        self._timeout = timeout_seconds
        # Unified SSL switch (Settings.ssl_verify): forwarded to every
        # per-provider transport built by ``_transport_for`` so cloud turns
        # routed to a selected provider honour the SAME verify setting as the
        # default single-endpoint stream.  Without this the per-provider
        # transports silently reverted to ``HttpOpenAICompatibleLLMStream``'s
        # ``ssl_verify=True`` default and failed SSL verification against
        # internal https gateways (cloud LLM service / internal LLM endpoint) on the internal
        # edition (where ``ssl_verify`` defaults to False) — surfacing as an
        # endless ``category=network`` connect-error retry loop.
        self._ssl_verify = ssl_verify
        # Live Settings.ssl_verify provider forwarded (not the frozen bool) into
        # every minted per-provider transport. Because the transports are CACHED
        # (``_cache``) but each reads the provider at request time (when it builds
        # its httpx client), a runtime SSL toggle hot-applies to all cached
        # transports automatically — NO cache invalidation is needed. The bool
        # above stays the back-compat fallback when no provider is injected.
        self._ssl_verify_provider = ssl_verify_provider
        self._runtime_limit_store = runtime_limit_store
        self._local_stream_factory = local_stream_factory
        self._query_stream_factory = query_stream_factory
        # 2026-11 (external-skill max_tokens bug, Q2): process-wide,
        # read-once-at-startup family-name → {"max_tokens_default"/"max_tokens_max"}
        # override table, loaded from config/model_family_overrides.json by
        # the DI composition root (_chat_di.py). Plain dict — unlike
        # ``runtime_limit_store`` this never mutates at runtime, so no
        # Port/lock abstraction is needed.
        self._family_max_tokens_overrides = family_max_tokens_overrides or {}
        # ``(base_url, api_key, model_id) -> HttpOpenAICompatibleLLMStream``.
        self._cache: dict[
            tuple[str, str, str], HttpOpenAICompatibleLLMStream
        ] = {}
        # ``(base_url, api_key, model_id) -> LLMStreamPort`` for local models.
        self._local_cache: dict[tuple[str, str, str], LLMStreamPort] = {}

    def stream(
        self,
        request: LLMStreamRequest,
    ) -> AsyncIterator[StreamFrame]:
        """Resolve the request's model, then stream from its provider."""
        return self._iter(request)

    async def _iter(
        self, request: LLMStreamRequest
    ) -> AsyncIterator[StreamFrame]:
        target, effective_request = await self._select_target(request)
        # Cloud / query-service / default-stream turns: forward frames
        # untouched (unchanged pass-through). Only on-device turns need the
        # terminal-frame ordering below.
        _extra = getattr(effective_request, "extra", None)
        if not (isinstance(_extra, dict) and _extra.get("__is_local_model__") is True):
            async for frame in target.stream(effective_request):
                yield frame
            return
        # Terminal-frame ordering (local-daemon correctness): the END frame is
        # held back and forwarded only AFTER the inner stream has been closed.
        # A local daemon serves ONE request at a time and the caller treats
        # END as permission to start the next round -- letting END out while
        # our HTTP response is still open had the next round open a second
        # connection to a daemon that was not finished with the first.
        terminal_frame: StreamFrame | None = None
        _inner = target.stream(effective_request)
        try:
            async for frame in _inner:
                if frame.frame_type is StreamFrameType.END:
                    terminal_frame = frame
                    break
                yield frame
        finally:
            # ``await`` is legal here even while unwinding a GeneratorExit.
            _aclose = getattr(_inner, "aclose", None)
            if _aclose is not None:
                await _aclose()
        if terminal_frame is not None:
            yield terminal_frame

    async def _select_target(
        self, request: LLMStreamRequest
    ) -> tuple[LLMStreamPort, LLMStreamRequest]:
        """Pick the transport + (possibly re-targeted) request for ``request``.

        Returns ``(transport, request)``.  On any miss / failure the
        default transport is returned with the original request unchanged.
        Local models (``resolved.is_local``) are routed to the on-device
        :class:`LocalModelStreamAdapter` built by ``local_stream_factory``
        (when wired); everything else uses the cloud HTTP transport.
        """
        # Query-service hints (``query::<id>``) bypass the model-catalog
        # resolver entirely — they are not model-catalog providers. Dispatch to
        # the injected query-service transport (internal-only).
        hint = request.model_hint or ""
        if hint.startswith(_QUERY_SERVICE_PREFIX):
            transport = self._query_transport_for(hint)
            if transport is not None:
                return transport, request
            # Miss (factory absent on external edition, or unknown id): fall
            # back to the default stream, but STRIP the ``query::`` hint first.
            # Forwarding the pseudo-hint as a real ``model`` would make the
            # cloud transport send "query::cebot" upstream and surface a
            # confusing "model not found" error; clearing it lets the default
            # stream use its own configured default model (or the offline
            # notice when unconfigured) — a clean graceful degrade.
            _log.warning(
                "chat.provider_routing.query_service_unavailable",
                model_hint=hint,
            )
            fallback_request = LLMStreamRequest(
                conversation_id=request.conversation_id,
                tab_id=request.tab_id,
                prompt=request.prompt,
                history=request.history,
                model_hint=None,
                extra=request.extra,
            )
            return self._default, fallback_request

        if self._resolver is None:
            return self._default, request

        resolved: ResolvedModel | None = None
        try:
            resolved = await self._resolver.resolve(request.model_hint)
        except Exception as exc:  # noqa: BLE001 — never crash a turn
            _log.warning(
                "chat.provider_routing.resolve_failed",
                model_hint=request.model_hint,
                error=str(exc),
            )
            return self._default, request

        if resolved is None or not resolved.base_url:
            # Offline / unconfigured / miss — default stream already
            # handles the empty-base_url offline-notice path.
            return self._default, request

        transport: LLMStreamPort
        if resolved.is_local and self._local_stream_factory is not None:
            # On-device model: route to the LocalModelStreamAdapter (V1
            # ``_stream_local`` parity).  The cloud HTTP transport mis-reads
            # GenieAPIService's per-frame ``finish_reason: ""`` as a normal
            # stream end and truncates the reply at the first content token;
            # the local adapter ends only on ``[DONE]`` and filters the
            # service status lines out of the body.
            transport = self._local_transport_for(resolved)
        else:
            transport = self._transport_for(resolved)
        # Forward the resolved concrete model id as the on-wire model.
        # PR-fix-cloud-tools (2026-06-04): surface the resolved
        # ``is_local`` flag onto ``request.extra["__is_local_model__"]``
        # so the downstream HTTP transport's ``_build_payload`` can decide
        # whether to advertise tools as the OpenAI standard
        # ``payload["tools"]`` (cloud) or rely on the system-prompt
        # ``<tools>`` XML block (local models without function-calling
        # support).  Adapter-internal control key (double-underscore
        # prefix) so it is filtered out before the payload reaches the
        # wire (see ``_build_payload`` reserved-keys loop).
        merged_extra: dict[str, Any] = (
            dict(request.extra) if request.extra else {}
        )
        merged_extra["__is_local_model__"] = bool(resolved.is_local)
        # Thread the per-model sampling-parameter constraints (cloud catalog
        # ``models[].params``) so payload construction can honour the user's
        # explicit declarations (e.g. ``temperature.supported=false``) on top
        # of — and overriding — the hard-coded family-regex defaults.  This is
        # the safety net for the case the user warned about: a model whose id
        # was renamed no longer matches the family regex, so the explicit
        # config is the only thing that prevents an unsupported-param 400.
        model_params = resolved.params if isinstance(resolved.params, dict) else None
        if model_params:
            merged_extra["__model_params__"] = model_params
            # Per-model raw body fields (cloud-model panel "extra request params"),
            # e.g. {"reasoning_effort": "none"}; merged onto the wire body.
            _eb = model_params.get("extra_body")
            if isinstance(_eb, dict) and _eb:
                merged_extra["__extra_body__"] = dict(_eb)
        # Let the transport write a learned per-model fix back to the saved config
        # (fire-and-forget; a failure only means it is re-learned after a restart).
        if (
            self._persist_model_param is not None
            and not resolved.is_local
            and not (model_params or {}).get("tools_reasoning_effort_none")
        ):
            _persist = self._persist_model_param
            _display_id = request.model_hint or resolved.model_id

            def _on_effort_none_learned(
                _p: Any = _persist, _m: str = _display_id
            ) -> None:
                import asyncio as _asyncio

                _asyncio.get_running_loop().create_task(
                    _p(_m, "tools_reasoning_effort_none", True)
                )

            merged_extra["__on_effort_none_learned__"] = _on_effort_none_learned
        # Vertex AI / Google Gemini thinking models need the pre-send history
        # flatten so a turn whose prior tool_calls lack a ``thought_signature``
        # does not 400. Decide via ``_thought_signature_required`` (SIG-FLATTEN-
        # GATE-1): explicit ``params.thought_signature.required`` wins; else
        # auto-infer from the Vertex/Gemini model family. NOTE: this is now
        # OUTSIDE the ``if model_params:`` guard — a user who hand-adds a Vertex
        # Gemini model with NO params at all still gets the guard (the previous
        # blind spot). Non-Gemini models stay unset and skip the flatten.
        if _thought_signature_required(
            model_params, resolved.model_id, resolved.api_model_id
        ):
            merged_extra["__flatten_no_signature__"] = True
        # Qwen3 hybrid thinking switched off for this model (cloud-model panel toggle,
        # ``params.thinking.enabled: false``): the transport sends ``enable_thinking: false``.
        if _qwen_thinking_disabled(
            model_params, resolved.model_id, resolved.api_model_id
        ):
            merged_extra["__thinking_off__"] = True
        # QGenie meters each request into one of two independent quota buckets
        # and picks the bucket from the outbound ``User-Agent`` alone. Thread
        # the user's chosen bucket so the transport can set that header.
        #
        # The preference is read from the resolved model's own catalog entry
        # (``models[].params.traffic_class``), i.e. the SAME channel the
        # sampling constraints above travel on. That keeps it per MODEL — the
        # allowances are per-model, so one model running dry must not move
        # another — and makes it durable across restarts without inventing a
        # second persistence path: the frontend writes it with the provider
        # config it already owns, and the resolver already surfaces it here.
        # A per-request override on ``request.extra`` still wins when present.
        #
        # Gated on the endpoint actually being QGenie: every other provider
        # keeps its previous outbound headers untouched (no ``User-Agent`` set).
        traffic_class = _qgenie_traffic_class(
            resolved.base_url,
            merged_extra.get("__traffic_class__")
            or _configured_traffic_class(model_params),
        )
        if traffic_class is not None:
            merged_extra["__traffic_class__"] = traffic_class
        else:
            # A stale preference must never ride along to a foreign host.
            merged_extra.pop("__traffic_class__", None)
        target_model_hint = (
            resolved.model_id
            if resolved.model_id and resolved.model_id != request.model_hint
            else request.model_hint
        )
        # Unified sampling-parameter收口 (C档 阶段1): backfill the family
        # lock / default temperature / top_p / max_tokens onto EVERY routed
        # request, so the main agent, autonomous sub-agent and discussion
        # speaker / social / validator paths all get the identical family
        # policy with no per-caller duplication. Idempotent + intentional
        # caller overrides preserved (see ``_inject_family_sampling_defaults``).
        # Keyed on the RESOLVED model id (the on-wire model) so it matches what
        # ``_build_payload`` sees. Local models skip max_tokens (window
        # self-managed); query::/unknown routes leave max_tokens unset.
        _inject_family_sampling_defaults(
            merged_extra,
            model_id=target_model_hint or "",
            is_local=bool(resolved.is_local),
            explicit_params=model_params,
            family_overrides=self._family_max_tokens_overrides,
        )
        effective_request = LLMStreamRequest(
            conversation_id=request.conversation_id,
            tab_id=request.tab_id,
            prompt=request.prompt,
            history=request.history,
            model_hint=target_model_hint,
            extra=merged_extra,
        )
        return transport, effective_request

    def _transport_for(
        self, resolved: ResolvedModel
    ) -> HttpOpenAICompatibleLLMStream:
        key = (
            resolved.base_url,
            resolved.api_key or "",
            resolved.model_id or "",
        )
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        kwargs: dict[str, Any] = {
            "base_url": resolved.base_url,
            "api_key": resolved.api_key,
            "model": resolved.model_id or "qai-default",
            "ids": self._ids,
            # A local on-device endpoint is keyless by design; a cloud provider
            # is expected to carry a key. This drives the transport's
            # pre-upstream "missing API key" guard so it fires only for cloud
            # providers the user hasn't set a key for (never for local models).
            "expects_api_key": not bool(resolved.is_local),
            # An SSO provider's bearer is minted from the login, not pasted by
            # the user. Forwarded so the transport's missing-credential guard
            # can say "sign in again" instead of pointing at an API-key dialog
            # the user can never satisfy for this provider.
            "credential_is_sso": bool(resolved.is_sso),
            # Honour the unified SSL switch on every per-provider transport
            # (parity with the default stream at _chat_di.py:1949). When a
            # ``client_factory`` is injected below it owns verify and this is
            # ignored; otherwise the transport's own default client factory
            # binds ``verify=ssl_verify``. We forward the LIVE provider too so
            # the cached transport reads Settings.ssl_verify at request time —
            # this is why the ``_cache`` needs no invalidation on a runtime
            # toggle (the frozen bool is the back-compat fallback).
            "ssl_verify": self._ssl_verify,
            "ssl_verify_provider": self._ssl_verify_provider,
        }
        if self._client_factory is not None:
            kwargs["client_factory"] = self._client_factory
        if self._timeout is not None:
            kwargs["timeout_seconds"] = self._timeout
        if self._runtime_limit_store is not None:
            kwargs["runtime_limit_store"] = self._runtime_limit_store
        transport = HttpOpenAICompatibleLLMStream(**kwargs)
        self._cache[key] = transport
        return transport

    def _local_transport_for(self, resolved: ResolvedModel) -> LLMStreamPort:
        """Build / reuse the on-device stream adapter for ``resolved``.

        Memoised by ``(base_url, api_key, model_id)`` just like the cloud
        transports.  Delegates construction to the injected
        ``local_stream_factory`` so the concrete
        :class:`LocalModelStreamAdapter` (``adapters`` layer) is never
        imported from this ``infrastructure`` module.
        """
        assert self._local_stream_factory is not None  # guarded by caller
        key = (
            resolved.base_url,
            resolved.api_key or "",
            resolved.model_id or "",
        )
        cached = self._local_cache.get(key)
        if cached is not None:
            return cached
        transport = self._local_stream_factory(resolved)
        self._local_cache[key] = transport
        return transport

    def _query_transport_for(self, model_hint: str) -> LLMStreamPort | None:
        """Build the query-service transport for ``model_hint`` (never cached).

        Delegates construction to the injected ``query_stream_factory`` so the
        concrete
        :class:`~qai.chat.infrastructure.query_service.adapter.QueryServiceAdapter`
        (built from edition config + ``SecretStore`` credential at the
        ``apps/api`` composition root) is created fresh on EACH turn. Not
        memoised: the factory re-reads the api_key from the ``SecretStore``
        every call, so a credential the user updated mid-session takes effect
        on the next turn without a restart (AGENTS.md §🔴 State-Truth-First —
        the credential's truth is the SecretStore, not a frozen construction
        snapshot). Adapter construction is cheap (object composition; the
        underlying httpx client is still minted per ``stream()`` call), so
        skipping the cache costs nothing meaningful. Returns ``None`` when no
        factory is wired (external edition) or the factory does not recognise
        the id — the caller then falls back to the default stream.
        """
        if self._query_stream_factory is None:
            return None
        return self._query_stream_factory(model_hint)


# Protocol compliance assertion (caught at import time).
_: type[LLMStreamPort] = ProviderRoutingLLMStream  # type: ignore[assignment]
