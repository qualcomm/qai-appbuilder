# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""CI-safe tests (no device, model or onnxruntime needed) for the Python layer of:

- per-call timing snapshots (``GetLastTimings``) and ``Benchmark``,
- the ONNX Runtime QNN session logic: strict NPU placement, the EPContext cache key, the retry after a
  layout-transform failure, and the optional thread settings,
- the ``doctor`` environment check.

The native module and onnxruntime are replaced by small fakes; what they return is made up, so these
tests check the logic of the Python layer, not performance.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pytest

import qai_appbuilder.qnncontext as qnncontext
from qai_appbuilder.qnncontext import OnnxRuntimeContext, ProfilingLevel, QNNContext


def _model_file(tmp_path: Path, name: str = "model.bin", content: bytes = b"model") -> str:
    path = tmp_path / name
    path.write_bytes(content)
    return str(path)


# ---------------------------------------------------------------------------
# GetLastTimings / Benchmark on a QNN model (fake native context)
# ---------------------------------------------------------------------------
class FakeNative:
    """Stands in for appbuilder.QNNContext; InferenceTimed() returns what the C++ binding returns."""

    instances = []
    with_timed = True

    def __init__(self, *args):
        self.args = args
        self.calls = 0
        self.fail_next = False
        FakeNative.instances.append(self)

    def getOutputShapes(self, graph_idx=0):
        return [[2, 2]]

    def _native_timings(self, ok=True):
        self.calls += 1
        return {"request_id": 999, "ok": ok, "mode": "in_process", "total_us": 1000 + self.calls,
                "arg_prepare_us": 50, "input_prep_us": 100, "execute_us": 700, "output_post_us": 60,
                "out_wrap_us": 40, "other_us": 50, "native_call_us": 900, "engine_total_us": 860,
                "profile": {"qnn": {"execute_us": 650}, "htp": {"rpc_us": 640, "accel_us": 500}, "read_us": 12}}

    def InferenceTimed(self, input, perf_profile, graph_index, in_type, out_type):
        ok = not self.fail_next
        self.fail_next = False
        return ([np.zeros(4, dtype=np.float32)] if ok else []), self._native_timings(ok)

    def Inference(self, input, perf_profile, graph_index, in_type, out_type):
        return [np.zeros(4, dtype=np.float32)]


@pytest.fixture
def fake_native(monkeypatch):
    FakeNative.instances = []
    monkeypatch.setattr(qnncontext.appbuilder, "QNNContext", FakeNative, raising=False)
    return FakeNative


