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


def test_wheel_flow_still_confirms_the_path_and_name_first() -> None:
    body = _body()
    wheel = body[body.index("## Installing a local `.whl`"):body.index("## Installing a prebuilt program")]
    assert "1. **Confirm with the user** (use the `question` tool) before installing anything:" in wheel
    assert "never skip this" in wheel
    assert "Never turn it on without asking" in wheel


def test_exe_flow_confirms_once_then_stops_asking() -> None:
    body = _body()
    exe = body[body.index("## Installing a prebuilt program"):body.index("## Other actions")]
    assert "confirm once" in exe
    assert "in ONE question" in exe
    assert "do **not** ask again" in exe
    assert "Never turn it on without asking" in exe


def test_skill_has_a_recipe_for_exe_packages_that_does_not_run_their_setup() -> None:
    body = _body()
    assert "Installing a prebuilt program" in body
    assert 'action="add"' in body and 'transport="stdio"' in body
    assert "system_info" in body  # pick the x64 / arm64 program for this machine
    # the package's own installer edits PATH, the user profile and other clients' configs
    assert "Do NOT run the program's own setup" in body
    assert "configure" in body and "harness" in body
    # without that setup a bare `serve` finds no data: the recipe must say how to point it at the package's files
    assert "serve --help" in body and "--database" in body
    # it must be proven to work: data checked before, connected-with-tools after
    assert "doctor --database" in body
    assert "connected, with its tools listed" in body


def test_tool_description_still_asks_before_installing_and_before_the_switch() -> None:
    desc = MCP_MANAGE_TOOL_SCHEMA["function"]["description"]
    assert "before install_wheel" in desc
    assert "before set_global_enabled" in desc


def test_main_agent_prompt_covers_exe_packages_and_forbids_their_own_setup() -> None:
    assert ".exe" in TOOL_USE_PHILOSOPHY_GUIDANCE
    assert "configure" in TOOL_USE_PHILOSOPHY_GUIDANCE


def test_skill_bundle_with_a_wheel_is_installed_as_mcp_not_dismissed_as_a_skill_package() -> None:
    body = _body()
    section = body.split("(a \"skill bundle\")", 1)[1].split("## Other actions", 1)[0]
    assert "does not mean" in section and "*.whl" in section
    assert "install_wheel" in section
    assert "install-skill" in section


def test_skill_forbids_installing_helper_packages_to_read_docs() -> None:
    section = _body().split("(a \"skill bundle\")", 1)[1]
    assert "Do not install helper packages" in section and "pip install" in section


def test_skill_points_at_inspect_package_and_documents_the_cleanup_on_remove() -> None:
    body = _body()
    assert 'action="inspect_package"' in body
    assert "inspect_package" in MCP_MANAGE_TOOL_SCHEMA["function"]["parameters"]["properties"]["action"]["enum"]
    assert "taken out of the shared environment" in body
    assert "never its dependencies" in body and "still requires it" in body
    assert "overwrites nothing" in body
