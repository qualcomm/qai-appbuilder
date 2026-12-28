# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Built-in ``ai-hub``: naming, the model list, jobs against a fake SDK client, routes."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api._user_extensions_http import AppRouterHost
from qai.platform.user_extensions import ExtensionContext, UserExtensionHost

ROOT = Path(__file__).resolve().parents[3]
EXT = ROOT / "factory" / "extensions" / "ai-hub"
sys.path.insert(0, str(EXT / "python"))

from qai_ext_ai_hub import (  # noqa: E402
    file_dialog,
    library,
    naming,
    routes,
    service as service_module,
    sites,
    tools,
)
from qai_ext_ai_hub.errors import HubError, from_sdk  # noqa: E402
from qai_ext_ai_hub.routes import build_router  # noqa: E402
from qai_ext_ai_hub.tasks import TaskStore  # noqa: E402
from qai_ext_ai_hub.tools import _query  # noqa: E402


class Secrets:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def exists(self, key):
        return key in self.values

    def get(self, key):
        return self.values[key]

    def set(self, key, value):
        self.values[key] = value


class Ctx:
    def __init__(self, root: Path, **settings) -> None:
        self.data_root = root
        self.secrets = Secrets()
        self.settings = {"default_site": "china", "download_dir": str(root / "dl"), **settings}
        self.logger = SimpleNamespace(warning=lambda *a: None)

    def host_settings(self):
        return self.settings

    def secret_store(self):
        return self.secrets


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.delenv("AIHUB_API_TOKEN", raising=False)
    monkeypatch.delenv("AIHUB_CHINA_API_TOKEN", raising=False)
    return Ctx(tmp_path)


@pytest.fixture
def svc(ctx, tmp_path):
    ctx.secrets.values["api_token_china"] = "test-token"
    service = service_module.Service(sites.Settings(ctx), tmp_path / "data", ctx.logger)
    yield service
    service.close()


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
    monkeypatch.delenv("AIHUB_CHINA_API_TOKEN", raising=False)
    scan, builtin = tmp_path / "scan", tmp_path / "builtin"
    scan.mkdir()
    shutil.copytree(EXT, builtin / "ai-hub", ignore=shutil.ignore_patterns("__pycache__"))
    # the host refuses a package that is already imported: hide the copy this module uses
    for key in [k for k in sys.modules if k.split(".")[0] == "qai_ext_ai_hub"]:
        monkeypatch.delitem(sys.modules, key)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(EXT / "python")])
    before = set(sys.modules)
    sink = Sink()
    host = UserExtensionHost(scan, sink, data_root=tmp_path, builtin_root=builtin)
    # with the app's route mounting: it refuses what a bare router accepts
    app = FastAPI()
    host.bind_router_host(AppRouterHost(app, is_available=lambda name: True))
    host.load_all()
    try:
        status = host.status("ai-hub")
        assert (status.state, status.error, list(status.warnings)) == ("loaded", "", [])
        assert set(status.tools) == {
            "aihub_query",
            "aihub_download",
            "aihub_run",
            "modelhub_query",
            "modelhub_download",
        }
        assert host.tools["aihub_run"].declaration.group == "command"
        for name, (_handler, schema) in sink.tools.items():
            assert schema["function"]["name"] == name
        web = TestClient(app)
        assert web.get("/api/ext/ai-hub/host").status_code == 200
        assert web.get("/api/ext/ai-hub/hub/tasks").json()["total"] == 0
        # a missing token comes back as a tool error, not an exception
        request = SimpleNamespace(
            arguments={"what": "devices", "site": "china"},
            tool_name="aihub_query",
            conversation_id="c",
            tab_id="t",
        )
        result = asyncio.run(sink.tools["aihub_query"][0](request))
        if isinstance(result, str):
            result = json.loads(result)
        assert result["ok"] is False and result["error_code"] == "token_missing"
    finally:
        host.unload_all()
        for key in set(sys.modules) - before:
            if key.startswith("qai_ext_ai_hub"):
                sys.modules.pop(key, None)


def test_names_use_hyphen_only_between_model_and_device():
    assert naming.task_name("squeezenet1_1_float", "Snapdragon X Elite CRD") == (
        "squeezenet1_1_float-Snapdragon_X_Elite_CRD"
    )
    assert (
        naming.task_name("yolo v8|a", "Dragonwing IQ-9075 EVK")
        == "yolo_v8_a-Dragonwing_IQ_9075_EVK"
    )
    assert naming.base_name(Path("m/resnet50/model.onnx")) == "resnet50"
    assert naming.base_name(Path("m/squeeze net.onnx.zip")) == "squeeze_net"


