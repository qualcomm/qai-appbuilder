# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Slash commands an extension declares: manifest ``ui.commands``, listing, owner rule."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from qai.platform.user_extensions import (
    RESERVED_COMMAND_NAMES,
    ActionResult,
    ManifestError,
    parse_manifest,
    run_action,
)

from .conftest import manifest

CODE = """
from qai.ext import ActionResult

SEEN = []

def activate(ctx):
    def hello(call):
        SEEN.append(call)
        return ActionResult(message="hi " + call.arg, open_panel="guide")
    ctx.register_action("hello", hello)
"""


def ui(commands: Any = None, **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "label": "Demo",
        "actions": [
            {"id": "hello", "label": "Hello"},
            {"id": "save", "label": "Save", "in_settings": True},
        ],
    }
    if commands is not None:
        data["commands"] = commands
    data.update(extra)
    return data


def cmd(
    name: str = "demo", action: str = "hello", description: Any = "Say hello"
) -> dict[str, Any]:
    return {"name": name, "action": action, "description": description}


def _parse(commands: Any):
    return parse_manifest(manifest(ui=ui(commands), entry="main.py"), root=Path("/x/demo-ext"))


# ---- the manifest ---------------------------------------------------------------------------


def test_a_command_is_parsed_with_per_language_descriptions() -> None:
    m = _parse([cmd(description={"en": "Say hello", "zh-CN": "\u6253\u62db\u547c"})])
    assert m.ui is not None
    (c,) = m.ui.commands
    assert (c.name, c.action, c.description) == ("demo", "hello", "Say hello")
    assert c.descriptions == {"en": "Say hello", "zh-CN": "\u6253\u62db\u547c"}


def test_commands_are_optional() -> None:
    m = parse_manifest(manifest(ui=ui(), entry="main.py"), root=Path("/x/demo-ext"))
    assert m.ui is not None and m.ui.commands == ()


@pytest.mark.parametrize(
    ("commands", "match"),
    [
        ({}, "must be an array"),
        ([cmd(name="Demo")], "must match"),
        ([cmd(name="1demo")], "must match"),
        ([cmd(name="a b")], "must match"),
        ([cmd(name="x" * 25)], "must match"),
        ([cmd(name="")], "must match"),
        ([cmd(action="nope")], "not a declared ui.actions"),
        ([cmd(action="save")], "settings action"),
        ([cmd(), cmd()], "declared twice"),
        ([{"name": "demo", "action": "hello"}], "'description'"),
        ([{"name": "demo", "description": "d"}], "'action'"),
        ([{**cmd(), "extra": 1}], "extra"),
        ([cmd(name=f"c{i}") for i in range(9)], "at most 8"),
    ],
)
def test_a_bad_command_is_refused(commands: Any, match: str) -> None:
    with pytest.raises(ManifestError, match=match):
        _parse(commands)


def _sub(name: Any = "go", description: Any = "Go") -> dict[str, Any]:
    return {"name": name, "description": description}


@pytest.mark.parametrize(
    ("subs", "match"),
    [
        ({}, "must be an array"),
        ([_sub(name="Go")], "must match"),
        ([_sub(name="a b")], "must match"),
        ([_sub(name="-x")], "must match"),
        ([_sub(name="x" * 25)], "must match"),
        ([_sub(), _sub()], "declared twice"),
        ([{"name": "go"}], "'description'"),
        ([{**_sub(), "action": "hello"}], "action"),
        ([_sub(name=f"s{i}") for i in range(13)], "at most 12"),
    ],
)
def test_a_bad_subcommand_is_refused(subs: Any, match: str) -> None:
    with pytest.raises(ManifestError, match=match):
        _parse([{**cmd(), "subcommands": subs}])


def test_a_subcommand_may_start_with_a_digit_and_is_optional() -> None:
    m = _parse([{**cmd(), "subcommands": [_sub(name="2fa")]}, cmd(name="other")])
    assert m.ui is not None
    assert [s.name for s in m.ui.commands[0].subcommands] == ["2fa"]
    assert m.ui.commands[1].subcommands == ()


@pytest.mark.parametrize("name", sorted(RESERVED_COMMAND_NAMES))
def test_a_built_in_command_name_cannot_be_declared(name: str) -> None:
    with pytest.raises(ManifestError, match="built-in chat command"):
        _parse([cmd(name=name)])


_CHAT_COMMANDS_TS = (
    Path(__file__).resolve().parents[5]
    / "frontend"
    / "src"
    / "composables"
    / "chat"
    / "useChatCommands.ts"
)


def test_every_command_the_chat_box_handles_is_reserved() -> None:
    """Read the names from the chat box's own source, so a new built-in command that is not
    added to the reserved list makes this fail instead of being silently shadowable."""
    source = _CHAT_COMMANDS_TS.read_text(encoding="utf-8")
    handled = set(re.findall(r'case "/([a-z]+)":', source))
    aliases_block = source.split("const TOP_LEVEL_ALIASES", 1)[1].split("};", 1)[0]
    aliases = set(re.findall(r"^\s*([a-z]+):\s*\"[a-z]+\"", aliases_block, re.MULTILINE))
    assert {"help", "new", "model", "cc", "oc"} <= handled  # the extraction found real data
    assert {"h", "n", "ms", "rn", "del"} <= aliases
    missing = sorted((handled | aliases | {"u", "s"}) - RESERVED_COMMAND_NAMES)
    assert missing == [], f"built-in chat commands an extension could take: {missing}"


