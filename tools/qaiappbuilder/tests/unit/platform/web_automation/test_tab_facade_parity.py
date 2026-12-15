# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``tab`` inside ``code`` and the ``op`` actions must stay in step.

A model that has seen ``tab.click`` work assumes ``tab.select`` works too; the
reverse (an ``op`` that ``tab`` lacks, or a ``tab`` helper advertised as an
``op``) sends it to a name that does not exist. These tests pin:

* every ``op`` that can run in the page has a same-named ``tab`` method;
* the ones that cannot (navigation, screenshots, ...) say so, pointing at ``op``;
* ``tab``-only helpers are NOT ops, and the tool description lists both sets;
* the new ``tab`` methods really work in a real page (headless Chromium).
"""

from __future__ import annotations

import asyncio
import inspect
import re

import pytest
from playwright.async_api import async_playwright

from qai.ai_coding.infrastructure.tools.errors import ToolError
from qai.ai_coding.infrastructure.tools.handlers import browser as browser_handler
from qai.ai_coding.infrastructure.tools.handlers._shared import TOOL_SCHEMAS
from qai.platform.web_automation.facade import (
    CODE_ONLY_TAB_METHODS,
    OP_ONLY_METHODS,
    TAB_CODE_METHODS,
    run_wrapper,
)
from qai.platform.web_automation.guard import is_playwright_available

_HANDLER_SRC = inspect.getsource(browser_handler._dispatch_op)
#: Every ``if op == "<name>"`` branch of ``_dispatch_op`` (the source of truth).
_OPS = tuple(re.findall(r'if op == "(\w+)"', _HANDLER_SRC))


def _tool_text() -> str:
    schema = TOOL_SCHEMAS["browser"]["function"]
    return (
        schema["description"]
        + schema["parameters"]["properties"]["code"]["description"]
        + (schema["parameters"]["properties"]["op"]["description"])
    )


def test_valid_ops_list_matches_the_dispatch_table() -> None:
    assert _OPS, "could not read the op table from the handler"
    assert set(browser_handler._VALID_OPS) == set(_OPS)


def test_every_op_is_either_a_tab_method_or_declared_op_only() -> None:
    for op in _OPS:
        assert op in TAB_CODE_METHODS or op in OP_ONLY_METHODS, (
            f"op {op!r} is neither a tab method nor declared op-only"
        )


def test_op_only_names_are_real_ops_and_not_on_tab() -> None:
    for name in OP_ONLY_METHODS:
        assert name in _OPS
        assert name not in TAB_CODE_METHODS


def test_tab_only_helpers_are_not_ops() -> None:
    for name in CODE_ONLY_TAB_METHODS:
        assert name in TAB_CODE_METHODS
        assert name not in _OPS, f"{name!r} is a tab helper; do not also make it an op"


def test_tool_description_lists_both_sets() -> None:
    text = _tool_text()
    for name in TAB_CODE_METHODS:
        assert name in text, f"tab.{name} missing from the browser tool description"
    for op in _OPS:
        assert op in text, f"op {op!r} missing from the browser tool description"


def test_unknown_op_error_lists_valid_ops() -> None:
    with pytest.raises(ToolError) as exc:
        asyncio.run(browser_handler._dispatch_op(object(), "queryAll", {}, None))
    msg = str(exc.value)
    assert "unknown op 'queryAll'" in msg
    assert "select" in msg and "click" in msg  # the valid list
    assert "code" in msg  # tab-only helper -> pointed at ``code``


# ── real page ──────────────────────────────────────────────────────────────

_PAGE = """
<select id=lvl><option value=easy>Easy</option><option value=hard>Hard</option></select>
<button id=b onclick="document.title='clicked'">Go</button>
<input id=i>
<ul><li class=c>one</li><li class=c>two</li></ul>
<div id=late></div>
<script>
setTimeout(() => {
  document.getElementById('late').innerHTML = '<b id=x>hi</b>';
}, 150);
</script>
"""


@pytest.fixture
async def page(monkeypatch):
    if not is_playwright_available():
        pytest.skip("playwright not installed")
    pw = await async_playwright().start()
    try:
        try:
            browser = await pw.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001
            # ``test_browsers_path`` leaves PLAYWRIGHT_BROWSERS_PATH pointing at an
            # empty temp dir; retry with the host's default browser location.
            monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
            await pw.stop()
            pw = await async_playwright().start()
            browser = await pw.chromium.launch(headless=True)
    except Exception as exc:  # noqa: BLE001 - no browser binary on this host
        await pw.stop()
        pytest.skip(f"chromium unavailable: {exc}")
    pg = await browser.new_page()
    await pg.set_content(_PAGE)
    yield pg
    await browser.close()
    await pw.stop()


async def _run(pg, code: str):
    return await pg.evaluate(run_wrapper(code))


@pytest.mark.asyncio
async def test_select_press_scroll_and_extract_work_in_code(page) -> None:
    r = await _run(
        page,
        """
        const picked = tab.select('#lvl', 'hard');
        tab.fill('#i', 'abc'); tab.press('Enter', '#i');
        tab.scroll(0, 10); tab.scroll_into_view('#b');
        return { picked, level: document.getElementById('lvl').value,
                 extract: tab.extract('#b'), q: tab.queryAll('.c').map(x => x.text) };
        """,
    )
    assert r["value"] == {"picked": ["hard"], "level": "hard", "extract": "Go", "q": ["one", "two"]}


@pytest.mark.asyncio
async def test_select_by_label_and_bad_option(page) -> None:
    ok = await _run(page, "return tab.select('#lvl', 'Hard')")
    assert ok["value"] == ["hard"]
    with pytest.raises(Exception, match="no option matches"):
        await _run(page, "tab.select('#lvl', 'nope')")
    with pytest.raises(Exception, match="not a <select>"):
        await _run(page, "tab.select('#b', 'x')")


@pytest.mark.asyncio
async def test_wait_for_selector_sees_late_element_and_times_out(page) -> None:
    ok = await _run(page, "await tab.wait_for_selector('#x'); return tab.text('#x')")
    assert ok["value"] == "hi"
    with pytest.raises(Exception, match="timed out"):
        await _run(page, "await tab.wait_for_selector('#never', 'visible', 0.2)")


@pytest.mark.asyncio
async def test_wait_for_url_and_load_state(page) -> None:
    r = await _run(
        page,
        "await tab.wait_for_load_state('load'); return await tab.wait_for_url('*')",
    )
    assert isinstance(r["value"], str)


@pytest.mark.asyncio
async def test_unknown_tab_member_error_says_what_to_do(page) -> None:
    with pytest.raises(Exception) as exc:
        await _run(page, "tab.querySelectorAll('.c')")
    assert "tab.querySelectorAll does not exist" in str(exc.value)
    assert "tab.queryAll" in str(exc.value)  # the specific hint
    with pytest.raises(Exception) as exc2:
        await _run(page, "tab.aria_snapshot()")
    assert "op='aria_snapshot'" in str(exc2.value)
    with pytest.raises(Exception) as exc3:
        await _run(page, "tab.somethingElse()")
    assert "tab has only:" in str(exc3.value)


@pytest.mark.asyncio
async def test_existing_tab_methods_still_work(page) -> None:
    r = await _run(
        page,
        "tab.click('#b'); const o = tab.observe();"
        " return { t: tab.title(), n: o.length, q: tab.query('#b') }",
    )
    assert r["value"]["t"] == "clicked"
    assert r["value"]["n"] >= 3
    assert r["value"]["q"] == "Go"
