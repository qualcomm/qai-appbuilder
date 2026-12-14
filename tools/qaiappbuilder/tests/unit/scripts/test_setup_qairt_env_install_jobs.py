# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""scripts/setup/setup_qairt_env.py install jobs (Windows x64 inference venv, x64 converter venv).

- every spec is handed to the installer each run (no import-name skip that ignored versions);
- x64 never installs PyPI qai-appbuilder (the ARM64EC build);
- torch + torchvision go in ONE job;
- a failed job makes the function return False instead of reporting success;
- torch for the converter venv follows the cn profile (aliyun find-links) and falls back to the other source.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "setup" / "setup_qairt_env.py"


@pytest.fixture
def mod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    spec = importlib.util.spec_from_file_location("setup_qairt_env_jobs_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    for venv in ("rt", "v310"):
        (tmp_path / venv / "Scripts").mkdir(parents=True)
        (tmp_path / venv / "Scripts" / "python.exe").write_text("")
    (tmp_path / "data" / "bin" / "uv").mkdir(parents=True)
    (tmp_path / "data" / "bin" / "uv" / "uv.exe").write_text("")
    monkeypatch.setattr(m, "_detect_platform", lambda: "windows")
    monkeypatch.setattr(m, "_detect_arch", lambda: "x86_64")
    monkeypatch.setattr(m, "_venv_arm64_path", lambda root: tmp_path / "rt")
    monkeypatch.setattr(m, "_venv_310_path", lambda root: tmp_path / "v310")
    monkeypatch.setenv("QAI_SKIP_PACK_DEPS", "1")
    m.calls = []

    def fake_run(cmd, capture=True, timeout=None):
        m.calls.append(cmd)
        return (not any(bad in cmd for bad in m.fail_on)), "", ""

    m.fail_on = ()
    monkeypatch.setattr(m, "_run", fake_run)
    return m


def test_x64_inference_jobs(mod, tmp_path: Path) -> None:
    assert mod.install_inference_deps(tmp_path) is True
    joined = "\n".join(mod.calls)
    assert "qai-appbuilder" not in joined
    torch_cmds = [c for c in mod.calls if '"torch"' in c]
    assert len(torch_cmds) == 1 and '"torchvision"' in torch_cmds[0]
    assert "--index-url" not in torch_cmds[0]  # x64 wheels come from PyPI (mirrored)
    assert any('"Pillow"' in c for c in mod.calls)  # installed / checked every run, no import-name skip


def test_failed_job_is_reported(mod, tmp_path: Path) -> None:
    mod.fail_on = ('"scipy"',)
    assert mod.install_inference_deps(tmp_path) is False


@pytest.mark.parametrize("profile,first", [("cn", "mirrors.aliyun.com"), ("official", "download.pytorch.org")])
def test_converter_torch_source_follows_profile(mod, tmp_path: Path, monkeypatch, profile, first) -> None:
    monkeypatch.setenv("QAI_NET_PROFILE", profile)
    assert mod.install_python_deps(tmp_path) is True
    torch_cmds = [c for c in mod.calls if "torch==" in c]
    assert len(torch_cmds) == 1 and "torchvision==" in torch_cmds[0] and first in torch_cmds[0]


def test_converter_torch_falls_back_to_the_other_source(mod, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("QAI_NET_PROFILE", "cn")
    mod.fail_on = ("mirrors.aliyun.com",)
    assert mod.install_python_deps(tmp_path) is True
    torch_cmds = [c for c in mod.calls if "torch==" in c]
    assert [("aliyun" in c, "pytorch.org" in c) for c in torch_cmds] == [(True, False), (False, True)]