def test_migrates_old_token_once(ctx):
    config = ctx.data_root / "config"
    config.mkdir()
    (config / "aihub_config_china.json").write_text(
        json.dumps({"api_token": " old "}), encoding="utf-8"
    )
    sites.migrate_tokens(ctx, ctx.data_root / "ext")
    assert ctx.secrets.values == {"api_token_china": "old"}
    ctx.secrets.values["api_token_china"] = "new"
    sites.migrate_tokens(ctx, ctx.data_root / "ext")
    assert ctx.secrets.values["api_token_china"] == "new"
    del ctx.secrets.values["api_token_china"]  # deleted by the user: stays deleted
    sites.migrate_tokens(ctx, ctx.data_root / "ext")
    assert ctx.secrets.values == {}


def test_environment_token_wins_and_missing_token_is_reported(ctx, monkeypatch):
    settings = sites.Settings(ctx)
    with pytest.raises(HubError) as missing, sites.hub_client(settings, "china"):
        pass
    assert missing.value.code == "token_missing"
    monkeypatch.setenv("AIHUB_CHINA_API_TOKEN", "from-env")
    assert settings.token("china") == "from-env"


def test_sdk_errors_do_not_leak_their_text():
    error = from_sdk(RuntimeError("HTTP 500 body with secret-token"))
    assert error.code == "upstream_unavailable" and "secret" not in error.message
    assert from_sdk(RuntimeError("401 Unauthorized")).code == "auth_failed"
    user_error = type("UserError", (Exception,), {})
    assert from_sdk(user_error("Failed to authenticate.")).code == "auth_failed"


def test_profile_times_are_microseconds():
    report = service_module.profile_report(
        {
            "execution_summary": {"estimated_inference_time": 793, "first_load_time": 1340251},
            "execution_detail": [
                {"compute_unit": "NPU"},
                {"compute_unit": "NPU"},
                {"compute_unit": "CPU"},
            ],
        }
    )
    assert report["inference_ms"] == 0.793
    assert report["first_load_ms"] == 1340.251
    assert report["throughput_fps"] == pytest.approx(1261.0)
    assert report["layers_by_unit"] == {"NPU": 2, "CPU": 1}


# -- model list -----------------------------------------------------------


def _model_pb(model_id, name, producer="", seconds=0):
    return SimpleNamespace(
        model_id=model_id,
        name=name,
        producer_id=producer,
        creation_time=SimpleNamespace(seconds=seconds),
    )


def _compile_pb(job_id, source, device, target):
    detail = SimpleNamespace(
        compile_job_id=job_id,
        model=source,
        device=SimpleNamespace(name=device),
        target_model=SimpleNamespace(model_id=target),
    )
    return SimpleNamespace(WhichOneof=lambda _: "compile_job", compile_job=detail)


class ListClient:
    """Serves the two bulk lists two items at a time."""

    def __init__(self):
        uploaded = _model_pb("m1", "squeezenet1_1_float", seconds=1)
        interim = _model_pb("m2", "job_j1_onnx", "j1", 2)
        result = _model_pb("m3", "job_j1_optimized_dlc", "j1", 3)
        again = _model_pb("m4", "job_j2_optimized_bin", "j2", 4)
        self.models = [uploaded, interim, result, again]
        self.jobs = [
            _compile_pb("j1", uploaded, "Snapdragon X Elite CRD", "m3"),
            _compile_pb("j2", result, "Snapdragon X2 Elite CRD", "m4"),
        ]
        self.calls = 0

    def _api_call(self, call, offset=0, limit=0, creator=None):
        if call.__name__ == "get_auth_user":
            return SimpleNamespace(email="me@example.com")
        # the job list must always be limited to the own jobs
        assert call.__name__ != "get_job_list" or creator == "me@example.com"
        self.calls += 1
        field = "models" if call.__name__ == "get_model_list" else "jobs"
        items = getattr(self, field)
        return SimpleNamespace(
            **{field: items[offset : offset + 2], "total_query_count": len(items)}
        )

    def _make_model(self, pb):
        return SimpleNamespace(
            model_type=SimpleNamespace(name="ONNX" if pb.name.endswith("onnx") else "QNN_DLC")
        )


