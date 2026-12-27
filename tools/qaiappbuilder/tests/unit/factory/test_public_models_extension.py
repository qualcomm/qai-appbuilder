# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Built-in ``public-models``: the catalog, package downloads and routes, with no network."""

from __future__ import annotations

import io
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qai.platform.user_extensions import UserExtensionHost

ROOT = Path(__file__).resolve().parents[3]
EXT = ROOT / "factory" / "extensions" / "public-models"
sys.path.insert(0, str(EXT / "python"))

from qai_ext_public_models import catalog, net  # noqa: E402
from qai_ext_public_models.errors import ModelHubError  # noqa: E402
from qai_ext_public_models.routes import build_router  # noqa: E402
from qai_ext_public_models.service import Service, unpack  # noqa: E402
from qai_ext_public_models.tasks import TaskStore  # noqa: E402

CHIP = "qualcomm-snapdragon-x-elite"
DLC = "net-qnn_dlc-float.zip"
BIN = "net-qnn_context_binary-float-qualcomm_qcs8275.zip"


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, data in members.items():
            bundle.writestr(name, data)
    return buffer.getvalue()


def _bucket() -> dict[str, bytes]:
    base = net.BASE
    asset = {"precision": "PRECISION_FLOAT", "tool_versions": {"qairt": "2.51.0.1"}}
    manifest = {
        "version": "0.70.0",
        "platform_url": base + "releases/v0.70.0/platform.json",
        "models": [
            {
                "id": "net",
                "display_name": "Net-50",
                "use_case": "MODEL_USE_CASE_IMAGE_CLASSIFICATION",
                "supported_runtimes": ["RUNTIME_QNN_DLC"],
                "manifest_urls": {"release_assets": base + "models/net/assets.json"},
            },
            {"id": "llm", "display_name": "Alpha LLM", "manifest_urls": {}},
        ],
    }
    assets = {
        "assets": [
            {**asset, "runtime": "RUNTIME_QNN_DLC", "download_url": base + "models/net/" + DLC},
            {
                **asset,
                "runtime": "RUNTIME_QNN_CONTEXT_BINARY",
                "chipset": "qualcomm-qcs8275",
                "download_url": base + "models/net/" + BIN,
            },
        ]
    }
    return {
        base + "releases/latest/manifest.json": json.dumps(manifest).encode(),
        base + "releases/v0.70.0/platform.json": json.dumps(
            {"chipsets": [{"name": "qualcomm-qcs8275", "marketing_name": "IQ-8275"}]}
        ).encode(),
        base + "models/net/assets.json": json.dumps(assets).encode(),
        base + "models/net/" + DLC: _zip({"net-qnn_dlc-float/net.dlc": b"d" * 64}),
    }


@pytest.fixture
def bucket(monkeypatch):
    files = _bucket()

    def fake(url, proxy=None):
        net.check_url(url)
        if url not in files:
            raise ModelHubError("not_found", "Not found in the AI Hub bucket.", 404)
        response = io.BytesIO(files[url])
        response.headers = {"Content-Length": str(len(files[url]))}
        return response

    monkeypatch.setattr(net, "open_url", fake)
    return files


@pytest.fixture
def svc(tmp_path, bucket):
    ctx = SimpleNamespace(
        host_settings=dict,
        logger=SimpleNamespace(warning=lambda *a: None),
        model_workspace=lambda: tmp_path / "ws",
    )
    service = Service(ctx, tmp_path / "data")
    yield service
    service.close()


def _wait(svc, task_id):
    for _ in range(200):
        task = svc.task(task_id)
        if task["state"] in ("done", "failed", "canceled"):
            return task
        time.sleep(0.02)
    raise AssertionError("the download did not finish")


class Sink:
    def __init__(self):
        self.tools = {}

    def tool_names(self):
        return frozenset(self.tools)

    def register(self, name, handler, *, schema):
        self.tools[name] = (handler, schema)

    def unregister(self, name):
        self.tools.pop(name, None)

    def handler_for(self, name):
        return self.tools.get(name, (None,))[0]


def test_the_real_host_loads_the_extension_with_its_tools(tmp_path, monkeypatch):
    scan, builtin = tmp_path / "scan", tmp_path / "builtin"
    scan.mkdir()
    shutil.copytree(EXT, builtin / "public-models", ignore=shutil.ignore_patterns("__pycache__"))
    # the host refuses a package that is already imported: hide the copy this module uses
    for key in [k for k in sys.modules if k.split(".")[0] == "qai_ext_public_models"]:
        monkeypatch.delitem(sys.modules, key)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(EXT / "python")])
    before = set(sys.modules)
    sink = Sink()
    host = UserExtensionHost(scan, sink, data_root=tmp_path, builtin_root=builtin)
    host.load_all()
    try:
        status = host.status("public-models")
        assert (status.state, status.error, list(status.warnings)) == ("loaded", "", [])
        assert set(status.tools) == {"public_models_query", "public_models_download"}
        for name, (_handler, schema) in sink.tools.items():
            assert schema["function"]["name"] == name
    finally:
        host.unload_all()
        for key in set(sys.modules) - before:
            if key.split(".")[0] == "qai_ext_public_models":
                sys.modules.pop(key, None)


