# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""CI-safe tests (no device, model or onnxruntime needed) for the Python layer of:

- per-call timing snapshots (``InferenceTimed``, ``GetLastTimings``) and ``Benchmark``,
- the per-context QNN profiling level (a constructor argument, no process-wide state),
- the ONNX Runtime session of ``.onnx`` models: the fall-back to the CPU and the timing snapshots.

The native module and onnxruntime are replaced by small fakes; what they return is made up, so these
tests check the logic of the Python layer, not performance.
"""

from __future__ import annotations

import os
import sys
import threading
import types
from pathlib import Path

import numpy as np
import pytest

import qai_appbuilder.qnncontext as qnncontext
from qai_appbuilder.qnncontext import OnnxRuntimeContext, ProfilingLevel, QNNContext, QNNContextProc, QNNLoraContext


def _model_file(tmp_path: Path, name: str = "model.bin", content: bytes = b"model") -> str:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return str(path)


X = [np.zeros(4, dtype=np.float32)]


# ---------------------------------------------------------------------------
# InferenceTimed / GetLastTimings / Benchmark on a QNN model (fake native context)
# ---------------------------------------------------------------------------
class FakeNative:
    """Stands in for appbuilder.QNNContext; InferenceTimed() returns what the C++ binding returns."""

    instances = []

    def __init__(self, *args):
        self.args = args
        self.calls = 0
        self.fail_next = False
        self.fail_on = set()          # 1-based numbers of the calls that fail
        self.read_profile_flags = []
        self.on_call = None           # hook run inside a call (e.g. another thread's inference)
        FakeNative.instances.append(self)

    def getOutputShapes(self, graph_idx=0):
        return [[2, 2]]

    def InferenceTimed(self, input, perf_profile, graph_index, in_type, out_type, read_profile=True):
        self.calls += 1
        self.read_profile_flags.append(read_profile)
        if self.on_call is not None:
            self.on_call(read_profile)
        ok = not self.fail_next and self.calls not in self.fail_on
        self.fail_next = False
        t = {"request_id": 999, "ok": ok, "mode": "in_process", "total_us": 1000 + self.calls,
             "arg_prepare_us": 50, "input_prep_us": 100, "execute_us": 700, "output_post_us": 60,
             "out_wrap_us": 40, "other_us": 50, "native_call_us": 900, "engine_total_us": 860}
        if read_profile:   # the binding only reads the profile events when asked to
            t["profile"] = {"qnn": {"execute_us": 650}, "htp": {"rpc_us": 640, "accel_us": 500}, "read_us": 12}
        return ([np.zeros(4, dtype=np.float32)] if ok else []), t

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


def test_inference_records_the_breakdown_but_does_not_read_the_profile(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        out = ctx.Inference(X)
        assert out[0].shape == (2, 2)
        t = ctx.GetLastTimings()
        assert ctx.m_context.read_profile_flags == [False]
    assert t["request_id"] == 1                      # the context's own counter, not the native one
    assert t["mode"] == "in_process" and t["ok"] is True
    assert t["execute_us"] == 700 and t["total_us"] == 1001
    assert t["wall_us"] >= 0 and t["py_overhead_us"] == max(0, t["wall_us"] - t["total_us"])
    assert "profile" not in t


def test_inference_timed_returns_exactly_this_call_with_the_profile(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.Inference(X)
        out, t = ctx.InferenceTimed(X)
        assert out[0].shape == (2, 2)
        assert ctx.m_context.read_profile_flags == [False, True]
        assert t["request_id"] == 2 and t["profile"]["htp"]["accel_us"] == 500
        t["execute_us"] = -1                          # the caller's copy, not the stored snapshot
        assert ctx.GetLastTimings()["execute_us"] == 700
        assert ctx.GetLastTimings()["request_id"] == 2


def test_inference_timed_is_not_confused_by_another_thread(tmp_path, fake_native) -> None:
    """Another thread's call that finishes while this one runs takes over GetLastTimings(), not the result."""
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        def other_thread(read_profile):
            if read_profile:   # only while the InferenceTimed() call of the main thread is running
                th = threading.Thread(target=lambda: ctx.Inference(X))
                th.start()
                th.join()

        ctx.m_context.on_call = other_thread
        _, mine = ctx.InferenceTimed(X)
        assert mine["request_id"] == 1 and "profile" in mine
        # GetLastTimings() reports the call that started last: the other thread's.
        assert ctx.GetLastTimings()["request_id"] == 2 and "profile" not in ctx.GetLastTimings()