def test_models_are_joined_to_source_name_and_device():
    client = ListClient()
    rows = library.fetch(client)
    assert client.calls == 3  # two pages of models, one of jobs; no per-model lookups
    by_id = {r["model_id"]: r for r in rows}
    assert [r["model_id"] for r in rows] == ["m4", "m3", "m2", "m1"]
    assert by_id["m1"]["device"] is None and by_id["m1"]["origin"] == "uploaded"
    assert by_id["m3"]["name"] == "squeezenet1_1_float"
    assert by_id["m3"]["device"] == "Snapdragon X Elite CRD" and not by_id["m3"]["intermediate"]
    assert by_id["m2"]["intermediate"]
    assert by_id["m4"]["name"] == "squeezenet1_1_float"  # traced past the earlier result
    assert by_id["m4"]["device"] == "Snapdragon X2 Elite CRD"


def test_bulk_listing_stops_at_the_limit(monkeypatch):
    monkeypatch.setattr(library, "_MAX_ITEMS", 4)
    offsets = []

    def api_call(call, offset, limit):
        offsets.append(offset)
        return SimpleNamespace(jobs=[offset, offset + 1], total_query_count=5_000_000)

    client = SimpleNamespace(_api_call=api_call)
    assert library._pages(client, None, "jobs") == [0, 1, 2, 3]
    assert offsets == [0, 2]


def test_device_row_reads_system_and_htp():
    device = SimpleNamespace(
        name="Dragonwing RB3 Gen 2 Vision Kit",
        os="1.6",
        attributes=["os:qc_linux", "chipset:qualcomm-qcs6490", "chipset:qcs6490", "hexagon:v68"],
    )
    assert service_module._device_row(device) == {
        "name": "Dragonwing RB3 Gen 2 Vision Kit",
        "os": "1.6",
        "system": "Linux",
        "htp": "v68",
        "chipset": "qualcomm-qcs6490",
    }


def test_search_filter_then_page():
    rows = library.fetch(ListClient())
    found = library.query(rows, q="snapdragon-x_elite")
    assert [r["model_id"] for r in found["items"]] == ["m3"]  # intermediate m2 is hidden
    found = library.query(rows, q="x elite", show_intermediate=True)
    assert [r["model_id"] for r in found["items"]] == ["m3", "m2"]
    page = library.query(rows, page=2, page_size=2)
    assert (page["total"], page["pages"], [r["model_id"] for r in page["items"]]) == (3, 2, ["m1"])
    assert library.query(rows, page=9, page_size=2)["page"] == 2
    assert library.query(rows, model_type="ONNX")["total"] == 0


# -- jobs -----------------------------------------------------------------


class Job:
    job_id = "jcompile"
    url = "https://example/jobs/jcompile"

    def get_status(self):
        return SimpleNamespace(finished=True, success=True, code="SUCCESS", message="")

    def get_target_model(self):
        return SimpleNamespace(model_id="mresult", model_type=SimpleNamespace(name="QNN_DLC"))


class JobClient:
    def __init__(self):
        self.uploads: list[str] = []
        self.submitted: list[dict] = []

    def get_devices(self, name=""):
        return [SimpleNamespace(name="Snapdragon X Elite CRD")]

    def upload_model(self, path, name):
        self.uploads.append(name)
        return SimpleNamespace(model_id="mup", name=name)

    def get_model(self, model_id):
        return SimpleNamespace(model_id=model_id, name="uploaded")

    def submit_compile_job(self, **kwargs):
        self.submitted.append(kwargs)
        return Job()

    def get_job(self, job_id):
        return Job()


@pytest.fixture
def client(monkeypatch):
    fake = JobClient()

    @contextmanager
    def hub_client(settings, site):
        yield fake

    monkeypatch.setattr(service_module, "hub_client", hub_client)
    return fake


def _wait(svc, task_id, states):
    deadline = time.monotonic() + 10
    while (task := svc.tasks.get(task_id))["state"] not in states:
        assert time.monotonic() < deadline, task
        time.sleep(0.02)
    return task


def test_compile_names_the_upload_and_returns_the_result_model(svc, client, tmp_path):
    model = tmp_path / "resnet50" / "model.tflite"
    model.parent.mkdir()
    model.write_bytes(b"weights")
    onnx_like = model.with_suffix(".pt")
    model.rename(onnx_like)
    kwargs = {
        "site": None,
        "model": str(onnx_like),
        "device": "Snapdragon X Elite CRD",
        "target_runtime": "qnn_dlc",
    }
    first = svc.submit("compile", **kwargs)
    running = _wait(svc, first["id"], ("running", "failed"))
    assert running["title"] == "resnet50-Snapdragon_X_Elite_CRD"
    assert client.submitted[0]["name"] == running["title"]
    assert client.submitted[0]["options"] == "--target_runtime qnn_dlc"
    done = svc.task(first["id"])
    assert done["output"] == {"model_id": "mresult", "type": "QNN DLC"}
    second = svc.submit("compile", **kwargs)
    _wait(svc, second["id"], ("running", "failed"))
    assert client.uploads == ["resnet50"]  # same content and name: uploaded once