def test_get_last_timings_is_none_before_the_first_call(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        assert ctx.GetLastTimings() is None


def test_get_last_timings_merges_native_and_python_numbers(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        out = ctx.Inference([np.zeros(4, dtype=np.float32)])
        assert out[0].shape == (2, 2)
        t = ctx.GetLastTimings()
    assert t["request_id"] == 1                      # the context's own counter, not the native one
    assert t["mode"] == "in_process" and t["ok"] is True
    assert t["execute_us"] == 700 and t["total_us"] == 1001
    assert t["wall_us"] >= 0 and t["py_overhead_us"] == max(0, t["wall_us"] - t["total_us"])
    assert t["profile"]["htp"]["accel_us"] == 500


def test_snapshot_is_independent_of_later_calls_and_of_the_caller(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.Inference([np.zeros(4, dtype=np.float32)])
        first = ctx.GetLastTimings()
        first["execute_us"] = -1                      # the caller cannot corrupt the store
        first["profile"]["htp"]["accel_us"] = -1
        assert ctx.GetLastTimings()["execute_us"] == 700
        assert ctx.GetLastTimings()["profile"]["htp"]["accel_us"] == 500
        kept = ctx.GetLastTimings()
        ctx.Inference([np.zeros(4, dtype=np.float32)])
        assert kept["request_id"] == 1               # an earlier snapshot does not change afterwards
        assert ctx.GetLastTimings()["request_id"] == 2


def test_failed_inference_is_reported_not_hidden(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.m_context.fail_next = True
        assert ctx.Inference([np.zeros(4, dtype=np.float32)]) == []
        assert ctx.GetLastTimings()["ok"] is False


def test_older_native_module_still_works_without_a_breakdown(tmp_path, monkeypatch) -> None:
    class OldNative(FakeNative):
        InferenceTimed = None   # a native module built before InferenceTimed existed

    monkeypatch.setattr(qnncontext.appbuilder, "QNNContext", OldNative, raising=False)
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        assert ctx.Inference([np.zeros(4, dtype=np.float32)])[0].shape == (2, 2)
        t = ctx.GetLastTimings()
    assert t["mode"] == "python_wall" and t["wall_us"] >= 0 and "execute_us" not in t


def test_benchmark_reports_cold_start_warmup_and_distribution(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        report = ctx.Benchmark([np.zeros(4, dtype=np.float32)], warmup=3, runs=7)
        assert report["first_call"]["cold"] is True
        assert report["first_call"]["timings"]["request_id"] == 1
        assert len(report["warmup_wall_us"]) == 3
        wall = report["steady_state"]["wall_us"]
        assert wall["n"] == 7 and wall["min"] <= wall["p50"] <= wall["p99"] <= wall["max"]
        assert report["steady_state"]["execute_us"]["mean"] == 700
        assert report["steady_state"]["htp_accel_us"]["mean"] == 500   # profile events are flattened
        assert report["profiling"] is True and report["failed_runs"] == 0
        # The same context again: no longer a cold start.
        assert ctx.Benchmark([np.zeros(4, dtype=np.float32)], warmup=0, runs=1)["first_call"]["cold"] is False


def test_benchmark_gap_and_argument_validation(tmp_path, fake_native, monkeypatch) -> None:
    sleeps = []
    monkeypatch.setattr(qnncontext.time, "sleep", sleeps.append)
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.Benchmark([np.zeros(4, dtype=np.float32)], warmup=1, runs=2, gap_ms=5)
        assert sleeps == [0.005, 0.005]               # between the 3 calls, not after the last
        with pytest.raises(ValueError):
            ctx.Benchmark([np.zeros(4, dtype=np.float32)], runs=0)
        with pytest.raises(ValueError):
            ctx.Benchmark([np.zeros(4, dtype=np.float32)], warmup=-1)
        with pytest.raises(ValueError):
            ctx.Benchmark([np.zeros(4, dtype=np.float32)], gap_ms=-1)


def test_benchmark_counts_failed_runs_out_of_the_statistics(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        calls = {"n": 0}
        real = ctx.Inference

        def flaky(*a, **k):
            calls["n"] += 1
            if calls["n"] == 3:
                ctx.m_context.fail_next = True
            return real(*a, **k)

        ctx.Inference = flaky
        report = ctx.Benchmark([np.zeros(4, dtype=np.float32)], warmup=1, runs=3)
    assert report["failed_runs"] == 1 and report["steady_state"]["wall_us"]["n"] == 2


# ---------------------------------------------------------------------------
# Profiling level per context
# ---------------------------------------------------------------------------
def test_profiling_level_parse() -> None:
    assert ProfilingLevel.Parse(None) == 0
    assert ProfilingLevel.Parse("Basic") == 1 and ProfilingLevel.Parse(" detailed ") == 2
    assert ProfilingLevel.Parse(ProfilingLevel.OFF) == 0
    for bad in ("loud", 3, True, 7):
        with pytest.raises(ValueError):
            ProfilingLevel.Parse(bad)


def test_profiling_applies_while_loading_and_is_restored(tmp_path, fake_native, monkeypatch) -> None:
    levels = []
    seen_at_load = []
    monkeypatch.setattr(qnncontext.appbuilder, "set_profiling_level", levels.append, raising=False)
    monkeypatch.setattr(qnncontext, "g_profiling_level", 0)

    class Recording(FakeNative):
        def __init__(self, *args):
            seen_at_load.append(levels[-1] if levels else None)
            super().__init__(*args)

    monkeypatch.setattr(qnncontext.appbuilder, "QNNContext", Recording, raising=False)
    with QNNContext("m", _model_file(tmp_path), profiling="basic"):
        pass
    assert seen_at_load == [1]          # basic while the engine was created ...
    assert levels == [1, 0]             # ... and the previous level afterwards
    with QNNContext("m", _model_file(tmp_path)):
        pass
    assert levels == [1, 0]             # profiling=None leaves the global level alone


# ---------------------------------------------------------------------------
# ONNX Runtime QNN session logic (fake onnxruntime / onnxruntime_qnn)
# ---------------------------------------------------------------------------
class FakeOptions:
    def __init__(self):
        self.entries = {}
        self.providers = []
        self.intra_op_num_threads = 0
        self.inter_op_num_threads = 0

    def add_session_config_entry(self, key, value):
        self.entries[key] = value

    def add_provider_for_devices(self, devices, options):
        self.providers.append((devices, dict(options)))


class FakeSession:
    def __init__(self, path, options, providers):
        self.path, self.options, self._providers = path, options, providers

    def get_providers(self):
        return list(self._providers)

    def get_inputs(self):
        return [types.SimpleNamespace(name="x", shape=[1, 4], type="tensor(float)")]

    def get_outputs(self):
        return [types.SimpleNamespace(name="y", shape=[1, 4], type="tensor(float)")]

    def run(self, names, feed):
        return [feed["x"] * 2]


class FakeOrt(types.ModuleType):
    """outcomes: what the next QNN sessions do: an exception to raise, or a provider list to return."""

    def __init__(self, outcomes=None, npu=True):
        super().__init__("onnxruntime")
        self.__version__ = "1.0"
        self.SessionOptions = FakeOptions
        self.outcomes = list(outcomes or [])
        self.npu = npu
        self.sessions = []          # (path, FakeOptions, providers)

    def register_execution_provider_library(self, name, path):
        pass

    def get_ep_devices(self):
        kind = "OrtHardwareDeviceType.NPU" if self.npu else "OrtHardwareDeviceType.CPU"
        return [types.SimpleNamespace(ep_name="QNN", device=types.SimpleNamespace(type=kind))]

    def InferenceSession(self, path, sess_options=None, providers=None):
        self.sessions.append((path, sess_options, providers))
        if providers == ["CPUExecutionProvider"]:
            return FakeSession(path, sess_options, providers)
        outcome = self.outcomes.pop(0) if self.outcomes else ["QNNExecutionProvider", "CPUExecutionProvider"]
        if isinstance(outcome, Exception):
            raise outcome
        return FakeSession(path, sess_options, outcome)


def _fake_ortq():
    mod = types.ModuleType("onnxruntime_qnn")
    mod.__version__ = "2.0"
    mod.get_ep_name = lambda: "QNN"
    mod.get_library_path = lambda: "qnn_ep.dll"
    mod.get_qnn_htp_path = lambda: "QnnHtp.dll"
    return mod


@pytest.fixture
def ort_env(monkeypatch):
    """Fresh environment: no QAI_ORTQNN_* variables; returns a function that installs the fakes."""
    for name in list(__import__("os").environ):
        if name.startswith("QAI_ORTQNN_"):
            monkeypatch.delenv(name)

    def install(ort, with_ortq=True):
        monkeypatch.setitem(sys.modules, "onnxruntime", ort)
        if with_ortq:
            monkeypatch.setitem(sys.modules, "onnxruntime_qnn", _fake_ortq())
        else:
            monkeypatch.setitem(sys.modules, "onnxruntime_qnn", None)   # import raises ImportError
        return ort

    return install


LAYOUT_ERROR = RuntimeError("Conv ... com.ms.internal.nhwc ... graph is now invalid")


def _cache_entries(ort):
    return [s[1].entries.get("ep.context_file_path") for s in ort.sessions]


def test_ort_default_attempt_is_direct_and_the_retry_uses_the_context_cache(tmp_path, ort_env) -> None:
    """The retry after the layout-transform error must differ from the first attempt (it used to repeat it)."""
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    ctx = OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False)
    first, retry = ort.sessions
    assert "ep.context_file_path" not in first[1].entries
    assert retry[1].entries["ep.context_enable"] == "1" and retry[1].entries["ep.context_file_path"].endswith("_ctx.onnx")
    assert ctx.getProviderMode() == "qnn-htp"


def test_ort_context_cache_modes(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx")
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "always")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    assert _cache_entries(ort)[0] is not None            # cache from the first attempt on
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "never")
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    OnnxRuntimeContext("m", model, False)                # no retry with a cache: falls back to the CPU
    assert _cache_entries(ort) == [None, None] and ort.sessions[-1][2] == ["CPUExecutionProvider"]


def test_ort_context_cache_key_follows_model_and_settings(tmp_path, ort_env, monkeypatch) -> None:
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "always")
    model = _model_file(tmp_path, "m.onnx", b"v1")

    def cache_path():
        ort = ort_env(FakeOrt())
        OnnxRuntimeContext("m", model, False)
        return _cache_entries(ort)[0]

    base = cache_path()
    assert cache_path() == base                          # stable for the same model and settings
    Path(model).write_bytes(b"version two")              # the model changed
    changed_model = cache_path()
    assert changed_model != base
    monkeypatch.setenv("QAI_ORTQNN_ENABLE_HTP_FP16", "0")  # a provider option changed
    assert cache_path() != changed_model
    monkeypatch.setenv("QAI_ORTQNN_CACHE_DIR", str(tmp_path / "cache"))
    assert Path(cache_path()).parent == tmp_path / "cache"


def test_ort_cache_dir_default_is_the_model_dir(tmp_path, ort_env, monkeypatch) -> None:
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "always")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False)
    assert Path(_cache_entries(ort)[0]).parent == tmp_path


def test_ort_falls_back_to_the_cpu_by_default(tmp_path, ort_env) -> None:
    ort = ort_env(FakeOrt([RuntimeError("boom")]))
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "cpu"
    assert ort.sessions[-1][2] == ["CPUExecutionProvider"]
    ort = ort_env(FakeOrt(), with_ortq=False)
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "cpu"


def test_ort_strict_npu_never_falls_back(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort_env(FakeOrt(), with_ortq=False)
    with pytest.raises(RuntimeError, match="strict_npu.*onnxruntime_qnn"):
        OnnxRuntimeContext("m", model, False, strict_npu=True)

    ort = ort_env(FakeOrt([RuntimeError("compile failed")]))
    with pytest.raises(RuntimeError, match="strict_npu.*compile failed"):
        OnnxRuntimeContext("m", model, False, strict_npu=True)
    assert all(s[2] != ["CPUExecutionProvider"] for s in ort.sessions)       # no CPU session was built

    ort_env(FakeOrt([RuntimeError("0xc000026f x86 emulation")]))
    with pytest.raises(RuntimeError, match="strict_npu"):
        OnnxRuntimeContext("m", model, False, strict_npu=True)

    ort_env(FakeOrt(npu=False))                                              # no NPU device
    with pytest.raises(RuntimeError, match="no NPU device"):
        OnnxRuntimeContext("m", model, False, strict_npu=True)

    ort_env(FakeOrt([["CPUExecutionProvider"]]))                             # session is CPU only
    with pytest.raises(RuntimeError, match="CPU only"):
        OnnxRuntimeContext("m", model, False, strict_npu=True)

    with pytest.raises(ValueError):
        OnnxRuntimeContext("m", model, True, strict_npu=True)

    monkeypatch.setenv("QAI_ORTQNN_STRICT_NPU", "1")                         # the environment switch
    ort_env(FakeOrt([RuntimeError("compile failed")]))
    with pytest.raises(RuntimeError, match="strict_npu"):
        OnnxRuntimeContext("m", model, False)


def test_ort_strict_npu_forbids_cpu_ep_nodes_and_still_allows_the_cache_retry(tmp_path, ort_env) -> None:
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    ctx = OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False, strict_npu=True)
    assert all(s[1].entries["session.disable_cpu_ep_fallback"] == "1" for s in ort.sessions)
    assert ctx.getProviderMode() == "qnn-htp"
    # Not strict: the option is not set.
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False)
    assert "session.disable_cpu_ep_fallback" not in ort.sessions[0][1].entries


