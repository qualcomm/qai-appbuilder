# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Text shown to the user in the dialogs, in the user's interface language.

The English sentence of a message is its key: code raises ``CaseError("Draft not found.")``
and ``catalog.py`` holds its translations. A sentence without an entry is shown in English,
so a missing translation never breaks anything (a test keeps the catalog complete).

Text that goes to the model stays English, and what the Case service itself says
(``Internal Error``, a server message) is never translated. The dialogs send the UI
language with every request (``lang``); anything rendered for them uses it.
"""

from __future__ import annotations

from typing import Any

from .catalog import CATALOG

EN, ZH_CN, ZH_TW = "en", "zh-CN", "zh-TW"
_TRADITIONAL = ("zh-tw", "zh-hk", "zh-mo", "zh-hant")


def pick(locale: Any) -> str:
    """Map a UI locale (``en``, ``zh-CN``, ``zh-TW`` ...) to a catalog language."""
    text = str(locale or "").strip().lower().replace("_", "-")
    if text.startswith(_TRADITIONAL):
        return ZH_TW
    if text.startswith("zh"):
        return ZH_CN
    return EN


def render(template: str, locale: Any, params: dict[str, Any]) -> str:
    """``template`` in ``locale`` with its ``{name}`` placeholders filled in.

    A parameter that has a ``render(locale)`` method (a :class:`Msg`, a ``CaseError``) is
    rendered in the same language, so messages nest.
    """
    entry = CATALOG.get(template)
    text = (entry.get(pick(locale)) if entry else None) or template
    if not params:
        return text
    values = {k: v.render(locale) if hasattr(v, "render") else v for k, v in params.items()}
    return text.format(**values)


def t(locale: Any, template: str, **params: Any) -> str:
    return render(template, locale, params)


class Msg:
    """A message rendered later, once the language is known."""

    def __init__(self, template: str, **params: Any) -> None:
        self.template = template
        self.params = params

    def render(self, locale: Any = EN) -> str:
        return render(self.template, locale, self.params)

    def __str__(self) -> str:
        return self.render(EN)


class Lines:
    """Several messages, one per line."""

    def __init__(self, items: list[Any] | None = None) -> None:
        self.items: list[Any] = list(items or [])

    def render(self, locale: Any = EN) -> str:
        return "\n".join(text(item, locale) for item in self.items)

    def __str__(self) -> str:
        return self.render(EN)


def text(value: Any, locale: Any = EN) -> str:
    """Render a ``str``, :class:`Msg`, :class:`Lines` or ``CaseError`` for ``locale``."""
    return value.render(locale) if hasattr(value, "render") else str(value)
