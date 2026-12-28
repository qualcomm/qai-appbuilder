# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""A model id or a manifest path must never reach outside its own folder."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from qai.app_builder.adapters.app_model_repository import SqliteAppModelRepository
from qai.app_builder.domain.manifest_paths import anchor_manifest_path
from qai.app_builder.domain.value_objects import AppModelId
from qai.app_builder.infrastructure.app_import_adapter import (
    FileSystemAppImportAdapter,
    _validate_pack_dir,
)
from qai.app_builder.infrastructure.pack_file_cleanup import FileSystemPackFileCleanup
from qai.app_builder.infrastructure.sticky_load_resolver import _anchor_all
from qai.app_builder.infrastructure.weights_presence import FileSystemWeightsPresence
from qai.platform.errors import PersistenceError

UNSAFE = ["../outside.bin", "models/../../outside.bin", "C:/x.bin", r"\\host\share\x.bin", "/x.bin"]


@pytest.mark.parametrize("value", [".", "..", "...", "model.", "model\n", "..\n"])
def test_model_id_cannot_name_a_parent_folder(value):
    with pytest.raises(ValueError):
        AppModelId(value=value)


@pytest.mark.parametrize("value", ["real-esrgan-x4plus", "yolov8.det", "a_b"])
def test_ordinary_model_ids_stay_valid(value):
    assert AppModelId(value=value).value == value


@pytest.mark.parametrize("value", [*UNSAFE, "..", ".", ""])
def test_unsafe_manifest_paths_are_not_anchored(value, tmp_path):
    assert anchor_manifest_path(value, tmp_path) is None


@pytest.mark.parametrize("value", ["models/m/encoder.bin", "models/melotts-zh/", "encoder.bin"])
def test_manifest_paths_below_the_root_are_anchored(value, tmp_path):
    assert anchor_manifest_path(value, tmp_path).is_relative_to(tmp_path)


def test_a_stored_bad_id_does_not_break_the_list():
    rows = [(value, "t", "", 1, 0, "[]", "[]", 1, "1.0.0") for value in ("..", "good", "legacy.")]

    class Cursor:
        async def fetchall(self):
            return rows

        async def close(self):
            pass

    class Connection:
        async def execute(self, *args):
            return Cursor()

    @asynccontextmanager
    async def connection():
        yield Connection()

    repo = SqliteAppModelRepository(db=SimpleNamespace(connection=connection), clock=None)
    assert [m.id.value for m in asyncio.run(repo.list_all())] == ["good"]


def _pack(tmp_path, install_path):
    source = tmp_path / "source" / "app_pack"
    (source / "weights").mkdir(parents=True)
    (source / "weights" / "victim.bin").write_bytes(b"new")
    manifest = {"id": "m", "assets": {"installPath": install_path}}
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return source


@pytest.mark.parametrize("escape", ["relative", "absolute"])
def test_import_refuses_a_pack_that_writes_outside(escape, tmp_path):
    victim = tmp_path / "victim.bin"
    victim.write_bytes(b"keep")
    install_path = "../victim.bin" if escape == "relative" else victim.as_posix()
    source = _pack(tmp_path, install_path)
    packs, weights = tmp_path / "packs", tmp_path / "weights"
    adapter = FileSystemAppImportAdapter(
        db=None,
        app_models=None,
        clock=None,
        ids=None,
        user_pack_root=packs,
        user_weights_root=weights,
    )
    item = SimpleNamespace(model_id=AppModelId(value="m"), source=str(source))
    with pytest.raises(PersistenceError):
        adapter._install_pack(item, version="1.0.0")
    assert victim.read_bytes() == b"keep"
    assert not (packs / "m").exists()
    assert any("installPath" in error for error in _validate_pack_dir(source, {}))


def test_delete_and_probe_ignore_paths_outside_the_root(tmp_path):
    victim = tmp_path / "victim.bin"
    victim.write_bytes(b"keep")
    packs, weights = tmp_path / "packs", tmp_path / "weights"
    pack = packs / "m"
    pack.mkdir(parents=True)
    weights.mkdir()
    manifest = {
        "assets": {"installPath": "../victim.bin"},
        "variants": [{"id": "v", "assets": {"installPath": victim.as_posix()}}],
    }
    (pack / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    presence = FileSystemWeightsPresence(
        pack_root=packs, repo_root=weights, user_pack_root=packs, user_weights_root=weights
    )
    assert not presence.install_path_present("../victim.bin")
    assert not presence.install_path_present(victim.as_posix())

    cleanup = FileSystemPackFileCleanup(user_pack_root=packs, user_weights_root=weights)
    cleanup.delete_pack_files("m")
    assert victim.read_bytes() == b"keep"
    assert not pack.exists()


@pytest.mark.parametrize("value", UNSAFE)
def test_worker_load_is_refused_for_an_unsafe_path(value, tmp_path):
    assert _anchor_all("m", value, (), tmp_path, tmp_path) is None
    assert _anchor_all("m", "", (value,), tmp_path, tmp_path) is None
