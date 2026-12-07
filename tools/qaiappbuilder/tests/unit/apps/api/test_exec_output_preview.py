# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""What the model sees of a large exec result: each stream keeps its END.

A command's stdout and stderr are composed into ONE text and, above 16 KB, the model
is shown only the first 2 KB and the last 2 KB of it. A converter that prints its
result on stdout and a few hundred warnings on stderr therefore showed the model
nothing but warnings: the result sat in the omitted middle, and the model ran
``dir`` to find out whether the command had worked. The preview is now cut per
stream, so the end of stdout and the end of stderr both survive. The persisted file
is still the full text.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.api.di import (
    _compose_streaming_exec_output,
    _exec_preview_sections,
    _StreamingToolInvocationBridge,
)
from qai.ai_coding.infrastructure.tools.tool_result_store import (
    FileSystemToolResultStore,
    build_sectioned_preview,
)

pytestmark = pytest.mark.unit

HEAD = TAIL = 2 * 1024


def _store(tmp_path: Path) -> FileSystemToolResultStore:
    return FileSystemToolResultStore(root=tmp_path, head_bytes=HEAD, tail_bytes=TAIL)


def _compose(stdout: str, stderr: str, *, exit_code: int = 0) -> str:
    return _compose_streaming_exec_output(
        stdout=stdout, stderr=stderr, exit_code=exit_code, timed_out=False,
        command="cmd", sandboxed=False,
        format_exit_diagnostics=lambda *a, **k: "",
    )


def _bridge(tmp_path: Path) -> _StreamingToolInvocationBridge:
    return _StreamingToolInvocationBridge(object(), tool_result_store=_store(tmp_path))


def _converter_run() -> tuple[str, str]:
    """The shape of the real W8A8 conversion: 56 KB of stdout, 49 KB of warnings."""
    stdout = "[STEP 1] ONNX -> DLC\n" + "".join(
        f"progress line {i} ........ {i % 100}%\n" for i in range(1600)
    )
    stdout += (
        "[OK] real_esrgan_x4plus_w8a8.bin\n"
        "Pipeline complete: real_esrgan_x4plus [w8a8]\n"
        "  Binary   : output\\real_esrgan_x4plus_w8a8.bin  (30,196,648 bytes)\n"
    )
    stderr = "".join(
        f"2026-12-03 21:48:{i % 60:02d} - 283 - WARNING - LeakyRelu not supported #{i}\n"
        for i in range(600)
    )
    stderr += "2026-12-03 21:49:18 - 278 - INFO - Quantized Model saved at: x.dlc\n"
    assert len(stdout.encode()) > 40_000 and len(stderr.encode()) > 40_000
    return stdout, stderr


def test_a_long_stderr_no_longer_hides_the_end_of_stdout(tmp_path: Path) -> None:
    stdout, stderr = _converter_run()
    consolidated = _compose(stdout, stderr)
    preview = _bridge(tmp_path)._store_consolidated(
        consolidated, stdout=stdout, stderr=stderr
    )
    # the result AND the last warning line are both in what the model sees
    assert "Pipeline complete: real_esrgan_x4plus [w8a8]" in preview
    assert "(30,196,648 bytes)" in preview
    assert "Quantized Model saved at: x.dlc" in preview
    assert "[stderr]" in preview
    # still a small preview, not the whole text
    assert len(preview.encode()) < HEAD + TAIL + 1024
    assert "[full_output_saved] path=" in preview


def test_the_old_preview_did_lose_it(tmp_path: Path) -> None:
    """The regression this fixes, shown on the same text."""
    stdout, stderr = _converter_run()
    consolidated = _compose(stdout, stderr)
    old = _store(tmp_path).store(consolidated, tool_name="exec", context_hint="stdout")
    assert "Pipeline complete" not in old.preview


def test_the_saved_file_is_the_full_text(tmp_path: Path) -> None:
    stdout, stderr = _converter_run()
    consolidated = _compose(stdout, stderr)
    preview = _bridge(tmp_path)._store_consolidated(
        consolidated, stdout=stdout, stderr=stderr
    )
    path = preview.split("[full_output_saved] path=", 1)[1].splitlines()[0]
    assert Path(path).read_bytes().decode("utf-8") == consolidated


