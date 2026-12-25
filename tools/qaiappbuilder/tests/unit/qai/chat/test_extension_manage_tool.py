# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The ``extension_manage`` tool: arguments, stage/commit/discard flow, wiring, install-extension skill."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters.extension_manage_tool import (
    EXTENSION_MANAGE_TOOL_SCHEMA,
    ExtensionManageToolHandler,
)
from qai.chat.application.use_cases.tool_advertise import SUB_AGENT_EXCLUDED_TOOLS, TOOL_ORDER
from qai.platform.skills.discovery import SkillDiscovery
from qai.platform.user_extensions import InstallError

_ROOT = Path(__file__).resolve().parents[4]

_SUMMARY: dict[str, Any] = {
    "token": "tok123",
    "name": "demo",
    "version": "1.0",
    "description": "d",
    "runs_code": True,
    "runs_frontend_code": False,
    "requires_python": [],
    "tools": [{"name": "t1"}],
    "skills": [],
    "mcp_servers": [],
    "settings": [],
    "replaces": False,
    "files": 3,
    "bytes": 2048,
    "warnings": [],
}


class FakeManager:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.synced = 0
        self.fail: Exception | None = None

    def _maybe_fail(self) -> None:
        if self.fail:
            raise self.fail

    def stage_folder(self, p: Path) -> dict[str, Any]:
        self.calls.append(("folder", p))
        self._maybe_fail()
        return dict(_SUMMARY)

    def stage_zip(self, p: Path) -> dict[str, Any]:
        self.calls.append(("zip", p))
        self._maybe_fail()
        return dict(_SUMMARY)

    def install(self, token: str, *, replace: bool = False) -> Any:
        self.calls.append(("install", (token, replace)))
        self._maybe_fail()
        return SimpleNamespace(
            name="demo", version="1.0", state="loaded", error="", tools=("t1",),
            skills=(), mcp_servers=(), warnings=(),
        )

    def set_enabled(self, name: str, enabled: bool) -> Any:
        self.calls.append(("enable" if enabled else "disable", name))
        self._maybe_fail()
        return SimpleNamespace(name=name, state="loaded" if enabled else "disabled", error="")

    def unload(self, name: str) -> bool:
        self.calls.append(("unload", name))
        return True

    def remove(self, name: str, *, purge_data: bool = False) -> None:
        self.calls.append(("remove", (name, purge_data)))
        self._maybe_fail()

    @property
    def host(self) -> Any:
        return SimpleNamespace(is_builtin=lambda n: n == "system-info")

    @property
    def statuses(self) -> tuple[Any, ...]:
        return (
            SimpleNamespace(name="demo", version="1.0", state="loaded", builtin=False, error=""),
            SimpleNamespace(name="system-info", version="2", state="disabled", builtin=True, error=""),
        )

    def discard_staged(self, token: str) -> bool:
        self.calls.append(("discard", token))
        return token == "tok123"

    async def sync_runtime(self) -> None:
        self.synced += 1


def _run(mgr: FakeManager | None, **args: Any) -> str:
    h = ExtensionManageToolHandler(manager_provider=lambda: mgr)
    return asyncio.run(h.execute(SimpleNamespace(arguments=args)))


def test_bad_action_and_missing_manager() -> None:
    assert "'action' must be" in _run(FakeManager(), action="nope")
    assert "not available" in _run(None, action="stage", source="x")


@pytest.mark.parametrize("bad", [None, "", "  ", 5])
def test_stage_needs_source(bad: Any) -> None:
    m = FakeManager()
    assert "needs 'source'" in _run(m, action="stage", source=bad) and m.calls == []


def test_stage_folder_and_zip_dispatch(tmp_path: Path) -> None:
    d = tmp_path / "ext"
    d.mkdir()
    z = tmp_path / "ext.zip"
    z.write_bytes(b"x")
    m = FakeManager()
    out = _run(m, action="stage", source=f' "{d}" ')
    assert "token=tok123" in out and "NOT installed yet" in out and "BACKEND PYTHON" in out
    _run(m, action="stage", source=str(z))
    assert [c[0] for c in m.calls] == ["folder", "zip"]


