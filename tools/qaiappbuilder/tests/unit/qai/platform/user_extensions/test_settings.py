# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""User-editable settings: manifest ``settings[]``, the card, update rules, ``ctx.settings``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from qai.platform.user_extensions import (
    ExtensionSecrets,
    ExtensionStateStore,
    ManifestError,
    SettingsValidationError,
    module_name_for,
    parse_manifest,
    settings_view,
    update_settings,
)

from .conftest import FakeSecretStore, manifest

SETTINGS = [
    {"key": "endpoint", "type": "text", "label": "Endpoint", "default": "https://a"},
    {"key": "token", "type": "secret", "label": {"en": "Token", "zh-CN": "令牌"}, "required": True},
    {"key": "limit", "type": "number", "label": "Limit", "min": 1, "max": 10, "default": 3},
    {"key": "region", "type": "select", "label": "Region", "options": ["us", "eu"]},
    {"key": "verbose", "type": "bool", "label": "Verbose", "default": False},
]


def _m(settings=SETTINGS):
    return parse_manifest(manifest(settings=settings), root=Path("/x/demo-ext"))


@pytest.fixture
def env(tmp_path: Path):
    store = FakeSecretStore()
    return (
        ExtensionStateStore(tmp_path / "extensions.json"),
        ExtensionSecrets(store, "demo-ext"),
        store,
    )


# -- manifest ------------------------------------------------------------------


def test_settings_parsed() -> None:
    by_key = {s.key: s for s in _m().settings}
    assert by_key["token"].label == "Token" and by_key["token"].required
    assert by_key["limit"].min == 1 and by_key["limit"].default == 3
    assert by_key["region"].options == ("us", "eu")


@pytest.mark.parametrize(
    ("setting", "match"),
    [
        ({"key": "Bad", "type": "text", "label": "x"}, "key"),
        ({"key": "a", "type": "color", "label": "x"}, "type"),
        ({"key": "a", "type": "text"}, "label"),
        ({"key": "a", "type": "select", "label": "x"}, "options"),
        ({"key": "a", "type": "select", "label": "x", "options": ["u", "u"]}, "distinct"),
        (
            {"key": "a", "type": "text", "label": "x", "options": ["u"]},
            "only valid for type 'select'",
        ),
        ({"key": "a", "type": "text", "label": "x", "min": 1}, "only valid for type 'number'"),
        ({"key": "a", "type": "secret", "label": "x", "default": "s"}, "not allowed for a secret"),
        ({"key": "a", "type": "number", "label": "x", "max": 2, "default": 5}, "must be <= 2"),
        ({"key": "a", "type": "bool", "label": "x", "default": "yes"}, "true or false"),
        ({"key": "a", "type": "text", "label": "x", "hint": "?"}, "unknown field"),
    ],
)
def test_bad_settings(setting: dict[str, Any], match: str) -> None:
    with pytest.raises(ManifestError, match=match):
        _m([setting])


def test_duplicate_key() -> None:
    with pytest.raises(ManifestError, match="declared twice"):
        _m([{"key": "a", "type": "text", "label": "x"}, {"key": "a", "type": "bool", "label": "y"}])


# -- card + update ----------------------------------------------------------------


def test_view_never_returns_secret_values(env) -> None:
    state, secrets, _store = env
    secrets.set("token", "s3cret")
    view = {i["key"]: i for i in settings_view(_m(), state, secrets)}
    assert view["token"] == {
        "key": "token",
        "type": "secret",
        "label": "Token",
        "description": "",
        "required": True,
        "labels": {"en": "Token", "zh-CN": "令牌"},
        "is_set": True,
    }
    assert "s3cret" not in repr(view)
    assert view["endpoint"]["value"] == "https://a" and view["endpoint"]["default"] == "https://a"
    assert view["limit"]["min"] == 1 and view["region"]["options"] == ["us", "eu"]


def test_reveal_secret_is_shown_back_but_other_secrets_are_not(env) -> None:
    state, secrets, _store = env
    settings = [
        {"key": "user", "type": "secret", "label": "User", "reveal": True},
        {"key": "pw", "type": "secret", "label": "Password"},
    ]
    secrets.set("user", "svc-account")
    secrets.set("pw", "s3cret")
    view = {i["key"]: i for i in settings_view(_m(settings), state, secrets)}
    assert view["user"]["value"] == "svc-account" and view["user"]["reveal"] is True
    assert "value" not in view["pw"] and "reveal" not in view["pw"]
    assert "s3cret" not in repr(view)
    secrets.delete("user")
    again = {i["key"]: i for i in settings_view(_m(settings), state, secrets)}
    assert again["user"]["value"] == "" and again["user"]["is_set"] is False