def test_ort_thread_settings_are_opt_in(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    assert (ort.sessions[0][1].intra_op_num_threads, ort.sessions[0][1].inter_op_num_threads) == (0, 0)  # untouched

    monkeypatch.setenv("QAI_ORTQNN_INTRA_OP_THREADS", "2")
    monkeypatch.setenv("QAI_ORTQNN_INTER_OP_THREADS", "not a number")        # ignored with a warning
    ort = ort_env(FakeOrt([RuntimeError("boom")]))
    OnnxRuntimeContext("m", model, False)                                    # QNN fails, CPU session
    assert ort.sessions[0][1].intra_op_num_threads == 2 and ort.sessions[0][1].inter_op_num_threads == 0
    assert ort.sessions[-1][2] == ["CPUExecutionProvider"] and ort.sessions[-1][1].intra_op_num_threads == 2


def test_ort_inference_records_timings(tmp_path, ort_env) -> None:
    ort_env(FakeOrt())
    ctx = OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False)
    assert ctx.GetLastTimings() is None
    out = ctx.Inference([np.ones(4, dtype=np.float32)])
    assert float(out[0].sum()) == 8.0
    t = ctx.GetLastTimings()
    assert t["mode"] == "onnxruntime" and t["request_id"] == 1 and t["provider_mode"] == "qnn-htp"
    assert t["wall_us"] >= t["session_run_us"] >= 0


