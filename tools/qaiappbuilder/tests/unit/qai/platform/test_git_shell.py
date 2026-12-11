# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Tests for the shared Git-bash resolver (``qai.platform.process.git_shell``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from qai.platform.process import git_shell as gs


def _pe(path: Path, machine: int) -> None:
    """Write a minimal PE header with the given COFF machine value."""
    data = bytearray(0x100)
    data[0:2] = b"MZ"
    data[0x3C:0x40] = (0x80).to_bytes(4, "little")
    data[0x80:0x84] = b"PE\x00\x00"
    data[0x84:0x86] = machine.to_bytes(2, "little")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    """Pretend to be Windows with empty system locations under tmp_path."""
    monkeypatch.setattr(gs.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.setattr(gs, "_registry_install_paths", lambda: [])
    monkeypatch.setattr(gs, "current_pe_machine", lambda: 0x8664)
    gs.clear_cache()
    yield
    gs.clear_cache()


def test_not_found_returns_none():
    assert gs.resolve_git_shell("bash") is None
    assert gs.git_bash_available() is False
    assert gs.exec_tool_hint() == ""


def test_rejects_unknown_shell_name():
    assert gs.resolve_git_shell("cmd") is None


def test_non_windows_returns_none(monkeypatch):
    monkeypatch.setattr(gs.sys, "platform", "linux")
    assert gs.resolve_git_shell("bash") is None


def test_system_git_under_program_files(tmp_path):
    exe = tmp_path / "pf" / "Git" / "bin" / "bash.exe"
    _pe(exe, 0x8664)
    assert gs.resolve_git_shell("bash") == str(exe)
    assert gs.git_bash_available() is True
    assert "prefer shell='sh'" in gs.exec_tool_hint()


def test_registry_install_path_is_used(tmp_path, monkeypatch):
    root = tmp_path / "custom" / "Git"
    exe = root / "bin" / "bash.exe"
    _pe(exe, 0x8664)
    monkeypatch.setattr(gs, "_registry_install_paths", lambda: [root])
    assert gs.resolve_git_shell("bash") == str(exe)


def test_registry_value_without_file_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "_registry_install_paths", lambda: [tmp_path / "gone"])
    assert gs.resolve_git_shell("bash") is None


def test_localappdata_portable_git_wins_over_system(tmp_path):
    portable = tmp_path / "local" / "QAIModelBuilder" / "git" / "bin" / "bash.exe"
    system = tmp_path / "pf" / "Git" / "bin" / "bash.exe"
    _pe(portable, 0x8664)
    _pe(system, 0x8664)
    assert gs.resolve_git_shell("bash") == str(portable)


def test_portable_git_prefers_arch_matching_front_end(tmp_path, monkeypatch):
    # PortableGit's tool dirs are put on PATH by _build_exec_env, so either
    # front-end works and the arch-matching one is preferred.
    monkeypatch.setattr(gs, "current_pe_machine", lambda: 0xAA64)
    root = tmp_path / "local" / "QAIModelBuilder" / "git"
    _pe(root / "bin" / "bash.exe", 0x8664)
    arm = root / "usr" / "bin" / "bash.exe"
    _pe(arm, 0xAA64)
    assert gs.resolve_git_shell("bash") == str(arm)


def test_system_git_never_uses_usr_bin_even_if_arch_matches(tmp_path, monkeypatch):
    # usr\bin\bash.exe starts with the inherited PATH and cannot find ls/sed/git;
    # only the bin\ wrapper sets up /usr/bin + /mingw64/bin (verified on Git 2.55).
    monkeypatch.setattr(gs, "current_pe_machine", lambda: 0xAA64)
    root = tmp_path / "pf" / "Git"
    wrapper = root / "bin" / "bash.exe"
    _pe(wrapper, 0x8664)  # x64 Git on an ARM64 process: arch differs
    _pe(root / "usr" / "bin" / "bash.exe", 0xAA64)
    assert gs.resolve_git_shell("bash") == str(wrapper)


def test_system_git_with_only_usr_bin_is_not_usable(tmp_path):
    _pe(tmp_path / "pf" / "Git" / "usr" / "bin" / "bash.exe", 0x8664)
    assert gs.resolve_git_shell("bash") is None
    assert gs.git_bash_available() is False


def test_falls_back_to_first_when_no_arch_match(tmp_path):
    root = tmp_path / "local" / "QAIModelBuilder" / "git"
    first = root / "bin" / "bash.exe"
    _pe(first, 0x014C)
    _pe(root / "usr" / "bin" / "bash.exe", 0x014C)
    assert gs.resolve_git_shell("bash") == str(first)


def test_sh_and_bash_resolve_independently(tmp_path):
    _pe(tmp_path / "pf" / "Git" / "bin" / "sh.exe", 0x8664)
    assert gs.resolve_git_shell("sh") is not None
    assert gs.resolve_git_shell("bash") is None
    assert gs.git_bash_available() is True


def test_negative_result_is_cached_then_expires(tmp_path, monkeypatch):
    assert gs.resolve_git_shell("bash") is None
    exe = tmp_path / "pf" / "Git" / "bin" / "bash.exe"
    _pe(exe, 0x8664)
    # still inside the negative TTL -> cached miss
    assert gs.resolve_git_shell("bash") is None
    gs.clear_cache()
    assert gs.resolve_git_shell("bash") == str(exe)

    # TTL expiry without clear_cache()
    gs.clear_cache()
    exe.unlink()
    assert gs.resolve_git_shell("bash") is None
    _pe(exe, 0x8664)
    monkeypatch.setattr(gs.time, "monotonic", lambda: 1e12)
    assert gs.resolve_git_shell("bash") == str(exe)


def test_positive_result_revalidated_when_file_deleted(tmp_path):
    exe = tmp_path / "pf" / "Git" / "bin" / "bash.exe"
    _pe(exe, 0x8664)
    assert gs.resolve_git_shell("bash") == str(exe)
    exe.unlink()
    assert gs.resolve_git_shell("bash") is None


def test_pe_machine_reads_header_and_rejects_garbage(tmp_path):
    good = tmp_path / "a.exe"
    _pe(good, 0xAA64)
    assert gs.pe_machine(good) == 0xAA64
    bad = tmp_path / "b.exe"
    bad.write_bytes(b"not a pe")
    assert gs.pe_machine(bad) is None
    assert gs.pe_machine(tmp_path / "missing.exe") is None