@pytest.mark.parametrize(
    "setting",
    [
        {"key": "a", "type": "text", "label": "x", "reveal": True},
        {"key": "a", "type": "secret", "label": "x", "reveal": "yes"},
    ],
)
def test_reveal_is_only_for_secrets_and_must_be_a_bool(setting: dict[str, Any]) -> None:
    with pytest.raises(ManifestError, match="reveal"):
        _m([setting])


def test_per_language_label_and_description_reach_the_card(env) -> None:
    state, secrets, _store = env
    settings = [
        {
            "key": "t",
            "type": "number",
            "label": {"en": "Timeout", "zh-CN": "超时"},
            "description": {"en": "Seconds", "zh-CN": "秒数"},
        },
        {"key": "plain", "type": "text", "label": "Plain"},
    ]
    view = {i["key"]: i for i in settings_view(_m(settings), state, secrets)}
    assert view["t"]["label"] == "Timeout" and view["t"]["description"] == "Seconds"
    assert view["t"]["labels"] == {"en": "Timeout", "zh-CN": "超时"}
    assert view["t"]["descriptions"] == {"en": "Seconds", "zh-CN": "秒数"}
    assert "labels" not in view["plain"] and "descriptions" not in view["plain"]


def test_update_stores_plain_values_and_secrets_separately(env) -> None:
    state, secrets, store = env
    update_settings(_m(), state, secrets, {"token": "s3cret", "limit": 7, "region": "eu"})
    assert state.settings("demo-ext") == {"limit": 7, "region": "eu"}
    assert store.get("ext.demo-ext", "token") == "s3cret"
    assert "s3cret" not in state.path.read_text("utf-8")


def test_update_is_partial_and_null_clears(env) -> None:
    state, secrets, _ = env
    update_settings(_m(), state, secrets, {"token": "t", "limit": 7, "region": "eu"})
    update_settings(_m(), state, secrets, {"limit": None})  # token not resent: kept
    assert state.settings("demo-ext") == {"region": "eu"}
    assert secrets.get("token") == "t"


def test_update_is_all_or_nothing_and_reports_every_bad_field(env) -> None:
    state, secrets, _ = env
    with pytest.raises(SettingsValidationError) as exc:
        update_settings(
            _m(),
            state,
            secrets,
            {"limit": 99, "region": "mars", "verbose": "yes", "nope": 1, "endpoint": "ok"},
        )
    assert set(exc.value.errors) == {"limit", "region", "verbose", "nope", "token"}
    assert exc.value.errors["token"] == "is required"
    assert state.settings("demo-ext") == {}  # nothing written


def test_clearing_a_required_secret_is_refused(env) -> None:
    state, secrets, _ = env
    update_settings(_m(), state, secrets, {"token": "t"})
    with pytest.raises(SettingsValidationError, match="token: is required"):
        update_settings(_m(), state, secrets, {"token": None})
    assert secrets.get("token") == "t"


# -- ctx.settings ------------------------------------------------------------------


def test_ctx_settings_are_live_and_exclude_secrets(make_ext, new_host, tmp_path) -> None:
    state = ExtensionStateStore(tmp_path / "s.json")
    code = "SAVED = {}\ndef activate(ctx):\n    SAVED['ctx'] = ctx\n"
    make_ext("demo-ext", code=code, settings=SETTINGS)
    host = new_host(stored_settings=state.settings)
    (status,) = host.load_all()
    assert status.state == "loaded", status.error
    ctx = sys.modules[module_name_for("demo-ext")].SAVED["ctx"]

    assert dict(ctx.settings) == {
        "endpoint": "https://a",
        "limit": 3,
        "region": None,
        "verbose": False,
    }
    state.set_settings("demo-ext", {"limit": 9})
    assert ctx.settings["limit"] == 9  # no reload needed
    with pytest.raises(TypeError):
        ctx.settings["limit"] = 1  # type: ignore[index]
    assert "token" not in ctx.settings


def test_host_manifest_works_for_a_disabled_extension(make_ext, new_host) -> None:
    make_ext("demo-ext", manifest_data=manifest("demo-ext", settings=SETTINGS))
    host = new_host(is_disabled=lambda _n: True)
    host.load_all()
    assert [s.key for s in host.manifest("demo-ext").settings][:2] == ["endpoint", "token"]

