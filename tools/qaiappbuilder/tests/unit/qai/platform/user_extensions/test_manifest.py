# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``extension.json``: MB v2 manifest + ``x_appbuilder``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from qai.platform.user_extensions import ManifestError, parse_manifest

from .conftest import manifest, tool_decl

pytestmark = pytest.mark.unit

ROOT = Path("/x/demo-ext")


def _parse(**extra: Any):
    return parse_manifest(manifest(**extra), root=ROOT)


def test_minimal() -> None:
    m = parse_manifest(manifest(code=False), root=ROOT)
    assert (m.name, m.version, m.api_version, m.description) == (
        "demo-ext",
        "1.0.0",
        2,
        "demo-ext test extension",
    )
    assert m.python_package is None and m.frontend is None
    assert m.skills_dir == "skills" and m.tools == () and m.settings == ()


def test_full() -> None:
    m = _parse(
        display_name={"en": "Demo", "zh-CN": "演示"},
        frontend="frontend/index.js",
        skills=[{"dir": "skills/s1", "editions": ["internal"], "default_mode": "both"}],
        requires={"python": ["packaging>=20"]},
        contributes={
            "tools": [tool_decl("demo_echo", None)],
            "settings_schema": {
                "fields": [
                    {"key": "url", "type": "string", "label": {"en": "URL"}, "default": "x"},
                    {"key": "token", "type": "secret", "label": {"en": "Token"}},
                    {
                        "key": "mode",
                        "type": "select",
                        "label": {"en": "Mode"},
                        "options": [{"value": "a", "label": {"en": "A"}}],
                    },
                ]
            },
        },
        x_appbuilder={
            "prompts": [{"when": "always", "text": "hi"}],
            "tools": {"demo_echo": {"opens_panel": "main"}},
            "settings": {"token": {"reveal": True}},
            "ui": {"icon": "🔧", "actions": [{"id": "go", "label": {"en": "Go"}, "in_settings": True}]},
            "dynamic_mcp_servers": True,
        },
    )
    assert m.python_package == "qai_ext_demo_ext"
    assert m.label == "Demo" and m.display_name["zh-CN"] == "演示"
    assert (m.frontend_dir, m.frontend_file) == ("frontend", "index.js")
    assert m.skills[0].skill_id == "s1" and m.skills[0].default_mode == "both"
    assert m.requires_python == ("packaging>=20",)
    tool = m.tool("demo_echo")
    assert tool is not None and tool.group is None and tool.opens_panel == "main"
    assert [s.key for s in m.settings] == ["url", "token", "mode"]
    token = m.setting("token")
    assert token is not None and token.reveal
    assert m.prompts[0].text == "hi" and m.dynamic_mcp_servers
    assert m.ui is not None and m.ui.action("go") is not None


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"manifest_version": 1}, "not supported any more"),
        ({"entry": "main.py"}, "python_package"),
        ({"tools": []}, "contributes.tools"),
        ({"ui": {}}, "x_appbuilder.ui"),
        ({"bogus": 1}, "bogus"),
        ({"api_version": 1}, "api_version"),
        ({"version": "1.0"}, "version"),
        ({"description": "plain"}, "description"),
        ({"description": {"zh-CN": "x"}}, "en"),
        ({"python_package": "qai_ext_other"}, "qai_ext_demo_ext"),
        ({"frontend": "web/index.js"}, "frontend/index.js"),
        ({"contributes": {"tools": [{"name": "a_b", "result_category": "query"}]}}, "group"),
        ({"contributes": {"tools": [tool_decl("a__b")]}}, "a__b"),
        ({"contributes": {"tools": [tool_decl("a_b", result_category="nope")]}}, "result_category"),
        ({"contributes": {"tools": [tool_decl("a_b", foo=1)]}}, "foo"),
        ({"x_appbuilder": {"typo": 1}}, "typo"),
        ({"x_appbuilder": {"tools": {"ghost": {"opens_panel": "p"}}}}, "ghost"),
        ({"skills": [{"dir": "other/s1", "editions": ["internal"]}]}, "skills_dir"),
    ],
)
def test_rejected(extra: dict[str, Any], match: str) -> None:
    with pytest.raises(ManifestError, match=match):
        _parse(**extra)


def test_name_must_match_directory() -> None:
    with pytest.raises(ManifestError, match="directory"):
        parse_manifest(manifest(), root=Path("/x/other-dir"))


def test_unimplemented_mb_keys_are_accepted() -> None:
    m = _parse(contributes={"modes": [], "static": [], "cli": []}, platforms=None)
    assert m.tools == ()
