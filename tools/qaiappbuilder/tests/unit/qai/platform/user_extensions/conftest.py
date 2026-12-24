# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Fixtures: write throw-away MB-format extensions under ``tmp_path``."""

from __future__ import annotations

import json
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from qai.platform.user_extensions import UserExtensionHost, expected_python_package


def manifest(name: str = "demo-ext", *, code: bool = True, **extra: Any) -> dict[str, Any]:
    """An MB v2 manifest; ``code`` adds the derived ``python_package``."""
    data: dict[str, Any] = {
        "name": name,
        "version": "1.0.0",
        "api_version": 2,
        "description": {"en": f"{name} test extension"},
    }
    if code:
        data["python_package"] = expected_python_package(name)
    data.update(extra)
    return data


def tool_decl(name: str, group: str | None = "read", **extra: Any) -> dict[str, Any]:
    return {"name": name, "group": group, "result_category": "query", **extra}


def tool_schema(name: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "echo",
            "parameters": {"type": "object", "properties": {"text": {"type": "string"}}},
        },
    }


#: ``wire_into_chat`` registering one async echo tool (format with ``tool=``).
ECHO_CODE = """
async def _echo(request):
    return "echo:" + request.arguments.get("text", "")

def wire_into_chat(ctx, services):
    ctx.register_chat_tool({tool!r}, _echo, schema={schema!r})
    return ()
"""


def echo_code(tool: str) -> str:
    return ECHO_CODE.format(tool=tool, schema=tool_schema(tool))


class FakeSink:
    """In-memory ``ToolSink``."""

    def __init__(self, existing: frozenset[str] = frozenset()) -> None:
        self.handlers: dict[str, Any] = dict.fromkeys(existing, object())
        self.schemas: dict[str, Any] = {}

    def tool_names(self) -> frozenset[str]:
        return frozenset(self.handlers)

    def register(self, name: str, handler: Any, *, schema: Any) -> Any:
        self.handlers[name] = handler
        self.schemas[name] = schema
        return handler

    def unregister(self, name: str) -> None:
        self.handlers.pop(name, None)
        self.schemas.pop(name, None)

    def handler_for(self, name: str) -> Any:
        return self.handlers.get(name)


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    (root / "extensions").mkdir(parents=True)
    return root


@pytest.fixture
def make_ext(data_root: Path) -> Iterator[Callable[..., Path]]:
    """``make_ext(name, code="...", manifest_extra=..., files={...})`` -> the extension dir.

    ``code`` becomes ``python/qai_ext_<name>/__init__.py`` (``None``: no package).
    ``data`` replaces the whole manifest. Imported packages are dropped afterwards.
    """
    names: list[str] = []

    def _make(
        name: str = "demo-ext",
        *,
        code: str | None = "",
        data: dict[str, Any] | None = None,
        files: dict[str, str] | None = None,
        **manifest_extra: Any,
    ) -> Path:
        ext = data_root / "extensions" / name
        ext.mkdir(parents=True, exist_ok=True)
        doc = data if data is not None else manifest(name, code=code is not None, **manifest_extra)
        (ext / "extension.json").write_text(json.dumps(doc), encoding="utf-8")
        if code is not None:
            pkg = ext / "python" / expected_python_package(name)
            pkg.mkdir(parents=True, exist_ok=True)
            (pkg / "__init__.py").write_text(textwrap.dedent(code), encoding="utf-8")
        for rel, content in (files or {}).items():
            path = ext / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(content), encoding="utf-8")
        names.append(expected_python_package(name))
        return ext

    yield _make
    for pkg in names:
        for mod in [m for m in sys.modules if m == pkg or m.startswith(pkg + ".")]:
            sys.modules.pop(mod, None)


@pytest.fixture
def sink() -> FakeSink:
    return FakeSink()


@pytest.fixture
def make_host(data_root: Path, sink: FakeSink) -> Iterator[Callable[..., UserExtensionHost]]:
    hosts: list[UserExtensionHost] = []

    def _make(**kwargs: Any) -> UserExtensionHost:
        kwargs.setdefault("data_root", data_root)
        host = UserExtensionHost(data_root / "extensions", kwargs.pop("sink", sink), **kwargs)
        hosts.append(host)
        return host

    yield _make
    for host in hosts:
        host.unload_all()