def test_only_the_public_bucket_is_accepted():
    assert net.check_url(net.BASE + "a.zip")
    for url in ("http://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/a",
                "https://example.com/a.zip", net.BASE + "../other/a.zip", None):
        with pytest.raises(ModelHubError):
            net.check_url(url)


def test_chipset_of_this_computer():
    name = "Snapdragon(R) X Elite - X1E80100 - Qualcomm(R) Oryon(TM) CPU"
    assert catalog.chipset_of(name, 12) == CHIP
    assert catalog.chipset_of("Snapdragon(R) X Plus - X1P42100", 8).endswith("x-plus-8-core")
    assert catalog.chipset_of("Snapdragon X2 Elite", 18) == "qualcomm-snapdragon-x2-elite"
    assert catalog.chipset_of("Intel(R) Core(TM) i7", 8) == ""


def test_models_are_searched_and_packages_filtered_by_chip(svc):
    found = svc.models(q="net_50")
    assert [m["id"] for m in found["items"]] == ["net"]
    assert found["release"] == "0.70.0"
    assert [m["available"] for m in svc.models()["items"]] == [True, False]
    mine = svc.packages("net", CHIP)["items"]
    assert [p["file"] for p in mine] == [DLC]
    every = svc.packages("net")["items"]
    assert [p["chipset_name"] for p in every] == ["", "IQ-8275"]
    assert svc.packages("llm")["items"] == []


def test_the_last_manifest_is_used_offline(svc, bucket):
    svc.models()
    bucket.clear()

    def offline(url, proxy=None):
        raise ModelHubError("upstream_unavailable", "offline", 502)

    net.open_url = offline  # restored by the bucket fixture's monkeypatch
    assert svc.models(refresh=True)["release"] == "0.70.0"


def test_releases_are_listed_newest_first(svc, bucket):
    assert svc.releases() == {"items": [], "selected": ""}  # the version list is unreachable
    names = {"0.9.0": [], "0.69.0": [], "0.70.0": [], "0.71.0rc1": []}
    bucket[net.VERSIONS_URL] = json.dumps({"releases": names}).encode()
    assert svc.releases()["items"] == ["0.70.0", "0.69.0"]


def test_download_unpacks_into_its_own_folder_and_is_reused(svc, tmp_path, bucket):
    task = _wait(svc, svc.download("net", DLC)["id"])
    assert task["state"] == "done", task
    folder = tmp_path / "ws" / "models" / "net" / "hub" / "v0.70.0" / "net-qnn_dlc-float"
    assert task["files"] == [(folder / "net.dlc").as_posix()]
    assert [p.name for p in folder.parent.iterdir()] == [folder.name]  # no temporary left
    assert svc.packages("net", CHIP)["items"][0]["files"] == task["files"]
    del bucket[net.BASE + "models/net/" + DLC]
    assert svc.download("net", DLC)["state"] == "done"


def test_a_failed_download_leaves_no_package(svc, tmp_path):
    task = _wait(svc, svc.download("net", BIN)["id"])
    assert task["state"] == "failed"
    hub = tmp_path / "ws" / "models" / "net" / "hub" / "v0.70.0"
    assert list(hub.iterdir()) == []


@pytest.mark.parametrize("name", ["../evil.txt", "/evil.txt", "C:/evil.txt", "a\\..\\..\\evil"])
def test_unpack_refuses_paths_outside_the_package(tmp_path, name):
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({name: b"x"}))
    with pytest.raises(ModelHubError):
        unpack(archive, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_routes_list_download_and_clear(svc):
    app = FastAPI()
    app.include_router(build_router(svc), prefix="/api/ext/public-models")
    web = TestClient(app)
    base = "/api/ext/public-models"
    assert web.get(f"{base}/models?q=alpha").json()["total"] == 1
    assert web.get(f"{base}/models/nothing/packages").status_code == 404
    reply = web.post(f"{base}/downloads", json={"model_id": "net", "file": "../x.zip"})
    assert reply.status_code == 404
    task = web.post(f"{base}/downloads", json={"model_id": "net", "file": DLC}).json()
    _wait(svc, task["id"])
    assert web.get(f"{base}/tasks").json()["total"] == 1
    assert web.delete(f"{base}/tasks").json() == {"deleted": 1}


def test_interrupted_downloads_are_failed_after_a_restart(tmp_path):
    store = TaskStore(tmp_path / "tasks.json")
    task = store.create(model_id="net")
    assert TaskStore(tmp_path / "tasks.json").get(task["id"])["state"] == "failed"