def test_channel_only_commands_are_reserved_too() -> None:
    assert {"grant", "cc", "oc"} <= RESERVED_COMMAND_NAMES


# ---- what the host lists --------------------------------------------------------------------


def _ext(make_ext, name: str, commands: list[dict[str, Any]], *, code: str = CODE) -> None:
    make_ext(name, manifest_data=manifest(name, entry="main.py", ui=ui(commands)), code=code)


def test_a_loaded_extension_lists_its_commands(make_ext, new_host) -> None:
    _ext(make_ext, "demo-ext", [cmd(description={"en": "Say hello", "zh-CN": "x"})])
    host = new_host()
    host.load_all()
    (entry,) = host.ui_entries()
    assert entry["commands"] == [
        {
            "name": "demo",
            "action": "hello",
            "description": "Say hello",
            "descriptions": {"en": "Say hello", "zh-CN": "x"},
            "subcommands": [],
        }
    ]


def test_subcommands_are_listed_in_order_with_per_language_descriptions(
    make_ext, new_host
) -> None:
    subs = [
        {"name": "settings", "description": {"en": "Open settings", "zh-CN": "打开设置"}},
        {"name": "help", "description": "Usage"},
    ]
    _ext(make_ext, "demo-ext", [{**cmd(), "subcommands": subs}])
    host = new_host()
    host.load_all()
    (c,) = host.ui_entries()[0]["commands"]
    assert [s["name"] for s in c["subcommands"]] == ["settings", "help"]
    assert c["subcommands"][0] == {
        "name": "settings",
        "description": "Open settings",
        "descriptions": {"en": "Open settings", "zh-CN": "打开设置"},
    }
    assert c["subcommands"][1]["descriptions"] == {}


def _command_only_ext(make_ext, flag: Any = True) -> None:
    data = ui([cmd()])
    data["actions"][0]["command_only"] = flag
    make_ext("demo-ext", manifest_data=manifest("demo-ext", entry="main.py", ui=data), code=CODE)


def test_a_command_only_action_runs_from_the_command_but_has_no_toolbar_button(
    make_ext, new_host
) -> None:
    _command_only_ext(make_ext)
    host = new_host()
    host.load_all()
    (entry,) = host.ui_entries()
    assert entry["actions"] == []  # no button in the extension's toolbar
    assert [c["name"] for c in entry["commands"]] == ["demo"]  # the command still works
    assert host.settings_actions("demo-ext") == []  # and it is not a settings button either
    decl, handler = host.action_handler("demo-ext", "hello")
    assert asyncio.run(run_action(decl, handler, {}, arg="x")).message == "hi x"


def test_an_action_without_the_flag_keeps_its_toolbar_button(make_ext, new_host) -> None:
    _command_only_ext(make_ext, flag=False)
    host = new_host()
    host.load_all()
    assert [a["id"] for a in host.ui_entries()[0]["actions"]] == ["hello"]


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"command_only": "yes"}, "must be true or false"),
        ({"command_only": True, "in_settings": True}, "cannot be combined"),
        (
            {
                "command_only": True,
                "fields": [{"key": "k", "type": "text", "label": "K"}],
            },
            "cannot be combined",
        ),
    ],
)
def test_command_only_is_validated(patch: dict[str, Any], match: str) -> None:
    data = ui()
    data["actions"][0].update(patch)
    with pytest.raises(ManifestError, match=match):
        parse_manifest(manifest(ui=data, entry="main.py"), root=Path("/x/demo-ext"))


def test_a_command_without_a_handler_is_not_listed(make_ext, new_host) -> None:
    _ext(make_ext, "demo-ext", [cmd()], code="def activate(ctx):\n    pass\n")
    host = new_host()
    host.load_all()
    (entry,) = host.ui_entries()
    assert entry["commands"] == []


def test_a_disabled_or_unloaded_extension_has_no_commands(make_ext, new_host) -> None:
    _ext(make_ext, "demo-ext", [cmd()])
    host = new_host()
    host.load_all()
    assert host.ui_entries()[0]["commands"]
    host.unload("demo-ext")
    assert host.ui_entries() == []
    host.reload("demo-ext")
    assert host.ui_entries()[0]["commands"]


def test_a_failed_extension_has_no_commands(make_ext, new_host) -> None:
    _ext(make_ext, "demo-ext", [cmd()], code="raise RuntimeError('boom')\n")
    host = new_host()
    (status,) = host.load_all()
    assert status.state == "failed" and host.ui_entries() == []


# ---- the same name in two extensions --------------------------------------------------------


def _by_ext(host) -> dict[str, list[str]]:
    return {e["name"]: [c["name"] for c in e["commands"]] for e in host.ui_entries()}