def test_check_token_makes_one_authenticated_request(svc, client):
    seen = []

    def get_models(limit):
        seen.append(limit)

    client.get_models = get_models
    assert svc.check_token("china") == {"site": "china", "ok": True}
    assert seen == [1]


def test_unknown_device_fails_the_task(svc, client):
    task = svc.submit("compile", site=None, model="mabc", device="Nope")
    assert "Nope" in _wait(svc, task["id"], ("failed",))["error"]


def test_tasks_are_searched_paged_and_deleted(svc, tmp_path):
    app = FastAPI()
    app.include_router(build_router(svc), prefix="/api/ext/ai-hub")
    web = TestClient(app)
    for number in range(12):
        svc.tasks.create(
            "profile",
            site="china",
            state="done",
            title=f"net{number}-Snapdragon_X_Elite_CRD",
            input={},
        )
    other = svc.tasks.create("profile", site="global", state="done", title="net1", input={})["id"]
    running = svc.tasks.create("compile", site="china", state="running", title="busy", input={})[
        "id"
    ]
    first = web.get("/api/ext/ai-hub/tasks", params={"site": "china"}).json()
    assert (len(first["items"]), first["total"], first["pages"], first["active"]) == (
        10,
        13,
        2,
        True,
    )
    found = web.get(
        "/api/ext/ai-hub/tasks", params={"site": "china", "q": "net1 ", "page": 9}
    ).json()
    assert (found["total"], found["page"]) == (3, 1)  # net1, net10, net11
    assert (
        web.get("/api/ext/ai-hub/tasks", params={"site": "china", "q": "x elite"}).json()["total"]
        == 12
    )

    for kind, total in (("compile", 1), ("profile", 12), ("download", 0)):
        params = {"site": "china", "kind": kind}
        assert web.get("/api/ext/ai-hub/tasks", params=params).json()["total"] == total

    done = found["items"][0]["id"]
    report = tmp_path / "data" / "reports" / f"{done}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text('{"execution_summary": {}}', encoding="utf-8")
    assert web.get(f"/api/ext/ai-hub/tasks/{done}/report").json() == {"execution_summary": {}}
    assert web.get("/api/ext/ai-hub/tasks/unknown/report").status_code == 404
    assert web.delete(f"/api/ext/ai-hub/tasks/{running}").status_code == 409
    assert web.delete(f"/api/ext/ai-hub/tasks/{done}").json() == {"deleted": 1}
    assert not report.exists()
    assert web.delete(f"/api/ext/ai-hub/tasks/{done}").status_code == 404
    assert web.delete("/api/ext/ai-hub/tasks", params={"site": "china"}).json() == {"deleted": 11}
    assert [t["id"] for t in TaskStore(tmp_path / "data" / "tasks.json").list()] == [running, other]


def test_a_wait_that_runs_out_tells_the_model_to_stop(svc):
    task = svc.tasks.create("profile", site="china", input={})["id"]
    args = {"what": "task", "task_id": task, "wait_seconds": 0}
    assert "third identical call" in _query(svc, args)["next"]
    svc.tasks.update(task, state="done")
    assert "next" not in _query(svc, args)


def test_ended_tasks_are_announced_once(svc):
    app = FastAPI()
    app.include_router(build_router(svc), prefix="/api/ext/ai-hub")
    web = TestClient(app)
    old = svc.tasks.create("profile", site="china", input={})["id"]
    svc.tasks.update(old, state="done", notify=False)  # from before notices existed
    new = svc.tasks.create("profile", site="global", input={})["id"]
    url = "/api/ext/ai-hub/tasks/notices"
    assert web.post(url).json() == {"items": [], "active": True}
    svc.tasks.update(new, state="done")
    first = web.post(url).json()
    assert ([t["id"] for t in first["items"]], first["active"]) == ([new], False)
    assert web.post(url).json()["items"] == []


def test_interrupted_tasks_fail_but_cloud_jobs_are_kept(tmp_path):
    store = TaskStore(tmp_path / "t.json")
    local = store.create("compile")["id"]
    cloud = store.create("profile", cloud_job_id="j1", state="running")["id"]
    reopened = TaskStore(tmp_path / "t.json")
    assert reopened.get(local)["state"] == "failed"
    assert reopened.get(cloud)["state"] == "running"


