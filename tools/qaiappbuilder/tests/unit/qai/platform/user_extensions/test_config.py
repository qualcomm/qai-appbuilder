# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``settings_schema`` values (MB storage + GET/PUT semantics), the form view, the switches."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from qai.platform.user_extensions import (
    ConfigValidationError,
    ExtensionStateStore,
    JsonConfigValues,
    config_get,
    config_put,
    parse_manifest,
    settings_view,
    update_settings,
)

from .conftest import manifest

pytestmark = pytest.mark.unit

_FIELDS = [
    {
        "key": "url",
        "type": "string",
        "label": {"en": "URL"},
        "default": "http://x",
        "required": True,
    },
    {"key": "count", "type": "number", "label": {"en": "N"}, "min": 1, "max": 5},
    {"key": "on", "type": "boolean", "label": {"en": "On"}},
    {
        "key": "mode",
        "type": "select",
        "label": {"en": "Mode"},
        "options": [{"value": "a", "label": {"en": "A"}}, {"value": "b", "label": {"en": "B"}}],
    },
    {"key": "token", "type": "secret", "label": {"en": "Token"}},
    {"key": "shown", "type": "secret", "label": {"en": "Shown"}},
]


class Secrets:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, key: str) -> str:
        return self.data[key]

    def exists(self, key: str) -> bool:
        return key in self.data

    def set(self, key: str, value: str) -> None:
        self.data[key] = value

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


@pytest.fixture
def env(tmp_path: Path) -> tuple[Any, JsonConfigValues, Secrets]:
    m = parse_manifest(
        manifest(
            code=False,
            contributes={"settings_schema": {"fields": _FIELDS}},
            x_appbuilder={"settings": {"shown": {"reveal": True}}},
        ),
        root=Path("/x/demo-ext"),
    )
    return m, JsonConfigValues(tmp_path / "config" / "extensions"), Secrets()


def test_get_defaults(env) -> None:
    m, values, secrets = env
    assert config_get(m, values, secrets) == {
        "values": {"url": "http://x"},
        "secrets_set": {"token": False, "shown": False},
    }


def test_put_and_storage_location(env, tmp_path: Path) -> None:
    m, values, secrets = env
    out = config_put(m, values, secrets, {"count": 3, "on": True, "mode": "b", "token": "t"})
    assert out["values"] == {"url": "http://x", "count": 3, "on": True, "mode": "b"}
    assert out["secrets_set"]["token"] and secrets.data == {"token": "t"}
    stored = json.loads((tmp_path / "config" / "extensions" / "demo-ext.json").read_text("utf-8"))
    assert stored["count"] == 3 and "token" not in stored


def test_put_validates_everything_before_writing(env) -> None:
    m, values, secrets = env
    with pytest.raises(ConfigValidationError) as info:
        config_put(
            m, values, secrets, {"count": 9, "mode": "z", "ghost": 1, "token": "t", "url": None}
        )
    assert set(info.value.errors) == {"count", "mode", "ghost"}
    assert secrets.data == {} and values.read("demo-ext") == {}


def test_null_deletes_secret_and_resets_value(env) -> None:
    m, values, secrets = env
    config_put(m, values, secrets, {"token": "t", "count": 2})
    out = config_put(m, values, secrets, {"token": None, "count": None})
    assert not out["secrets_set"]["token"] and "count" not in out["values"]


def test_omitted_keys_are_unchanged(env) -> None:
    m, values, secrets = env
    config_put(m, values, secrets, {"token": "t", "count": 2})
    out = config_put(m, values, secrets, {"on": False})
    assert out["values"]["count"] == 2 and out["secrets_set"]["token"]


def test_settings_view_and_form_update(env) -> None:
    m, values, secrets = env
    update_settings(m, values, secrets, {"token": "t", "shown": "s"})
    view = {f["key"]: f for f in settings_view(m, values, secrets)}
    assert view["token"]["is_set"] and "value" not in view["token"]
    assert view["shown"]["value"] == "s" and view["url"]["value"] == "http://x"
    update_settings(m, values, secrets, {"token": ""})  # the form's emptied secret field
    assert not secrets.exists("token")


def test_state_store(tmp_path: Path) -> None:
    store = ExtensionStateStore(tmp_path / "extensions.json")
    assert not store.is_disabled("a")
    store.set_disabled("a", True)
    assert ExtensionStateStore(tmp_path / "extensions.json").disabled() == {"a"}
    store.forget("a")
    assert not store.is_disabled("a")
    (tmp_path / "extensions.json").write_text("{bad", encoding="utf-8")
    assert store.disabled() == frozenset()
