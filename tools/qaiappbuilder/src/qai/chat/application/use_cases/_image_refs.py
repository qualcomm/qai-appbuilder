# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Shared image-reference decoding for chat turns (single source of truth).

Both the SSE/WS route layer (a user prompt that embeds uploaded images as
``![name](/api/images/files/xxx)`` markdown) and the agentic follow-up loop
(a ``question`` tool answer that embeds the SAME markdown) need to turn those
``/api/images/files/...`` URLs into OpenAI-Vision content blocks so a
multimodal model can actually *see* the pixels.

Historically only the route layer did this (``interfaces/http/routes/chat/
_sse.py`` ``_extract_image_refs`` + ``_resolve_image_refs_to_vision_blocks``).
That decode logic is lifted here, into the chat **application** layer, so:

* the agentic loop (``streaming.py``) can reuse it WITHOUT importing the
  ``interfaces`` layer (which would break ``interfaces-stays-thin`` /
  layering), and
* the route layer can collapse onto the SAME helper (one decode口径 for both
  the user-prompt path and the question-answer path).

Layering / side-effects: the only side-effect is *reading* image bytes off
disk, which is an infrastructure concern reached through the injected
``ImageUploadStorePort`` (its ``get_path`` reverses URL → on-disk path). The
helper itself imports only ``base64`` / ``re`` and the chat application port,
so it stays free of any cross-context or ``interfaces`` import.
"""

from __future__ import annotations

import base64
import re
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "HISTORY_IMAGE_REPLAY_MAX_IMAGES",
    "HISTORY_IMAGE_REPLAY_PLACEHOLDER",
    "IMAGE_REF_PATTERN",
    "ImagePathResolver",
    "attach_history_image_blocks",
    "collect_replayable_image_refs",
    "extract_image_refs",
    "resolve_image_refs_to_vision_blocks",
    "revert_history_image_blocks",
]

# Markdown image syntax pointing at the chat image static mount. V1 parity
# (useChat.js:2067-2077): the WebUI prepends uploaded images as
# ``![name](/api/images/files/xxx)``. This is the SAME pattern the route
# layer used (``_sse.py:_IMAGE_REF_PATTERN``).
IMAGE_REF_PATTERN = re.compile(r"!\[[^\]]*\]\((/api/images/files/[^)]+)\)")

_URL_PREFIX = "/api/images/files"

_MIME_MAP = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
}

# GenieAPIService's local decode path (stb_image) supports JPEG/PNG/GIF but
# NOT WebP (see resolve_image_refs_to_vision_blocks docstring). This is
# _MIME_MAP minus "webp" — the attachment picker (ChatComposer.vue) already
# restricts local-model uploads to this same set; this is the backend
# fallback for refs that bypass the picker (drag-drop, paste, direct API).
_LOCAL_SUPPORTED_IMAGE_EXTS = {"jpg", "jpeg", "png", "gif"}

# ── Cloud-copy image encoding ─────────────────────────────────────────────────
# The ON-DISK original is ALWAYS kept as-is (full resolution, original format)
# — the user-facing display (WebUI + WeChat/Feishu) shows THAT. Only the copy
# SENT TO THE CLOUD MODEL is recompressed here to (a) stay under the provider's
# hard per-image cap (Anthropic rejects a base64 image > 5 MB) and (b) not blow
# the conversation context.
#
# KEY DESIGN (coordinate accuracy): resolution is NOT downscaled by default.
# The ``computer`` tool's click/drag coordinates are pixels of the screenshot
# the model saw; if we shrank that image the model's coordinates would map to
# the wrong screen pixels. Real 1080p screenshots recompress to a few hundred
# KB as WebP/JPEG (measured), so a format change ALONE clears the 5 MB cap with
# no resize — zero coordinate drift. Downscaling is a LAST-RESORT fallback only
# when even the lowest quality still exceeds the cap (e.g. a 4K multi-monitor
# composite); that case is rare and accepts a small drift over a hard rejection.
_CLOUD_MAX_BYTES = 4_500_000  # base64-expanded stays comfortably under 5 MB
_CLOUD_QUALITY_FLOOR = 30
_CLOUD_MIN_EDGE_PX = 768

#: Default cloud-copy format + quality (user-overridable via forge_config →
#: chat.image_cloud_format / chat.image_cloud_quality, surfaced in the Agent
#: settings panel). WebP q50 balances tiny size + adequate fidelity for the
#: model to read UI text / locate targets.
_DEFAULT_CLOUD_FORMAT = "webp"
_DEFAULT_CLOUD_QUALITY = 50

#: Format name (config value) → (PIL save format, MIME). PNG is lossless
#: (``quality`` ignored) and only useful when the user insists on it.
_CLOUD_FORMATS: dict[str, tuple[str, str]] = {
    "webp": ("WEBP", "image/webp"),
    "jpeg": ("JPEG", "image/jpeg"),
    "jpg": ("JPEG", "image/jpeg"),
    "png": ("PNG", "image/png"),
}


def _encode_for_cloud(
    raw_bytes: bytes,
    mime: str,
    *,
    fmt: str = _DEFAULT_CLOUD_FORMAT,
    quality: int = _DEFAULT_CLOUD_QUALITY,
) -> "tuple[bytes, str]":
    """Return a (bytes, mime) copy of ``raw_bytes`` sized for a cloud request.

    Recompresses to ``fmt`` at ``quality`` WITHOUT resizing (so screenshot
    coordinates stay valid). If still over ``_CLOUD_MAX_BYTES``, steps quality
    down, and only as a LAST resort proportionally downscales. NEVER mutates
    the on-disk file. Any failure (Pillow absent, decode error) returns the
    original bytes/mime unchanged so a turn is never broken.
    """
    save_fmt, out_mime = _CLOUD_FORMATS.get(
        (fmt or "").strip().lower(), _CLOUD_FORMATS[_DEFAULT_CLOUD_FORMAT]
    )
    try:
        q = int(quality)
    except (TypeError, ValueError):
        q = _DEFAULT_CLOUD_QUALITY
    q = max(1, min(100, q))

    # Already small AND no recompression needed (same format, under cap) → send
    # as-is. A PNG screenshot is recompressed even when small so the configured
    # (smaller) format still applies for context savings.
    if (
        len(raw_bytes) <= _CLOUD_MAX_BYTES
        and mime == out_mime
    ):
        return raw_bytes, mime
    try:
        import io

        from PIL import Image
    except Exception:  # noqa: BLE001 — Pillow unavailable → send original
        return raw_bytes, mime
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.load()
            # PNG/WebP keep alpha; JPEG cannot — flatten onto white for JPEG.
            if save_fmt == "JPEG" and img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                base = bg
            elif img.mode == "P":
                base = img.convert("RGBA")
            else:
                base = img

            def _save(frame: "Image.Image", quality_: int) -> bytes:
                buf = io.BytesIO()
                if save_fmt == "PNG":
                    frame.save(buf, format="PNG", optimize=True)
                elif save_fmt == "WEBP":
                    frame.save(buf, format="WEBP", quality=quality_, method=6)
                else:  # JPEG
                    frame.save(
                        buf, format="JPEG", quality=quality_, optimize=True
                    )
                return buf.getvalue()

            # 1) No resize: try the configured quality, then step down.
            cur_q = q
            best = _save(base, cur_q)
            while len(best) > _CLOUD_MAX_BYTES and cur_q > _CLOUD_QUALITY_FLOOR:
                cur_q = max(_CLOUD_QUALITY_FLOOR, cur_q - 10)
                best = _save(base, cur_q)
            if len(best) <= _CLOUD_MAX_BYTES:
                return best, out_mime

            # 2) LAST-RESORT downscale (rare: 4K/multi-monitor). Accepts small
            #    coordinate drift over a hard >5 MB rejection.
            w, h = base.size
            edge = max(w, h)
            while len(best) > _CLOUD_MAX_BYTES and edge > _CLOUD_MIN_EDGE_PX:
                edge = max(_CLOUD_MIN_EDGE_PX, int(edge * 0.8))
                scale = edge / float(max(w, h))
                frame = base.resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    Image.LANCZOS,
                )
                best = _save(frame, cur_q)
            return best, out_mime
    except Exception:  # noqa: BLE001 — decode/encode failure → send original
        return raw_bytes, mime


@runtime_checkable
class ImagePathResolver(Protocol):
    """Narrow read interface: reverse an image URL to its on-disk path.

    Satisfied by ``ImageUploadStorePort`` adapters
    (``FileSystemImageUploadStore.get_path``); declared here as a structural
    Protocol so this helper depends only on the one method it needs and never
    imports a concrete adapter.
    """

    def get_path(self, url: str) -> Any:  # -> pathlib.Path | None
        """Return the on-disk path for ``url`` or ``None`` if absent."""
        ...


def extract_image_refs(text: str) -> tuple[str, ...]:
    """Extract ``/api/images/files/...`` URLs from markdown image syntax.

    Returns the ordered tuple of matched URLs (possibly empty). Pure — no
    side-effects.
    """
    if not text:
        return ()
    refs = IMAGE_REF_PATTERN.findall(text)
    return tuple(refs) if refs else ()


def resolve_image_refs_to_vision_blocks(
    *,
    store: ImagePathResolver | None,
    image_refs: tuple[str, ...],
    source_text: str,
    placeholder_text: str = "请描述这张图片",
    cloud_format: str = _DEFAULT_CLOUD_FORMAT,
    cloud_quality: int = _DEFAULT_CLOUD_QUALITY,
    is_local_model: bool = False,
) -> list[dict[str, Any]]:
    """Resolve image URLs to an OpenAI-Vision content-block list.

    Reads each referenced image off disk via ``store.get_path`` and encodes it
    as a ``data:`` URL ``{"type":"image_url",...}`` block. The markdown image
    references are stripped from ``source_text`` to form a leading text block;
    when nothing remains, ``placeholder_text`` is used so the model still gets
    a textual cue alongside the image(s).

    ``is_local_model=True`` (an on-device ``local::`` turn) skips
    :func:`_encode_for_cloud` entirely and sends the on-disk bytes/mime
    UNCHANGED: the local decode path (GenieAPIService's ``stb_image``) does
    not support WebP, so the ``_encode_for_cloud`` recompression — meant only
    to shrink the payload for a CLOUD provider — silently produced an
    undecodable image for every local-model image turn (``stb_image: failed
    to load image``). Cloud turns are byte-for-byte unaffected.

    ``is_local_model=True`` also skips any ref whose extension is outside
    :data:`_LOCAL_SUPPORTED_IMAGE_EXTS`, so a WebP that slipped past the
    frontend's ``accept`` filter (drag-drop, paste, direct API call) is
    dropped instead of forwarded to a decoder that cannot read it — mirrors
    ``_audio_refs.py``'s ``_SUPPORTED_EXTS`` skip-and-continue pattern.

    Returns ``[]`` when ``store`` is ``None``, no refs resolve to an existing
    file, or any error occurs (best-effort: this never raises so a streaming
    turn is never broken by a missing/corrupt upload).
    """
    if store is None or not image_refs:
        return []

    blocks: list[dict[str, Any]] = []
    for ref in image_refs:
        if not ref.startswith(_URL_PREFIX + "/"):
            continue
        try:
            disk_path = None
            if hasattr(store, "get_path"):
                disk_path = store.get_path(ref)
            if disk_path is None or not disk_path.exists():
                continue
            ext = disk_path.suffix.lstrip(".").lower()
            if is_local_model and ext not in _LOCAL_SUPPORTED_IMAGE_EXTS:
                continue
            mime = _MIME_MAP.get(ext, "image/jpeg")
            raw_bytes = disk_path.read_bytes()
            if is_local_model:
                # On-device turn: the local decoder only understands the
                # original on-disk format (see docstring) — never recompress.
                out_bytes, out_mime = raw_bytes, mime
            else:
                # Recompress the CLOUD copy only (on-disk original is
                # untouched) to the configured format/quality so it fits the
                # provider's per-image cap and stays light in context.
                # Applies uniformly to user uploads AND computer screenshots
                # (both reach the cloud through this path).
                out_bytes, out_mime = _encode_for_cloud(
                    raw_bytes, mime, fmt=cloud_format, quality=cloud_quality
                )
            b64_str = base64.b64encode(out_bytes).decode("ascii")
            data_url = f"data:{out_mime};base64,{b64_str}"
            blocks.append(
                {"type": "image_url", "image_url": {"url": data_url}}
            )
        except Exception:  # noqa: BLE001 — best-effort decode
            continue

    if not blocks:
        return []

    clean_text = re.sub(
        r"!\[[^\]]*\]\([^)]*\)\n?", "", source_text or ""
    ).strip()

    content_blocks: list[dict[str, Any]] = []
    content_blocks.append(
        {"type": "text", "text": clean_text if clean_text else placeholder_text}
    )
    content_blocks.extend(blocks)
    return content_blocks


# ── History image replay ──────────────────────────────────────────────────────
# Only the CURRENT turn's images reach the model as vision blocks; a rebuilt
# history replays each past user turn as plain text (its ``![..](/api/images/
# files/..)`` markdown), so on turn 2 the model can no longer see turn 1's
# image. The helpers below re-attach the pixels of the MOST RECENT past image
# turns to an already-built wire, bounded by an image budget.

#: Max number of past images re-sent per request (newest first). ``0``
#: disables history image replay entirely.
HISTORY_IMAGE_REPLAY_MAX_IMAGES = 2

#: Text block for a replayed message whose text was ONLY image markdown (the
#: current turn's "请描述这张图片" placeholder would read as a fresh request).
HISTORY_IMAGE_REPLAY_PLACEHOLDER = "[earlier image]"


def _role_of(msg: Any) -> str:
    """Role string of a ``Message`` (``role.value``) or a wire dict."""
    if isinstance(msg, dict):
        return str(msg.get("role") or "")
    role = getattr(msg, "role", None)
    return str(getattr(role, "value", role) or "")


def collect_replayable_image_refs(
    history: tuple[Any, ...] | list[Any],
    *,
    model_id: str | None,
) -> frozenset[str]:
    """Image URLs from past user turns that ``model_id`` already accepted.

    No vision-capability flag exists, so the gate is empirical: a user
    message's refs qualify only when the assistant reply that answered it
    (the next ``assistant`` message before the next ``user`` message) was
    produced by ``model_id`` — proof this model took that image without an
    error. After a switch to another (possibly text-only) model, history
    images are not re-sent, so the switch can never turn into a 400 on
    every later turn.

    Pure: reads ``Message``-shaped objects (``role.value`` /
    ``content.text`` / ``model_id``); plain-dict rows (compressed history)
    carry no ``model_id`` and never qualify.
    """
    if not model_id or not history:
        return frozenset()
    items = list(history)
    eligible: set[str] = set()
    for i, msg in enumerate(items):
        if isinstance(msg, dict) or _role_of(msg) != "user":
            continue
        refs = extract_image_refs(
            getattr(getattr(msg, "content", None), "text", "") or ""
        )
        if not refs:
            continue
        for nxt in items[i + 1 :]:
            nxt_role = _role_of(nxt)
            if nxt_role == "user":
                break
            if nxt_role == "assistant":
                if (
                    not isinstance(nxt, dict)
                    and getattr(nxt, "model_id", None) == model_id
                ):
                    eligible.update(refs)
                break
    return frozenset(eligible)


def attach_history_image_blocks(
    messages: list[dict[str, Any]],
    *,
    store: ImagePathResolver | None,
    eligible_refs: frozenset[str] | set[str],
    max_images: int = HISTORY_IMAGE_REPLAY_MAX_IMAGES,
    start: int = 0,
    cloud_format: str = _DEFAULT_CLOUD_FORMAT,
    cloud_quality: int = _DEFAULT_CLOUD_QUALITY,
    cache: dict[str, list[dict[str, Any]]] | None = None,
) -> int:
    """Re-attach vision blocks to the most recent past image turns, in place.

    Walks ``messages[start:-1]`` newest → oldest (the last element is the
    CURRENT user turn and is never touched; ``start`` skips a compaction
    checkpoint's frozen head). A ``role: user`` row with ``str`` content is
    converted to an OpenAI-Vision block list (text kept, markdown stripped)
    only when EVERY image ref in it is in ``eligible_refs`` and fits the
    remaining ``max_images`` budget — whole-message granularity, so a turn
    never keeps some of its images and loses others. The walk stops at the
    first eligible message that does not fit (an older image never jumps
    over a newer one). A message whose files are all gone keeps its text
    and consumes no budget.

    Converted rows are REPLACED with new dicts (the source rows may be
    shared, e.g. a checkpoint's ``compacted_wire``). ``cache`` (when given)
    maps each row's original text → its resolved blocks (``[]`` when nothing
    resolved): a later call with the same cache reuses them instead of
    re-reading + re-encoding the files every agentic round (and keeps the
    bytes identical across rounds), and :func:`revert_history_image_blocks`
    uses it to undo the replay before a wire is fed to compaction. Returns
    the number of image blocks attached.
    """
    # Need at least one history row before the trailing current turn.
    if max_images <= 0 or store is None or not eligible_refs or not messages[:-1]:
        return 0
    remaining = int(max_images)
    attached = 0
    lo = max(0, int(start or 0))
    for i in range(len(messages) - 2, lo - 1, -1):
        msg = messages[i]
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        text = msg.get("content")
        if not isinstance(text, str):
            continue
        refs = extract_image_refs(text)
        if not refs or not all(r in eligible_refs for r in refs):
            continue
        if len(refs) > remaining:
            break
        blocks = cache.get(text) if cache is not None else None
        if blocks is None:
            blocks = resolve_image_refs_to_vision_blocks(
                store=store,
                image_refs=refs,
                source_text=text,
                placeholder_text=HISTORY_IMAGE_REPLAY_PLACEHOLDER,
                cloud_format=cloud_format,
                cloud_quality=cloud_quality,
            )
            if cache is not None:
                cache[text] = blocks
        n = sum(1 for b in blocks if b.get("type") == "image_url")
        if not n:
            continue
        messages[i] = {**msg, "content": blocks}
        remaining -= n
        attached += n
        if remaining <= 0:
            break
    return attached


def revert_history_image_blocks(
    messages: list[dict[str, Any]],
    cache: dict[str, list[dict[str, Any]]] | None,
) -> list[dict[str, Any]]:
    """Undo :func:`attach_history_image_blocks` on a wire (returns a new list).

    Every ``role: user`` row whose content is one of the ``cache``'s block
    lists (the same object, or an equal copy) gets its original markdown
    text back, so replayed data URLs never reach a compaction input (whose
    verbatim tail is persisted in the checkpoint). Rows are replaced, not
    mutated; every other row passes through unchanged.
    """
    if not cache:
        return messages
    out: list[dict[str, Any]] = []
    for msg in messages:
        row = msg
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list) and content and msg.get("role") == "user":
            for text, blocks in cache.items():
                if blocks and (content is blocks or content == blocks):
                    row = {**msg, "content": text}
                    break
        out.append(row)
    return out