def test_the_extension_name_that_sorts_first_keeps_a_shared_command(make_ext, new_host) -> None:
    # created in the "wrong" order on purpose: the order of creation must not matter
    _ext(make_ext, "zeta-ext", [cmd()])
    _ext(make_ext, "alpha-ext", [cmd()])
    host = new_host()
    host.load_all()
    assert _by_ext(host) == {"alpha-ext": ["demo"], "zeta-ext": []}


def test_the_loser_keeps_loading_and_is_told_why(make_ext, new_host) -> None:
    _ext(make_ext, "alpha-ext", [cmd()])
    _ext(make_ext, "zeta-ext", [cmd(), cmd(name="other")])
    host = new_host()
    host.load_all()
    host.ui_entries()
    status = {s.name: s for s in host.statuses}
    assert status["zeta-ext"].state == "loaded"
    (warning,) = [w for w in status["zeta-ext"].warnings if w.startswith("slash command")]
    assert "/demo" in warning and "'alpha-ext'" in warning and "/alpha-ext:demo" in warning
    assert not [w for w in status["alpha-ext"].warnings if w.startswith("slash command")]
    # its other command is not affected
    assert _by_ext(host)["zeta-ext"] == ["other"]


def test_asking_twice_does_not_pile_up_warnings(make_ext, new_host) -> None:
    _ext(make_ext, "alpha-ext", [cmd()])
    _ext(make_ext, "zeta-ext", [cmd()])
    host = new_host()
    host.load_all()
    for _ in range(3):
        host.ui_entries()
    zeta = next(s for s in host.statuses if s.name == "zeta-ext")
    assert len([w for w in zeta.warnings if w.startswith("slash command")]) == 1


def test_when_the_owner_goes_away_the_next_one_gets_the_command(make_ext, new_host) -> None:
    _ext(make_ext, "alpha-ext", [cmd()])
    _ext(make_ext, "zeta-ext", [cmd()])
    host = new_host()
    host.load_all()
    assert _by_ext(host) == {"alpha-ext": ["demo"], "zeta-ext": []}
    host.unload("alpha-ext")
    assert _by_ext(host) == {"zeta-ext": ["demo"]}
    zeta = next(s for s in host.statuses if s.name == "zeta-ext")
    assert not [w for w in zeta.warnings if w.startswith("slash command")]  # no longer a loser
    host.reload("alpha-ext")
    assert _by_ext(host) == {"alpha-ext": ["demo"], "zeta-ext": []}


def test_an_extension_that_cannot_run_a_command_does_not_take_it(make_ext, new_host) -> None:
    # alpha declares /demo but never registers the handler: it must not shadow zeta's
    _ext(make_ext, "alpha-ext", [cmd()], code="def activate(ctx):\n    pass\n")
    _ext(make_ext, "zeta-ext", [cmd()])
    host = new_host()
    host.load_all()
    assert _by_ext(host) == {"alpha-ext": [], "zeta-ext": ["demo"]}


# ---- running ---------------------------------------------------------------------------------


def test_the_text_after_the_command_reaches_the_action_and_a_panel_can_be_asked_for(
    make_ext, new_host
) -> None:
    _ext(make_ext, "demo-ext", [cmd()])
    host = new_host()
    host.load_all()
    decl, handler = host.action_handler("demo-ext", "hello")
    result = asyncio.run(run_action(decl, handler, {}, arg="  world  ", lang="en"))
    assert result == ActionResult(message="hi world", open_panel="guide")


def test_a_button_has_no_arg(make_ext, new_host) -> None:
    _ext(make_ext, "demo-ext", [cmd()])
    host = new_host()
    host.load_all()
    decl, handler = host.action_handler("demo-ext", "hello")
    result = asyncio.run(run_action(decl, handler, {}))
    assert result.message == "hi " and result.open_panel == "guide"


# ---- tools that open a panel are listed for the chat front end -------------------------------

PANEL_TOOL_CODE = """
def activate(ctx):
    ctx.register_tool("demo_echo", lambda call: "ok", description="echo")
"""


def test_the_listing_names_the_tools_that_open_a_panel(make_ext, new_host) -> None:
    make_ext(
        "demo-ext",
        manifest_data=manifest(
            "demo-ext",
            entry="main.py",
            ui=ui(),
            tools=[
                {
                    "name": "demo_echo",
                    "group": "edit",
                    "opens_panel": "submit",
                    "opens_panel_key": "draft_id",
                },
                {"name": "demo_other", "group": "read"},
            ],
        ),
        code=PANEL_TOOL_CODE,
    )
    host = new_host()
    host.load_all()
    (entry,) = host.ui_entries()
    assert entry["tool_panels"] == [{"tool": "demo_echo", "panel": "submit", "key": "draft_id"}]


def test_an_extension_without_such_a_tool_lists_none(make_ext, new_host) -> None:
    _ext(make_ext, "demo-ext", [cmd()])
    host = new_host()
    host.load_all()
    (entry,) = host.ui_entries()
    assert entry["tool_panels"] == []
