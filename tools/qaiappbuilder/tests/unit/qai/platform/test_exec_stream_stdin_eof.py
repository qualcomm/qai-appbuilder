# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Streaming exec gives the child EOF on stdin.

An inherited, never-closed stdin pipe made ``node --check -`` (and any command that reads
stdin) wait forever; the call looked hung until the user noticed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest



# The parent's own stdin must be an OPEN pipe (as for a backend started by a GUI/launcher),
# otherwise an un-redirected child would see EOF anyway and the test proves nothing.
_PARENT = r"""
import asyncio, sys
from qai.tools.infrastructure.tool_exec_stream import ExecStreamFrameKind, stream_exec

async def main():
    argv = [sys.executable, "-c", "import sys; print('got', len(sys.stdin.read()))"]
    frames, _ = await stream_exec("x", argv=argv)
    print("".join([f.data async for f in frames if f.kind is ExecStreamFrameKind.STDOUT]).strip())

asyncio.run(main())
"""


def test_child_sees_eof_even_when_parent_stdin_is_an_open_pipe() -> None:
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[4] / "src")}
    parent = subprocess.Popen(
        [sys.executable, "-c", _PARENT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        # wait(), NOT communicate(): communicate() closes our stdin pipe, which would hide the bug.
        parent.wait(timeout=20)
    except subprocess.TimeoutExpired:
        parent.kill()
        pytest.fail("child hung waiting for stdin (stdin not redirected to DEVNULL)")
    finally:
        parent.stdin.close()
    out, err = parent.stdout.read(), parent.stderr.read()
    assert "got 0" in out, (out, err)