def test_chat_uploads_are_confined_to_the_download_folder(ctx, svc, tmp_path):
    ctx.model_workspace = lambda: tmp_path / "ws"
    built = tmp_path / "ws" / "yolo" / "a.onnx"  # where Model Builder writes
    assert tools.confine(svc, str(built)) == str(built.resolve())
    assert tools.confine(svc, "mq2abc") == "mq2abc"
    inside = tmp_path / "dl" / "a.onnx"
    assert tools.confine(svc, str(inside)) == str(inside.resolve())
    with pytest.raises(HubError) as refused:
        tools.confine(svc, str(tmp_path / "dl" / ".." / "secret.onnx"))
    assert refused.value.code == "path_not_allowed"


def test_external_data_must_stay_next_to_the_model(tmp_path):
    onnx = pytest.importorskip("onnx")
    tensor = onnx.TensorProto(
        name="w", data_type=1, dims=[1], data_location=onnx.TensorProto.EXTERNAL
    )
    tensor.external_data.add(key="location", value="../w.bin")
    graph = onnx.helper.make_graph([], "g", [], [], initializer=[tensor])
    path = tmp_path / "m.onnx"
    path.write_bytes(onnx.helper.make_model(graph).SerializeToString())
    with pytest.raises(HubError):
        service_module.check_external_data(path)


def test_routes_report_errors_without_a_token(ctx, tmp_path):
    service = service_module.Service(sites.Settings(ctx), tmp_path / "data", ctx.logger)
    app = FastAPI()
    app.include_router(build_router(service), prefix="/api/ext/ai-hub")
    web = TestClient(app)
    host = web.get("/api/ext/ai-hub/host").json()
    assert host["default_site"] == "china" and host["has_token"] == {
        "china": False,
        "global": False,
    }
    assert host["download_dir"] == (tmp_path / "dl").as_posix()
    refused = web.get("/api/ext/ai-hub/models?site=china")
    assert refused.status_code == 401 and refused.json()["code"] == "token_missing"
    assert {"type", "code", "message"} <= set(refused.json())  # what the web client reads
    assert (
        web.post("/api/ext/ai-hub/compile", json={"model": "m1", "device": "d"}).status_code == 401
    )
    assert web.get("/api/ext/ai-hub/tasks").json()["items"] == []
    assert web.get("/api/ext/ai-hub/devices?site=mars").status_code == 400
    service.close()


def test_pick_file_route_offers_the_suffixes_of_the_job(svc, monkeypatch):
    asked = []
    def fake(suffixes, folder):
        asked.append(suffixes)
        return "C:/a.onnx"

    monkeypatch.setattr(routes, "pick_file", fake)
    app = FastAPI()
    app.include_router(build_router(svc), prefix="/api/ext/ai-hub")
    web = TestClient(app)
    for kind in ("compile", "profile", "dataset"):
        reply = web.post("/api/ext/ai-hub/pick-file", json={"kind": kind})
        assert reply.json() == {"path": "C:/a.onnx"}
    assert asked == [
        service_module.COMPILE_SUFFIXES,
        service_module.PROFILE_SUFFIXES,
        service_module.DATASET_SUFFIXES,
    ]
    assert file_dialog.file_filter((".onnx", ".pt")).split("\0")[1] == "*.onnx;*.pt"


def test_pick_folder_route_starts_in_an_existing_folder(svc, tmp_path, monkeypatch):
    asked = []

    def fake(initial):
        asked.append(initial)
        return str(tmp_path)

    monkeypatch.setattr(routes, "pick_folder", fake)
    app = FastAPI()
    app.include_router(build_router(svc), prefix="/api/ext/ai-hub")
    web = TestClient(app)
    reply = web.post("/api/ext/ai-hub/pick-folder", json={"initial": str(tmp_path)})
    assert reply.json() == {"path": tmp_path.as_posix()}
    web.post("/api/ext/ai-hub/pick-folder", json={"initial": str(tmp_path / "missing")})
    assert asked == [str(tmp_path), ""]


def test_download_folder_defaults_to_the_model_workspace(ctx, tmp_path):
    ctx.settings["download_dir"] = None
    settings = sites.Settings(ctx)
    assert settings.download_dir() == Path("C:/WoS_AI")
    ctx.model_workspace = lambda: tmp_path / "ws"
    assert settings.download_dir() == tmp_path / "ws"
    ctx.settings["download_dir"] = str(tmp_path / "mine")
    assert settings.download_dir() == tmp_path / "mine"


def test_context_reports_the_model_workspace(tmp_path):
    manifest = SimpleNamespace(name="ai-hub")
    folder = str(tmp_path)
    context = ExtensionContext(manifest, data_root=tmp_path, model_workspace=lambda: folder)
    assert context.model_workspace() == tmp_path
    assert ExtensionContext(manifest, data_root=tmp_path).model_workspace() is None
