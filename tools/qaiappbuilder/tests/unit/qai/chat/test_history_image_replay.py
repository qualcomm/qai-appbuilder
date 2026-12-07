# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""History image replay — past images re-sent to the model that saw them.

Only the current turn's images used to reach the model as vision blocks; a
rebuilt history replayed every past user turn as plain markdown text, so on
turn 2 the model could no longer see turn 1's image. The wire builders now
re-attach the most recent past images (budget
``HISTORY_IMAGE_REPLAY_MAX_IMAGES``), gated on the answering assistant turn
having been produced by the SAME model as this request.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest
from tests.unit.qai.chat.fakes import (
    FakeClock,
    FakeConversationRepository,
    FakeIdGenerator,
    FakeStreamAbortRegistry,
    FakeTabSessionStore,
)

from qai.chat.application.use_cases import (
    CreateConversationInput,
    CreateConversationUseCase,
    StreamChatInput,
    StreamChatUseCase,
    streaming,
)
from qai.chat.application.use_cases._agentic_kernel import CompactionCheckpoint
from qai.chat.application.use_cases._image_refs import (
    HISTORY_IMAGE_REPLAY_PLACEHOLDER,
    attach_history_image_blocks,
    collect_replayable_image_refs,
    revert_history_image_blocks,
)
from qai.chat.domain.content import MessageContent, MessageRole
from qai.chat.domain.ids import MessageId, TabId
from qai.chat.domain.message import Message

pytestmark = [pytest.mark.unit]

MODEL = "claude-sonnet-4"
URL_PREFIX = "/api/images/files"


class _NullLLM:
    def stream(self, request):  # pragma: no cover
        raise AssertionError("LLM should not be called in these tests")


class _NullTools:
    async def invoke(self, request):  # pragma: no cover
        raise AssertionError("tools should not be called")

    def schemas(self):
        return ()