def test_a_failed_command_keeps_the_exit_code_and_the_error_at_the_end(
    tmp_path: Path,
) -> None:
    stdout = "".join(f"building {i}\n" for i in range(3000))
    stderr = "".join(f"warning: unused {i}\n" for i in range(2000))
    stderr += "Traceback (most recent call last):\nValueError: the real cause\n"
    consolidated = _compose(stdout, stderr, exit_code=1)
    preview = _bridge(tmp_path)._store_consolidated(
        consolidated, stdout=stdout, stderr=stderr
    )
    assert "ValueError: the real cause" in preview
    assert "[exit code: 1]" in preview
    assert "building 2999" in preview


def test_a_small_stream_is_shown_whole_and_gives_its_room_to_the_other(
    tmp_path: Path,
) -> None:
    stdout = "status: ok\nartifact: /out/model.bin\n"
    stderr = "".join(f"noise {i}\n" for i in range(8000))
    consolidated = _compose(stdout, stderr)
    preview = _bridge(tmp_path)._store_consolidated(
        consolidated, stdout=stdout, stderr=stderr
    )
    assert stdout.rstrip() in preview  # untouched, not cut
    assert "noise 7999" in preview


def test_a_result_under_the_threshold_is_not_touched(tmp_path: Path) -> None:
    stdout, stderr = "done\n", "a warning\n"
    consolidated = _compose(stdout, stderr)
    out = _bridge(tmp_path)._store_consolidated(
        consolidated, stdout=stdout, stderr=stderr
    )
    assert out == consolidated
    assert list(tmp_path.iterdir()) == []


def test_without_the_streams_the_preview_is_the_old_one_string_cut(
    tmp_path: Path,
) -> None:
    """Abort / hand-off notices and old callers: unchanged behaviour."""
    text = "x" * 40_000
    out = _bridge(tmp_path)._store_consolidated(text)
    assert "[omitted" in out and "[full_output_saved]" in out
    assert len(out.encode()) < 5000


def test_a_text_that_does_not_start_with_the_streams_falls_back(
    tmp_path: Path,
) -> None:
    stdout, stderr = _converter_run()
    consolidated = "[Backgrounded] something else " + "z" * 40_000
    assert _exec_preview_sections(consolidated, stdout, stderr) is None
    out = _bridge(tmp_path)._store_consolidated(
        consolidated, stdout=stdout, stderr=stderr
    )
    assert out.startswith("[Backgrounded]")


def test_sections_and_tail_are_recovered_from_the_composed_text() -> None:
    stdout, stderr = "out line\n", "err line\n"
    consolidated = _compose(stdout, stderr, exit_code=2) + "\n[hint] extra"
    sections, tail = _exec_preview_sections(consolidated, stdout, stderr)  # type: ignore[misc]
    assert sections == ["out line", "[stderr]\nerr line"]
    assert "\n".join(sections) + tail == consolidated
    assert "[exit code: 2]" in tail and tail.endswith("[hint] extra")


def test_multibyte_text_is_never_split_mid_character() -> None:
    cjk = "转换完成。" * 3000
    preview, total, omitted = build_sectioned_preview([cjk, cjk], "", budget_bytes=1000)
    assert "\ufffd" not in preview
    assert omitted > 0 and total > 1000


def test_the_fixed_tail_is_kept_even_when_the_sections_are_huge() -> None:
    big = "a" * 50_000
    preview, _, _ = build_sectioned_preview(
        [big, big], "[exit code: 7]", budget_bytes=2000
    )
    assert "[exit code: 7]" in preview


def test_the_streaming_bridge_hands_the_streams_to_the_store() -> None:
    seen: dict[str, object] = {}

    class _Store:
        def store(self, output: str, **kw: object) -> SimpleNamespace:
            seen.update(kw)
            return SimpleNamespace(preview="P", stored=True, truncated=True)

    bridge = _StreamingToolInvocationBridge(object(), tool_result_store=_Store())
    stdout, stderr = "o\n", "e\n"
    assert bridge._store_consolidated(
        _compose(stdout, stderr), stdout=stdout, stderr=stderr
    ) == "P"
    assert seen["preview_sections"] == ["o", "[stderr]\ne"]
    assert seen["preview_fixed_tail"] == ""


def test_a_store_without_the_new_parameters_still_works() -> None:
    class _OldStore:
        def store(self, output, *, tool_name="", context_hint="", force=False):
            return SimpleNamespace(preview="old", stored=True, truncated=True)

    bridge = _StreamingToolInvocationBridge(object(), tool_result_store=_OldStore())
    stdout, stderr = "o\n", "e\n"
    assert bridge._store_consolidated(
        _compose(stdout, stderr), stdout=stdout, stderr=stderr
    ) == "old"