class _IndexedStore(FakeSecretStore):
    """A store like the real keyring one: ``exists`` / ``get`` ask the keyring, but
    ``list_keys`` reads a side index that can miss a key the keyring really holds (index file
    lost or cleaned, a key written by an older build)."""

    def __init__(self) -> None:
        super().__init__()
        self.index: dict[str, set[str]] = {}

    def set(self, service: str, key: str, value: str) -> None:
        super().set(service, key, value)
        self.index.setdefault(service, set()).add(key)

    def list_keys(self, service: str) -> list[str]:
        return sorted(self.index.get(service, set()))


@pytest.fixture
def unindexed(tmp_path: Path):
    """``(state, secrets, store)``: ``token`` is in the store but NOT in its index."""
    store = _IndexedStore()
    store.data[("ext.demo-ext", "token")] = "s3cret"  # written behind the index's back
    assert store.list_keys("ext.demo-ext") == []
    return (
        ExtensionStateStore(tmp_path / "extensions.json"),
        ExtensionSecrets(store, "demo-ext"),
        store,
    )


def test_a_saved_secret_is_set_even_when_the_store_index_misses_it(unindexed) -> None:
    # Seen in the Settings dialog of qualcomm-package-manager: the field said "Not set" while
    # "Test connection" said "the saved API key works". The extension reads the key with
    # ``get`` (which asks the store), the dialog used ``list_keys`` (the index).
    state, secrets, _store = unindexed
    assert secrets.get("token") == "s3cret"  # what the extension sees
    view = {i["key"]: i for i in settings_view(_m(), state, secrets)}
    assert view["token"]["is_set"] is True  # what the dialog must say too


def test_a_revealed_secret_is_shown_when_the_index_misses_it(unindexed) -> None:
    state, secrets, store = unindexed
    store.data[("ext.demo-ext", "user")] = "svc-account"
    settings = [{"key": "user", "type": "secret", "label": "User", "reveal": True}]
    view = {i["key"]: i for i in settings_view(_m(settings), state, secrets)}
    assert view["user"]["is_set"] is True and view["user"]["value"] == "svc-account"


def test_a_secret_that_is_not_stored_is_not_set(unindexed) -> None:
    state, secrets, store = unindexed
    del store.data[("ext.demo-ext", "token")]
    view = {i["key"]: i for i in settings_view(_m(), state, secrets)}
    assert view["token"]["is_set"] is False


def test_saving_other_fields_does_not_demand_a_required_secret_again(unindexed) -> None:
    # ``token`` is required and already stored (but not indexed): updating only ``limit`` must
    # not fail with "token is required" because the validation also used the index.
    state, secrets, _store = unindexed
    update_settings(_m(), state, secrets, {"limit": 5})
    assert state.settings("demo-ext")["limit"] == 5


def test_an_unavailable_store_means_nothing_is_set(tmp_path: Path) -> None:
    secrets = ExtensionSecrets(None, "demo-ext")  # no secret store in this host
    state = ExtensionStateStore(tmp_path / "e.json")
    view = {i["key"]: i for i in settings_view(_m(), state, secrets)}
    assert view["token"]["is_set"] is False

def test_with_the_real_keyring_store_a_key_missing_from_the_index_is_still_set(
    tmp_path: Path, monkeypatch
) -> None:
    """The same thing through the real ``KeyringSecretStore`` class (the OS credential store is
    replaced by a dict, so no real keyring is touched): its ``list_keys`` reads a side index file
    that does not exist here, while ``exists`` / ``get`` ask the credential store."""
    import types

    from qai.platform.config.paths import DataPaths
    from qai.platform.persistence.secrets.keyring_backend import KeyringSecretStore

    os_store: dict[tuple[str, str], str] = {}
    errors = types.SimpleNamespace(KeyringError=type("KeyringError", (Exception,), {}))
    fake_keyring = types.SimpleNamespace(
        get_password=lambda s, k: os_store.get((s, k)),
        set_password=lambda s, k, v: os_store.__setitem__((s, k), v),
        delete_password=lambda s, k: os_store.pop((s, k)),
        errors=errors,
    )
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)

    store = KeyringSecretStore(data_paths=DataPaths(tmp_path / "data"))
    os_store[("ext.demo-ext", "token")] = "s3cret"  # in the credential store, never indexed
    assert store.list_keys("ext.demo-ext") == []  # what the dialog used to ask
    assert store.exists("ext.demo-ext", "token") is True  # what the extension effectively asks

    secrets = ExtensionSecrets(store, "demo-ext")
    state = ExtensionStateStore(tmp_path / "e.json")
    view = {i["key"]: i for i in settings_view(_m(), state, secrets)}
    assert view["token"]["is_set"] is True