class _Store:
    """Minimal ``ImagePathResolver``: URL → file under ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def get_path(self, url: str) -> Path | None:
        if not url.startswith(URL_PREFIX + "/"):
            return None
        return self.root / url[len(URL_PREFIX) + 1 :]


def _now() -> datetime.datetime:
    return datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


def _img(root: Path, name: str) -> str:
    """Write a fake PNG under ``root`` and return its markdown ref."""
    (root / name).write_bytes(b"\x89PNG fake " + name.encode())
    return f"![{name}]({URL_PREFIX}/{name})"


def _user(idx: int, text: str) -> Message:
    return Message(
        id=MessageId(f"u-{idx}"),
        role=MessageRole.USER,
        content=MessageContent(text=text),
        created_at=_now(),
    )


def _assistant(idx: int, text: str = "ok", model_id: str | None = MODEL) -> Message:
    return Message(
        id=MessageId(f"a-{idx}"),
        role=MessageRole.ASSISTANT,
        content=MessageContent(text=text),
        created_at=_now(),
        model_id=model_id,
    )


async def _make_conv(messages):
    repo = FakeConversationRepository()
    conv = await CreateConversationUseCase(
        conversations=repo,
        clock=FakeClock(),
        ids=FakeIdGenerator(),
    ).execute(CreateConversationInput(title="t"))
    for m in messages:
        conv.append_message(m)
    return conv


def _build_uc(root: Path | None) -> StreamChatUseCase:
    return StreamChatUseCase(
        conversations=FakeConversationRepository(),
        tabs=FakeTabSessionStore(),
        llm=_NullLLM(),
        tools=_NullTools(),
        abort_registry=FakeStreamAbortRegistry(),
        clock=FakeClock(),
        ids=FakeIdGenerator(),
        # PNG out-format: small PNG files pass through unchanged (no Pillow).
        cloud_image_config_provider=lambda: ("png", 50),
        image_upload_store=_Store(root) if root is not None else None,
    )


def _request(conv, text: str = "what was in the earlier image?", model=MODEL):
    return StreamChatInput(
        tab_id=TabId("tab-1"),
        conversation_id=conv.id,
        user_message=MessageContent(text=text),
        model_hint=model,
    )


def _image_count(msg: dict) -> int:
    content = msg.get("content")
    if not isinstance(content, list):
        return 0
    return sum(1 for b in content if b.get("type") == "image_url")


def _user_rows(wire: list[dict]) -> list[dict]:
    return [m for m in wire if m.get("role") == "user"]


# ---------------------------------------------------------------------------
# Pure helper
# ---------------------------------------------------------------------------
def test_budget_keeps_only_newest_whole_messages(tmp_path: Path) -> None:
    a, b, c = _img(tmp_path, "a.png"), _img(tmp_path, "b.png"), _img(tmp_path, "c.png")
    wire = [
        {"role": "user", "content": f"{a}\nfirst"},
        {"role": "assistant", "content": "x"},
        {"role": "user", "content": f"{b}\n{c}\nsecond"},
        {"role": "assistant", "content": "y"},
        {"role": "user", "content": "now"},
    ]
    refs = frozenset(f"{URL_PREFIX}/{n}" for n in ("a.png", "b.png", "c.png"))
    n = attach_history_image_blocks(
        wire,
        store=_Store(tmp_path),
        eligible_refs=refs,
        max_images=2,
        cloud_format="png",
    )
    assert n == 2
    # Newest message (two images) converted as a whole, text kept.
    assert _image_count(wire[2]) == 2
    assert wire[2]["content"][0] == {"type": "text", "text": "second"}
    # Budget exhausted → older message stays plain text.
    assert wire[0]["content"] == f"{a}\nfirst"
    # Current turn never touched.
    assert wire[-1] == {"role": "user", "content": "now"}


def test_message_that_does_not_fit_stops_the_walk(tmp_path: Path) -> None:
    a, b, c = _img(tmp_path, "a.png"), _img(tmp_path, "b.png"), _img(tmp_path, "c.png")
    wire = [
        {"role": "user", "content": a},
        {"role": "user", "content": f"{b}{c}"},
        {"role": "user", "content": "now"},
    ]
    refs = frozenset(f"{URL_PREFIX}/{n}" for n in ("a.png", "b.png", "c.png"))
    n = attach_history_image_blocks(
        wire,
        store=_Store(tmp_path),
        eligible_refs=refs,
        max_images=1,
        cloud_format="png",
    )
    # The 2-image message does not fit max=1 → stop; the older one-image
    # message never jumps over it, and no message is half-converted.
    assert n == 0
    assert all(isinstance(m["content"], str) for m in wire)


def test_image_only_message_uses_placeholder(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    wire = [{"role": "user", "content": a}, {"role": "user", "content": "now"}]
    attach_history_image_blocks(
        wire,
        store=_Store(tmp_path),
        eligible_refs={f"{URL_PREFIX}/a.png"},
        cloud_format="png",
    )
    assert wire[0]["content"][0] == {
        "type": "text",
        "text": HISTORY_IMAGE_REPLAY_PLACEHOLDER,
    }


def test_missing_file_keeps_text_and_budget(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    gone = f"![gone.png]({URL_PREFIX}/gone.png)"
    wire = [
        {"role": "user", "content": a},
        {"role": "user", "content": gone},
        {"role": "user", "content": "now"},
    ]
    n = attach_history_image_blocks(
        wire,
        store=_Store(tmp_path),
        eligible_refs={f"{URL_PREFIX}/a.png", f"{URL_PREFIX}/gone.png"},
        max_images=1,
        cloud_format="png",
    )
    assert n == 1
    assert wire[1]["content"] == gone
    assert _image_count(wire[0]) == 1


def test_ineligible_or_head_rows_untouched(tmp_path: Path) -> None:
    a, b = _img(tmp_path, "a.png"), _img(tmp_path, "b.png")
    head = {"role": "user", "content": a}
    wire = [
        head,
        {"role": "user", "content": b},
        {"role": "user", "content": "now"},
    ]
    n = attach_history_image_blocks(
        wire,
        store=_Store(tmp_path),
        eligible_refs={f"{URL_PREFIX}/a.png"},  # b not eligible
        start=1,
        cloud_format="png",
    )
    assert n == 0
    assert wire[0] is head and head["content"] == a
    assert wire[1]["content"] == b


def test_revert_restores_markdown(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    wire = [{"role": "user", "content": f"{a} hi"}, {"role": "user", "content": "now"}]
    cache: dict = {}
    attach_history_image_blocks(
        wire,
        store=_Store(tmp_path),
        eligible_refs={f"{URL_PREFIX}/a.png"},
        cloud_format="png",
        cache=cache,
    )
    copied = [dict(m) for m in wire]
    reverted = revert_history_image_blocks(copied, cache)
    assert reverted[0]["content"] == f"{a} hi"
    assert reverted[1] == {"role": "user", "content": "now"}


def test_collect_requires_same_model_answer() -> None:
    hist = (
        _user(1, f"![x]({URL_PREFIX}/x.png)"),
        _assistant(1, model_id="other-model"),
        _user(2, f"![y]({URL_PREFIX}/y.png)"),
        _assistant(2, model_id=MODEL),
        _user(3, f"![z]({URL_PREFIX}/z.png)"),  # never answered
    )
    assert collect_replayable_image_refs(hist, model_id=MODEL) == {f"{URL_PREFIX}/y.png"}


# ---------------------------------------------------------------------------
# StreamChatUseCase wiring
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_base_wire_attaches_history_image(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    conv = await _make_conv([_user(1, f"{a}\nwhat is this?"), _assistant(1)])
    uc = _build_uc(tmp_path)
    req = _request(conv)
    wire = uc._build_base_wire_messages(
        conv=conv,
        request=req,
        compressed_history=None,
    )
    users = _user_rows(wire)
    assert _image_count(users[0]) == 1
    assert users[0]["content"][0]["text"] == "what is this?"
    # Current turn is still plain text.
    assert users[-1]["content"] == req.user_message.text
    # The source Message is never mutated.
    assert conv.messages[0].content.text == f"{a}\nwhat is this?"


@pytest.mark.asyncio
async def test_local_model_unchanged(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    conv = await _make_conv([_user(1, a), _assistant(1, model_id="local::qwen")])
    uc = _build_uc(tmp_path)
    wire = uc._build_base_wire_messages(
        conv=conv,
        request=_request(conv, model="local::qwen"),
        compressed_history=None,
    )
    assert _user_rows(wire)[0]["content"] == a


@pytest.mark.asyncio
async def test_model_mismatch_unchanged(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    conv = await _make_conv([_user(1, a), _assistant(1, model_id="gpt-4o")])
    uc = _build_uc(tmp_path)
    wire = uc._build_base_wire_messages(
        conv=conv,
        request=_request(conv),
        compressed_history=None,
    )
    assert _user_rows(wire)[0]["content"] == a


@pytest.mark.asyncio
async def test_no_store_unchanged(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    conv = await _make_conv([_user(1, a), _assistant(1)])
    uc = _build_uc(None)
    wire = uc._build_base_wire_messages(
        conv=conv,
        request=_request(conv),
        compressed_history=None,
    )
    assert _user_rows(wire)[0]["content"] == a


@pytest.mark.asyncio
async def test_disabled_by_zero_budget(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(streaming, "_HISTORY_IMAGE_REPLAY_MAX_IMAGES", 0)
    a = _img(tmp_path, "a.png")
    conv = await _make_conv([_user(1, a), _assistant(1)])
    uc = _build_uc(tmp_path)
    wire = uc._build_base_wire_messages(
        conv=conv,
        request=_request(conv),
        compressed_history=None,
    )
    assert _user_rows(wire)[0]["content"] == a


@pytest.mark.asyncio
async def test_build_llm_request_builds_messages_without_tool_calls(
    tmp_path: Path,
) -> None:
    """History with an image but no tool calls used to take the flat
    ``request.history`` path (plain text only); it now yields an explicit
    ``extra["messages"]`` carrying the image block."""
    a = _img(tmp_path, "a.png")
    conv = await _make_conv([_user(1, f"{a}\nlook"), _assistant(1)])
    uc = _build_uc(tmp_path)
    req = _request(conv)
    tab = type("_Tab", (), {"id": TabId("tab-1")})()
    llm_req = await uc._build_llm_request(
        conv=conv,
        tab=tab,
        request=req,
        compressed_history=None,
    )
    msgs = (llm_req.extra or {}).get("messages")
    assert isinstance(msgs, list) and msgs
    users = _user_rows(msgs)
    assert _image_count(users[0]) == 1
    assert users[-1]["content"] == req.user_message.text


@pytest.mark.asyncio
async def test_build_llm_request_text_history_stays_flat(tmp_path: Path) -> None:
    conv = await _make_conv([_user(1, "hi"), _assistant(1)])
    uc = _build_uc(tmp_path)
    tab = type("_Tab", (), {"id": TabId("tab-1")})()
    llm_req = await uc._build_llm_request(
        conv=conv,
        tab=tab,
        request=_request(conv),
        compressed_history=None,
    )
    assert "messages" not in (llm_req.extra or {})


@pytest.mark.asyncio
async def test_build_llm_request_multimodal_current_turn(tmp_path: Path) -> None:
    a = _img(tmp_path, "a.png")
    conv = await _make_conv([_user(1, a), _assistant(1)])
    uc = _build_uc(tmp_path)
    current_blocks = [
        {"type": "text", "text": "and this one?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
    ]
    req = StreamChatInput(
        tab_id=TabId("tab-1"),
        conversation_id=conv.id,
        user_message=MessageContent(text="and this one?"),
        model_hint=MODEL,
        extra={"image_content_blocks": current_blocks},
    )
    tab = type("_Tab", (), {"id": TabId("tab-1")})()
    llm_req = await uc._build_llm_request(
        conv=conv,
        tab=tab,
        request=req,
        compressed_history=None,
    )
    users = _user_rows(llm_req.extra["messages"])
    assert _image_count(users[0]) == 1  # history image re-attached
    assert users[-1]["content"] == current_blocks


@pytest.mark.asyncio
async def test_compaction_head_untouched(tmp_path: Path) -> None:
    a, b = _img(tmp_path, "a.png"), _img(tmp_path, "b.png")
    conv = await _make_conv(
        [
            _user(1, a),
            _assistant(1),  # folded into the head
            _user(2, f"{b} again"),
            _assistant(2),  # increment
        ]
    )
    head_row = {"role": "user", "content": a}
    head = [head_row, {"role": "assistant", "content": "ok"}]
    uc = _build_uc(tmp_path)
    uc._compaction_checkpoints[uc._conv_key(conv)] = CompactionCheckpoint(
        anchor_index=2,
        compacted_wire=head,
    )
    req = _request(conv)
    for wire in (
        uc._build_base_wire_messages(
            conv=conv,
            request=req,
            compressed_history=None,
        ),
        (
            await uc._build_llm_request(
                conv=conv,
                tab=type("_Tab", (), {"id": TabId("tab-1")})(),
                request=req,
                compressed_history=None,
            )
        ).extra["messages"],
    ):
        assert wire[0]["content"] == a  # head row stays text
        users = _user_rows(wire)
        assert any(_image_count(m) == 1 for m in users)  # increment replayed
    # The checkpoint's own wire is never mutated.
    assert head[0] is head_row and head_row["content"] == a
    # The per-turn cache lets compaction revert the replay.
    cache = req.extra[StreamChatUseCase._HISTORY_IMAGE_REPLAY_KEY]
    reverted = revert_history_image_blocks(
        uc._build_base_wire_messages(
            conv=conv,
            request=req,
            compressed_history=None,
        ),
        cache,
    )
    assert all(isinstance(m.get("content"), str) for m in _user_rows(reverted))
