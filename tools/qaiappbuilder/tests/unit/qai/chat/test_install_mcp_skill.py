# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""The shipped ``install-mcp`` skill is discoverable and tells the agent the right things."""

from __future__ import annotations

from pathlib import Path

from qai.chat.adapters.mcp_manage_tool import MCP_MANAGE_TOOL_SCHEMA
from qai.chat.adapters.system_prompt_builder import TOOL_USE_PHILOSOPHY_GUIDANCE
from qai.platform.skills.discovery import SkillDiscovery

_SKILLS_DIR = Path(__file__).resolve().parents[4] / "skills"


def _skill():
    found = SkillDiscovery(_SKILLS_DIR).find("install-mcp")
    assert found is not None, "skills/install-mcp/SKILL.md was not discovered"
    return found


def test_skill_is_discovered_with_usable_metadata() -> None:
    s = _skill()
    assert s.name == "install-mcp"
    assert "mcp" in [t.lower() for t in s.tags]
    # the catalog entry the model matches the user's request against
    assert ".whl" in s.use_for or "wheel" in s.use_for.lower()
    assert s.description


def test_skill_body_teaches_the_safe_flow() -> None:
    # ``skill_path`` is the SKILL.md file itself (relative to the scan root's cwd).
    body = (_SKILLS_DIR / "install-mcp" / "SKILL.md").read_text(encoding="utf-8")
    assert "mcp_manage" in body
    assert 'action="install_wheel"' in body
    # confirm before installing third-party code; never flip the gate silently
    assert "question" in body
    assert "Never turn it on without asking" in body
    # blocked path => stop and ask, do not work around
    assert "FileGuard" in body and "Allow Lists" in body
    # tools of a new server appear next turn
    assert "NEXT turn" in body


def test_main_agent_prompt_mentions_mcp_manage() -> None:
    assert "mcp_manage" in TOOL_USE_PHILOSOPHY_GUIDANCE
    assert "install-mcp" in TOOL_USE_PHILOSOPHY_GUIDANCE
    assert "OFF by default" in TOOL_USE_PHILOSOPHY_GUIDANCE


def _body() -> str:
    return (_SKILLS_DIR / "install-mcp" / "SKILL.md").read_text(encoding="utf-8")


def test_skill_is_found_for_a_prebuilt_program_not_only_a_wheel() -> None:
    s = _skill()
    use_for = s.use_for.lower()
    assert ".exe" in use_for and ".zip" in use_for
    assert "exe" in [t.lower() for t in s.tags]


def test_skill_tells_the_agent_not_to_re_ask_what_the_user_already_said() -> None:
    body = _body()
    assert "Do not ask what the user already told you" in body
    # the old rule made the agent stop and ask for the path and the name
    assert "**Confirm with the user**" not in body
    # ... but the master switch stays the user's decision
    assert "Never turn it on without asking" in body


def test_skill_has_a_recipe_for_exe_packages_that_does_not_run_their_setup() -> None:
    body = _body()
    assert "Installing a prebuilt program" in body
    assert 'action="add"' in body and 'transport="stdio"' in body
    assert "system_info" in body  # pick the x64 / arm64 program for this machine
    # the package's own installer edits PATH, the user profile and other clients' configs
    assert "Do NOT run the package's own setup" in body
    assert "configure" in body and "harness" in body
    # without that setup a bare `serve` finds no data: the recipe must say how to point it at the package's files
    assert "serve --help" in body and "--database" in body


def test_tool_description_only_requires_asking_for_the_master_switch() -> None:
    desc = MCP_MANAGE_TOOL_SCHEMA["function"]["description"]
    assert "before set_global_enabled" in desc
    assert "before install_wheel" not in desc
    assert "already authorized" in desc


def test_main_agent_prompt_says_a_named_file_is_already_authorized() -> None:
    assert ".exe" in TOOL_USE_PHILOSOPHY_GUIDANCE
    assert "already authorized" in TOOL_USE_PHILOSOPHY_GUIDANCE