def test_qnncontext_forwards_strict_npu_and_reports_ort_timings(tmp_path, ort_env) -> None:
    ort_env(FakeOrt([RuntimeError("compile failed")]))
    with pytest.raises(RuntimeError, match="strict_npu"):
        QNNContext("m", _model_file(tmp_path, "m.onnx"), strict_npu=True)
    ort_env(FakeOrt())
    with QNNContext("m", _model_file(tmp_path, "m.onnx")) as ctx:
        assert ctx.GetLastTimings() is None
        report = ctx.Benchmark([np.ones(4, dtype=np.float32)], warmup=1, runs=3)
        assert report["first_call"]["cold"] is True and report["steady_state"]["session_run_us"]["n"] == 3
        assert ctx.GetLastTimings()["request_id"] == 4


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------
def test_doctor_reports_findings_and_exit_code(capsys, monkeypatch) -> None:
    from qai_appbuilder import doctor

    findings = doctor.run_checks(probe=False)
    checks = {f["check"] for f in findings}
    assert {"platform", "architecture", "qai_appbuilder", "bundled libs", "onnxruntime_qnn"} <= checks
    assert all(f["status"] in (doctor.OK, doctor.WARN, doctor.FAIL, doctor.INFO) for f in findings)

    rc = doctor.main(["--no-probe", "--model", "does_not_exist.onnx"])
    assert rc == 1                                           # a missing model is a failure
    assert "does_not_exist.onnx" in capsys.readouterr().out

    monkeypatch.setattr(doctor, "check_model", lambda path: [])
    monkeypatch.setattr(doctor, "check_package", lambda: [doctor._finding("qai_appbuilder", doctor.OK, "fake")])
    monkeypatch.setattr(doctor, "check_libs", lambda: [])
    assert doctor.main(["--no-probe", "--json"]) in (0, 1)
    assert '"check"' in capsys.readouterr().out


def test_doctor_model_check(tmp_path) -> None:
    from qai_appbuilder import doctor

    ok = doctor.check_model(_model_file(tmp_path, "m.onnx"))[0]
    assert ok["status"] == doctor.OK
    assert doctor.check_model(_model_file(tmp_path, "m.weird"))[0]["status"] == doctor.WARN
    assert doctor.check_model(str(tmp_path / "missing.onnx"))[0]["status"] == doctor.FAIL
    assert doctor.check_model(None) == []
