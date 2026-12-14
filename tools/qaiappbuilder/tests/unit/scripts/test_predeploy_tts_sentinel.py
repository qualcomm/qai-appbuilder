# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""scripts/setup/predeploy_tts_runtime.py: the sentinel is read, keyed on interpreter + package versions."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "setup" / "predeploy_tts_runtime.py"


@pytest.fixture
def mod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    spec = importlib.util.spec_from_file_location("predeploy_tts_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "NLTK_DIR", tmp_path / "nltk_data")
    monkeypatch.setattr(m, "SENTINEL", tmp_path / "nltk_data" / ".predeploy_ok")
    monkeypatch.setattr(m, "G2P_CACHE", tmp_path / "g2p_cache.pkl")
    monkeypatch.delenv("QAI_PREDEPLOY_FORCE", raising=False)
    return m


def test_fresh_sentinel_skips(mod) -> None:
    mod.G2P_CACHE.write_bytes(b"x")
    mod._write_sentinel()
    assert mod._already_done() is True


def test_missing_cache_or_force_redoes(mod, monkeypatch: pytest.MonkeyPatch) -> None:
    mod._write_sentinel()
    assert mod._already_done() is False  # no g2p_cache.pkl
    mod.G2P_CACHE.write_bytes(b"x")
    monkeypatch.setenv("QAI_PREDEPLOY_FORCE", "1")
    assert mod._already_done() is False


def test_other_interpreter_or_versions_redo(mod) -> None:
    mod.G2P_CACHE.write_bytes(b"x")
    mod.NLTK_DIR.mkdir(parents=True)
    mod.SENTINEL.write_text("ok at then\npython=C:/old/venv/python.exe\n", encoding="utf-8")  # old format
    assert mod._already_done() is False
