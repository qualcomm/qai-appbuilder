# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Regression: aria2c path must not treat "target exists, no .aria2" as done.

With ``--file-allocation=none`` aria2 creates the (empty/partial) target at
once but only writes ``<file>.aria2`` on auto-save. Hashing that early file
produced a bogus ``Checksum mismatch`` (e3b0c442... = SHA256 of empty data).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from qai.service_release.infrastructure import download_engine as de
from qai.service_release.infrastructure.download_engine import HttpxDownloadEngine
from qai.service_release.domain.value_objects import DownloadStatus

PAYLOAD = b"x" * 4096
FILENAME = "m.gguf"
URL = "https://example.invalid/m.gguf"


class _FakeDaemon:
    exe_path = "aria2c"
    can_auto_install = False
    available = True

    def __init__(self, target: Path) -> None:
        self._target = target
        self._polls = 0

    async def ensure_binary(self) -> bool:
        return True

    def ensure_daemon(self) -> bool:
        return True

    def add_uri_options(self, save_dir, filename):
        return {}

    async def rpc(self, client, method, params=None):
        if method == "aria2.addUri":
            # aria2 creates the target immediately, no .aria2 written yet.
            self._target.write_bytes(b"")
            return {"result": "gid1"}
        if method == "aria2.tellStatus":
            self._polls += 1
            if self._polls < 3:
                return {"result": {"status": "active", "completedLength": "0",
                                   "totalLength": str(len(PAYLOAD))}}
            self._target.write_bytes(PAYLOAD)
            return {"result": {"status": "complete",
                               "completedLength": str(len(PAYLOAD)),
                               "totalLength": str(len(PAYLOAD))}}
        return {"result": {}}


class _Settings:
    async def read(self):
        return SimpleNamespace(ssl_verify=True, download_timeout_seconds=30)


@pytest.mark.asyncio
async def test_empty_target_without_ctrl_file_is_not_treated_as_complete(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(de, "POLL_INTERVAL", 0.01)
    save_dir = tmp_path / "dl"
    save_dir.mkdir()
    target = save_dir / FILENAME
    engine = HttpxDownloadEngine(
        paths=SimpleNamespace(download_dir=tmp_path),
        settings=_Settings(),
        aria2c=_FakeDaemon(target),
    )
    frames = [
        f
        async for f in engine._stream_aria2c(
            task_id="t",
            save_dir=save_dir,
            save_path=target,
            filename=FILENAME,
            download_url=URL,
            checksum_sha256=hashlib.sha256(PAYLOAD).hexdigest(),
            cancel=__import__("asyncio").Event(),
        )
    ]
    assert frames[-1].status == DownloadStatus.DONE, frames[-1].error
    assert not any(f.status == DownloadStatus.ERROR for f in frames)
    assert target.read_bytes() == PAYLOAD