def test_stage_missing_path_reports_error(tmp_path: Path) -> None:
    out = _run(FakeManager(), action="stage", source=str(tmp_path / "nope"))
    assert "FAILED" in out and "does not exist" in out


def test_commit_flow_and_sync() -> None:
    m = FakeManager()
    out = _run(m, action="commit", token=" tok123 ", replace=True)
    assert ("install", ("tok123", True)) in m.calls and m.synced == 1
    assert "Installed extension 'demo'" in out and "NEXT" in out


def test_commit_validates_args() -> None:
    m = FakeManager()
    assert "needs 'token'" in _run(m, action="commit")
    assert "'replace' must be" in _run(m, action="commit", token="t", replace="yes")
    assert m.calls == []


def test_commit_defaults_to_no_replace() -> None:
    m = FakeManager()
    _run(m, action="commit", token="t")
    assert m.calls == [("install", ("t", False))]


def test_discard() -> None:
    m = FakeManager()
    assert "Discarded" in _run(m, action="discard", token="tok123")
    assert "No such" in _run(m, action="discard", token="zzz")


def test_errors_become_text_with_exists_hint() -> None:
    m = FakeManager()
    m.fail = InstallError("extensions.exists", "already there")
    out = _run(m, action="commit", token="t")
    assert "extensions.exists" in out and "replace=true" in out
    m.fail = RuntimeError("boom")
    assert "failed unexpectedly" in _run(m, action="commit", token="t")


def test_schema() -> None:
    fn = EXTENSION_MANAGE_TOOL_SCHEMA["function"]
    assert fn["name"] == "extension_manage" and fn["parameters"]["required"] == ["action"]
    assert set(fn["parameters"]["properties"]) == {"action", "source", "token", "name", "replace", "purge_data"}


def test_main_agent_only_ordered_and_registered() -> None:
    assert "extension_manage" in SUB_AGENT_EXCLUDED_TOOLS and "extension_manage" in TOOL_ORDER
    src = (_ROOT / "apps/api/_chat_di.py").read_text(encoding="utf-8")
    assert re.search(r'tools\.register\(\s*"extension_manage"', src)


def test_skill_is_discovered_and_teaches_two_steps() -> None:
    skills = _ROOT / "skills"
    s = SkillDiscovery(skills).find("install-extension")
    assert s is not None and s.description
    body = (skills / "install-extension" / "SKILL.md").read_text(encoding="utf-8")
    for needle in ("stage", "commit", "discard", "question", "NEXT turn", "replace=true"):
        assert needle in body, needle


def test_list_shows_builtin_flag() -> None:
    out = _run(FakeManager(), action="list")
    assert "demo v1.0" in out and "user-added" in out and "built-in" in out


@pytest.mark.parametrize("action", ["enable", "disable", "remove"])
def test_name_actions_need_a_name(action: str) -> None:
    m = FakeManager()
    assert "needs 'name'" in _run(m, action=action, name="  ") and m.calls == []


def test_enable_and_disable_sync_runtime() -> None:
    m = FakeManager()
    assert "Enabled" in _run(m, action="enable", name="demo")
    assert "Disabled" in _run(m, action="disable", name="demo")
    assert m.calls == [("enable", "demo"), ("disable", "demo")] and m.synced == 2


def test_remove_user_extension_keeps_data_by_default() -> None:
    m = FakeManager()
    out = _run(m, action="remove", name="demo")
    assert ("remove", ("demo", False)) in m.calls and m.synced == 1 and "kept" in out
    assert [c[0] for c in m.calls][:2] == ["unload", "remove"]  # stop MCP before deleting
    assert "deleted" in _run(m, action="remove", name="demo", purge_data=True)


def test_remove_refuses_builtin_before_touching_anything() -> None:
    m = FakeManager()
    out = _run(m, action="remove", name="system-info")
    assert "REFUSED" in out and m.calls == [] and m.synced == 0


def test_remove_validates_purge_flag() -> None:
    m = FakeManager()
    assert "'purge_data' must be" in _run(m, action="remove", name="demo", purge_data="yes")
    assert m.calls == []