def test_snapshot_is_independent_of_later_calls_and_of_the_caller(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.InferenceTimed(X)
        first = ctx.GetLastTimings()
        first["execute_us"] = -1                      # the caller cannot corrupt the store
        first["profile"]["htp"]["accel_us"] = -1
        assert ctx.GetLastTimings()["execute_us"] == 700
        assert ctx.GetLastTimings()["profile"]["htp"]["accel_us"] == 500
        kept = ctx.GetLastTimings()
        ctx.Inference(X)
        assert kept["request_id"] == 1               # an earlier snapshot does not change afterwards
        assert ctx.GetLastTimings()["request_id"] == 2


def test_failed_inference_is_reported_not_hidden(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.m_context.fail_next = True
        assert ctx.Inference(X) == []
        assert ctx.GetLastTimings()["ok"] is False


def test_older_native_module_still_works_without_a_breakdown(tmp_path, monkeypatch) -> None:
    class OldNative(FakeNative):
        InferenceTimed = None   # a native module built before InferenceTimed existed

    monkeypatch.setattr(qnncontext.appbuilder, "QNNContext", OldNative, raising=False)
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        assert ctx.Inference(X)[0].shape == (2, 2)
        t = ctx.GetLastTimings()
        out, timed = ctx.InferenceTimed(X)
    assert t["mode"] == "python_wall" and t["wall_us"] >= 0 and "execute_us" not in t
    assert timed["mode"] == "python_wall" and timed["request_id"] == 2


def test_benchmark_reports_cold_start_warmup_and_distribution(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        report = ctx.Benchmark(X, warmup=3, runs=7)
        assert ctx.m_context.read_profile_flags == [True] * 10      # every call is timed like InferenceTimed()
        assert report["first_call"]["cold"] is True
        assert report["first_call"]["timings"]["request_id"] == 1
        assert len(report["warmup_wall_us"]) == 3
        wall = report["steady_state"]["wall_us"]
        assert wall["n"] == 7 and wall["min"] <= wall["p50"] <= wall["p99"] <= wall["max"]
        assert report["steady_state"]["execute_us"]["mean"] == 700
        assert report["steady_state"]["htp_accel_us"]["mean"] == 500   # profile events are flattened
        assert report["profiling"] is True and report["failed_runs"] == 0
        # The same context again: no longer a cold start.
        assert ctx.Benchmark(X, warmup=0, runs=1)["first_call"]["cold"] is False


def test_benchmark_samples_are_its_own_calls(tmp_path, fake_native, monkeypatch) -> None:
    """Benchmark() uses the snapshot each call returns, never GetLastTimings(), which another thread may own."""
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        monkeypatch.setattr(ctx, "GetLastTimings", lambda: pytest.fail("Benchmark must not read GetLastTimings()"))

        def other_thread(read_profile):
            if read_profile:
                th = threading.Thread(target=lambda: ctx.Inference(X))
                th.start()
                th.join()

        ctx.m_context.on_call = other_thread
        report = ctx.Benchmark(X, warmup=1, runs=4)
    assert report["first_call"]["timings"]["request_id"] == 1
    assert report["steady_state"]["wall_us"]["n"] == 4
    assert report["steady_state"]["htp_accel_us"]["n"] == 4            # all samples are profiled Benchmark calls


def test_benchmark_gap_and_argument_validation(tmp_path, fake_native, monkeypatch) -> None:
    sleeps = []
    monkeypatch.setattr(qnncontext.time, "sleep", sleeps.append)
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.Benchmark(X, warmup=1, runs=2, gap_ms=5)
        assert sleeps == [0.005, 0.005]               # between the 3 calls, not after the last
        with pytest.raises(ValueError):
            ctx.Benchmark(X, runs=0)
        with pytest.raises(ValueError):
            ctx.Benchmark(X, warmup=-1)
        with pytest.raises(ValueError):
            ctx.Benchmark(X, gap_ms=-1)


def test_benchmark_counts_failed_runs_out_of_the_statistics(tmp_path, fake_native) -> None:
    with QNNContext("m", _model_file(tmp_path)) as ctx:
        ctx.m_context.fail_on = {3}
        report = ctx.Benchmark(X, warmup=1, runs=3)
    assert report["failed_runs"] == 1 and report["steady_state"]["wall_us"]["n"] == 2


def test_lora_context_timing_api(tmp_path, fake_native) -> None:
    adapters = [types.SimpleNamespace(m_adapter="adapter")]
    with QNNLoraContext("m", _model_file(tmp_path), lora_adapters=adapters) as ctx:
        assert ctx.Inference(X)[0].shape == (2, 2)
        _, t = ctx.InferenceTimed(X)
        assert t["request_id"] == 2 and "profile" in t
        assert ctx.Benchmark(X, warmup=0, runs=2)["steady_state"]["execute_us"]["n"] == 2
        assert ctx.m_context.read_profile_flags == [False, True, True, True]


class FakeProcNative:
    """appbuilder.QNNContext of a process-isolated model: InferenceTimed(share_memory, ...) overload."""

    def __init__(self, *args):
        self.calls = 0

    def getOutputShapes(self, proc_name):
        return [[2, 2]]

    def InferenceTimed(self, memory, input, perf_profile, graph_index, in_type, out_type):
        assert memory == "mem"
        self.calls += 1
        return [np.zeros(4, dtype=np.float32)], {"request_id": 77, "ok": True, "mode": "process", "total_us": 500}


def test_process_context_timing_api(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))   # QNNContextProc rewrites PATH; restore it afterwards
    monkeypatch.setattr(qnncontext.appbuilder, "QNNContext", FakeProcNative, raising=False)
    shm = types.SimpleNamespace(m_memory="mem", share_memory_size=1024)
    with QNNContextProc("m", "proc", _model_file(tmp_path)) as ctx:
        assert ctx.Inference(shm, X)[0].shape == (2, 2)
        out, t = ctx.InferenceTimed(shm, X)
        assert out[0].shape == (2, 2)
        assert t["request_id"] == 2 and t["mode"] == "process" and t["total_us"] == 500
        assert t["py_overhead_us"] == max(0, t["wall_us"] - 500)
        assert ctx.Benchmark(shm, X, warmup=0, runs=2)["steady_state"]["total_us"]["n"] == 2


# ---------------------------------------------------------------------------
# Profiling level per context: a constructor argument, the process-wide level is untouched
# ---------------------------------------------------------------------------
def test_profiling_level_parse() -> None:
    assert ProfilingLevel.Parse(None) == 0
    assert ProfilingLevel.Parse("Basic") == 1 and ProfilingLevel.Parse(" detailed ") == 2
    assert ProfilingLevel.Parse(ProfilingLevel.OFF) == 0
    for bad in ("loud", 3, True, 7):
        with pytest.raises(ValueError):
            ProfilingLevel.Parse(bad)


def test_profiling_is_a_constructor_argument_not_global_state(tmp_path, fake_native, monkeypatch) -> None:
    global_calls = []
    monkeypatch.setattr(qnncontext.appbuilder, "set_profiling_level", global_calls.append, raising=False)
    model = _model_file(tmp_path)
    with QNNContext("a", model, profiling="basic") as ctx:
        assert len(ctx.m_context.args) == 11 and ctx.m_context.args[-1] == 1
    with QNNContext("b", model) as ctx:                    # None: the native default (process-wide level)
        assert len(ctx.m_context.args) == 10
    with QNNLoraContext("c", model, lora_adapters=[types.SimpleNamespace(m_adapter="x")], profiling="detailed") as ctx:
        assert len(ctx.m_context.args) == 12 and ctx.m_context.args[-1] == 2
    assert global_calls == []                             # the process-wide level was never touched
    with pytest.raises(ValueError):                       # validated before anything is loaded
        QNNContext("d", model, profiling="loud")
    assert len(FakeNative.instances) == 3


def test_concurrent_creation_cannot_mix_up_levels(tmp_path, fake_native) -> None:
    model = _model_file(tmp_path)
    barrier = threading.Barrier(8)
    results = {}

    def create(i):
        barrier.wait()
        level = "detailed" if i % 2 else None
        with QNNContext(f"m{i}", model, profiling=level) as ctx:
            results[i] = ctx.m_context.args[10:]

    threads = [threading.Thread(target=create, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert all(results[i] == ((2,) if i % 2 else ()) for i in range(8))


def test_set_profiling_level_only_sets_the_process_wide_level(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(qnncontext.appbuilder, "set_profiling_level", calls.append, raising=False)
    ProfilingLevel.SetProfilingLevel(ProfilingLevel.BASIC)
    assert calls == [1] and not hasattr(qnncontext, "g_profiling_level")


# ---------------------------------------------------------------------------
# ONNX Runtime QNN session logic (fake onnxruntime / onnxruntime_qnn)
# ---------------------------------------------------------------------------
class FakeOptions:
    def __init__(self):
        self.entries = {}
        self.providers = []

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
    """outcomes: what the next QNN sessions do: an exception to raise, or a provider list to return.

    A session created with ep.context_enable=1 writes the context file, like the QNN EP does.
    """

    def __init__(self, outcomes=None):
        super().__init__("onnxruntime")
        self.__version__ = "1.0"
        self.SessionOptions = FakeOptions
        self.outcomes = list(outcomes or [])
        self.sessions = []          # (path, FakeOptions, providers)

    def register_execution_provider_library(self, name, path):
        pass

    def get_ep_devices(self):
        hw = types.SimpleNamespace(type="OrtHardwareDeviceType.NPU", vendor="Qualcomm", vendor_id=0x4D4F4351,
                                   device_id=1, metadata={})
        return [types.SimpleNamespace(ep_name="QNN", ep_vendor="Qualcomm", ep_metadata={}, device=hw)]

    def InferenceSession(self, path, sess_options=None, providers=None):
        self.sessions.append((path, sess_options, providers))
        if providers == ["CPUExecutionProvider"]:
            return FakeSession(path, sess_options, providers)
        outcome = self.outcomes.pop(0) if self.outcomes else ["QNNExecutionProvider", "CPUExecutionProvider"]
        if isinstance(outcome, Exception):
            raise outcome
        entries = sess_options.entries if sess_options is not None else {}
        if entries.get("ep.context_enable") == "1":
            Path(entries["ep.context_file_path"]).write_bytes(b"compiled context")
        return FakeSession(path, sess_options, outcome)


def _fake_ortq(version="2.0", htp_path="QnnHtp.dll"):
    mod = types.ModuleType("onnxruntime_qnn")
    if version is not None:
        mod.__version__ = version
    mod.get_ep_name = lambda: "QNN"
    mod.get_library_path = lambda: "qnn_ep.dll"
    mod.get_qnn_htp_path = lambda: htp_path
    return mod


@pytest.fixture
def ort_env(monkeypatch):
    """Fresh environment: no QAI_ORTQNN_* variables; returns a function that installs the fakes."""
    for name in list(os.environ):
        if name.startswith("QAI_ORTQNN_"):
            monkeypatch.delenv(name)

    def install(ort, with_ortq=True, ortq=None):
        monkeypatch.setitem(sys.modules, "onnxruntime", ort)
        if with_ortq:
            monkeypatch.setitem(sys.modules, "onnxruntime_qnn", ortq or _fake_ortq())
        else:
            monkeypatch.setitem(sys.modules, "onnxruntime_qnn", None)   # import raises ImportError
        return ort

    return install


def test_ort_falls_back_to_the_cpu_by_default(tmp_path, ort_env) -> None:
    ort = ort_env(FakeOrt([RuntimeError("boom")]))
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "cpu"
    assert ort.sessions[-1][2] == ["CPUExecutionProvider"]
    ort = ort_env(FakeOrt(), with_ortq=False)
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "cpu"


def test_ort_inference_records_timings(tmp_path, ort_env) -> None:
    ort_env(FakeOrt())
    ctx = OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False)
    assert ctx.GetLastTimings() is None
    out = ctx.Inference([np.ones(4, dtype=np.float32)])
    assert float(out[0].sum()) == 8.0
    t = ctx.GetLastTimings()
    assert t["mode"] == "onnxruntime" and t["request_id"] == 1 and t["provider_mode"] == "qnn-htp"
    assert t["wall_us"] >= t["session_run_us"] >= 0
    out, timed = ctx.InferenceTimed([np.ones(4, dtype=np.float32)])
    assert float(out[0].sum()) == 8.0 and timed["request_id"] == 2
    timed["wall_us"] = -1
    assert ctx.GetLastTimings()["wall_us"] >= 0


def test_qnncontext_reports_ort_timings(tmp_path, ort_env) -> None:
    ort_env(FakeOrt())
    with QNNContext("m", _model_file(tmp_path, "m.onnx")) as ctx:
        assert ctx.GetLastTimings() is None
        report = ctx.Benchmark([np.ones(4, dtype=np.float32)], warmup=1, runs=3)
        assert report["first_call"]["cold"] is True and report["steady_state"]["session_run_us"]["n"] == 3
        assert ctx.GetLastTimings()["request_id"] == 4
        _, t = ctx.InferenceTimed([np.ones(4, dtype=np.float32)])
        assert t["request_id"] == 5 and t["mode"] == "onnxruntime"
