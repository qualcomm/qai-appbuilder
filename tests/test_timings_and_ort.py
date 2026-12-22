# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""CI-safe tests (no device, model or onnxruntime needed) for the Python layer of:

- per-call timing snapshots (``InferenceTimed``, ``GetLastTimings``) and ``Benchmark``,
- the per-context QNN profiling level (a constructor argument, no process-wide state),
- the ONNX Runtime QNN session logic: strict NPU placement, the EPContext cache (default on, key,
  recovery, clean-up), the retry after a layout-transform failure, and the optional thread settings.

The native module and onnxruntime are replaced by small fakes; what they return is made up, so these
tests check the logic of the Python layer, not performance.
"""

from __future__ import annotations

import json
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
    """outcomes: what the next QNN sessions do: an exception to raise, or a provider list to return.

    A session created with ep.context_enable=1 writes the context file, like the QNN EP does (write_ctx).
    """

    def __init__(self, outcomes=None, npu=True, device_metadata=None, write_ctx=True):
        super().__init__("onnxruntime")
        self.__version__ = "1.0"
        self.SessionOptions = FakeOptions
        self.outcomes = list(outcomes or [])
        self.npu = npu
        self.device_metadata = dict(device_metadata or {})
        self.write_ctx = write_ctx
        self.sessions = []          # (path, FakeOptions, providers)

    def register_execution_provider_library(self, name, path):
        pass

    def get_ep_devices(self):
        kind = "OrtHardwareDeviceType.NPU" if self.npu else "OrtHardwareDeviceType.CPU"
        hw = types.SimpleNamespace(type=kind, vendor="Qualcomm", vendor_id=0x4D4F4351, device_id=1,
                                   metadata=self.device_metadata)
        return [types.SimpleNamespace(ep_name="QNN", ep_vendor="Qualcomm", ep_metadata={}, device=hw)]

    def InferenceSession(self, path, sess_options=None, providers=None):
        self.sessions.append((path, sess_options, providers))
        if providers == ["CPUExecutionProvider"]:
            return FakeSession(path, sess_options, providers)
        outcome = self.outcomes.pop(0) if self.outcomes else ["QNNExecutionProvider", "CPUExecutionProvider"]
        if isinstance(outcome, Exception):
            raise outcome
        entries = sess_options.entries if sess_options is not None else {}
        if self.write_ctx and entries.get("ep.context_enable") == "1":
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


LAYOUT_ERROR = RuntimeError("Conv ... com.ms.internal.nhwc ... graph is now invalid")


def _generated(ort):
    """Context file paths the sessions were asked to write (None: no cache generation)."""
    return [s[1].entries.get("ep.context_file_path") if s[1] is not None else None for s in ort.sessions]


def _entry_dir(ort) -> Path:
    """Cache entry directory the (only) QNN session used: generated or loaded."""
    path, options, _ = ort.sessions[0]
    return Path(options.entries.get("ep.context_file_path") or path).parent


def _entries(root: Path):
    d = root / "qai_ortqnn_cache"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def test_ort_cache_is_on_by_default_and_reused_by_the_next_process(tmp_path, ort_env) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort = ort_env(FakeOrt())
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "qnn-htp"
    (ctx_path,) = _generated(ort)                       # the first run compiles into the cache ...
    assert ort.sessions[0][0] == model and ort.sessions[0][1].entries["ep.context_enable"] == "1"
    entry = Path(ctx_path).parent
    assert entry.parent == tmp_path / "qai_ortqnn_cache" and Path(ctx_path).name == "m_ctx.onnx"
    meta = json.loads((entry / "cache_meta.json").read_text(encoding="utf-8"))
    assert meta["key"] == entry.name.split("_")[-1] and meta["format"] == 1

    ort = ort_env(FakeOrt())                            # ... a new process loads it without compiling
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "qnn-htp"
    assert [s[0] for s in ort.sessions] == [ctx_path] and _generated(ort) == [None]


def test_ort_cache_on_does_not_repeat_a_failed_attempt(tmp_path, ort_env) -> None:
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "cpu"
    assert len(ort.sessions) == 2 and ort.sessions[-1][2] == ["CPUExecutionProvider"]


def test_ort_cache_auto_loads_directly_and_retries_with_the_cache(tmp_path, ort_env, monkeypatch) -> None:
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "auto")
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    ctx = OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False)
    first, retry = _generated(ort)
    assert first is None and retry.endswith("m_ctx.onnx")
    assert ctx.getProviderMode() == "qnn-htp"
    monkeypatch.setenv("QAI_ORTQNN_TRY_CONTEXT_CACHE", "0")   # the retry can be switched off
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "n.onnx"), False).getProviderMode() == "cpu"
    assert _generated(ort) == [None, None]


def test_ort_cache_off_and_unknown_values(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx")
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "off")
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    OnnxRuntimeContext("m", model, False)                # no cache, no retry: falls back to the CPU
    assert _generated(ort) == [None, None] and ort.sessions[-1][2] == ["CPUExecutionProvider"]
    assert _entries(tmp_path) == []
    for value in ("never", "0", "false"):
        monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", value)
        ort = ort_env(FakeOrt())
        OnnxRuntimeContext("m", model, False)
        assert _generated(ort) == [None]
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "sometimes")   # unknown: warning, the default (on)
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    assert _generated(ort)[0] is not None


def _first_run(tmp_path, ort_env, name="m.onnx"):
    """Compile a cache entry; returns (model path, entry directory)."""
    model = _model_file(tmp_path, name)
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    return model, _entry_dir(ort)


def test_ort_cache_that_fails_to_load_is_replaced_once_the_model_compiles(tmp_path, ort_env) -> None:
    model, entry = _first_run(tmp_path, ort_env)
    (entry / "m_qnn.bin").write_bytes(b"not provably bad")           # an entry whose files look intact ...
    meta = json.loads((entry / "cache_meta.json").read_text(encoding="utf-8"))
    meta["files"]["m_qnn.bin"] = 16
    (entry / "cache_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    ort = ort_env(FakeOrt([RuntimeError("cannot load the context binary")]))        # ... but does not load
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "qnn-htp"
    loaded, rebuilt = ort.sessions
    assert loaded[0].endswith("m_ctx.onnx") and rebuilt[0] == model
    assert rebuilt[1].entries["ep.context_file_path"] == loaded[0]
    assert (entry / "cache_meta.json").is_file() and not (entry / "m_qnn.bin").exists()   # a new entry, from scratch
    assert _entries(tmp_path) == [entry.name]                         # the set-aside copy was deleted


def test_ort_cache_that_fails_to_load_is_kept_when_the_model_does_not_compile_either(tmp_path, ort_env) -> None:
    model, entry = _first_run(tmp_path, ort_env)
    (entry / "extra.bin").write_bytes(b"1234")
    meta = json.loads((entry / "cache_meta.json").read_text(encoding="utf-8"))
    meta["files"]["extra.bin"] = 4
    (entry / "cache_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    ort = ort_env(FakeOrt([RuntimeError("NPU is busy"), RuntimeError("NPU is busy")]))
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "cpu"      # nothing worked: the CPU fallback
    assert [s[0] for s in ort.sessions[:2]] == [str(entry / "m_ctx.onnx"), model]
    assert _entries(tmp_path) == [entry.name]                                    # not deleted, not renamed
    assert (entry / "extra.bin").read_bytes() == b"1234" and (entry / "m_ctx.onnx").is_file()
    assert (entry / "cache_meta.json").is_file()


def test_ort_cache_that_cannot_be_set_aside_is_left_alone(tmp_path, ort_env, monkeypatch) -> None:
    model, entry = _first_run(tmp_path, ort_env)
    ort = ort_env(FakeOrt([RuntimeError("cannot load")]))
    monkeypatch.setattr(qnncontext.os, "rename", lambda *a, **k: (_ for _ in ()).throw(PermissionError("in use")))
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "qnn-htp"
    loaded, plain = ort.sessions
    assert loaded[0].endswith("m_ctx.onnx") and plain[0] == model and "ep.context_enable" not in plain[1].entries
    assert _entries(tmp_path) == [entry.name] and (entry / "cache_meta.json").is_file()


def test_ort_cache_with_unreadable_metadata_is_not_touched(tmp_path, ort_env, monkeypatch) -> None:
    model, entry = _first_run(tmp_path, ort_env)
    real_open = open

    def guarded_open(path, *args, **kwargs):
        if str(path).endswith("cache_meta.json"):
            raise PermissionError("locked")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(qnncontext, "open", guarded_open, raising=False)
    ort = ort_env(FakeOrt())
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "qnn-htp"
    assert [s[0] for s in ort.sessions] == [model] and "ep.context_enable" not in ort.sessions[0][1].entries
    monkeypatch.delattr(qnncontext, "open")
    assert _entries(tmp_path) == [entry.name] and (entry / "m_ctx.onnx").is_file()


@pytest.mark.parametrize("damage", ["truncated", "missing", "bad_json", "foreign_meta"])
def test_ort_damaged_cache_is_deleted_without_loading_it(tmp_path, ort_env, damage) -> None:
    model, entry = _first_run(tmp_path, ort_env)
    (entry / "m_qnn.bin").write_bytes(b"0123456789")
    meta = json.loads((entry / "cache_meta.json").read_text(encoding="utf-8"))
    meta["files"]["m_qnn.bin"] = 10
    (entry / "cache_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if damage == "truncated":
        (entry / "m_qnn.bin").write_bytes(b"0123")
    elif damage == "missing":
        (entry / "m_ctx.onnx").unlink()
    elif damage == "bad_json":
        (entry / "cache_meta.json").write_text("{not json", encoding="utf-8")
    else:
        (entry / "cache_meta.json").write_text(json.dumps(dict(meta, key="another")), encoding="utf-8")
    (entry / "leftover.bin").write_bytes(b"x")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    assert ort.sessions[0][0] == model and _generated(ort)[0] is not None     # compiled, the entry was never loaded
    assert not (entry / "leftover.bin").exists() and (entry / "cache_meta.json").is_file()
    assert _entries(tmp_path) == [entry.name]


def test_ort_cache_file_that_grew_is_not_a_reason_to_delete(tmp_path, ort_env) -> None:
    model, entry = _first_run(tmp_path, ort_env)
    with open(entry / "m_ctx.onnx", "ab") as fh:          # only "shorter than recorded" means truncated
        fh.write(b" and more")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    assert [s[0] for s in ort.sessions] == [str(entry / "m_ctx.onnx")]


def test_ort_incomplete_cache_is_not_loaded(tmp_path, ort_env) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    entry = _entry_dir(ort)
    (entry / "cache_meta.json").unlink()               # e.g. the process died before the entry was complete
    (entry / "leftover_qnn.bin").write_bytes(b"partial")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    assert ort.sessions[0][0] == model and _generated(ort)[0] is not None   # compiled again ...
    assert not (entry / "leftover_qnn.bin").exists() and (entry / "cache_meta.json").is_file()  # ... from scratch


def test_ort_failed_or_missing_generation_leaves_no_entry(tmp_path, ort_env) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort_env(FakeOrt([RuntimeError("compile failed")]))
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "cpu"
    assert _entries(tmp_path) == []
    ort_env(FakeOrt(write_ctx=False))                    # the EP did not write a context file
    assert OnnxRuntimeContext("m", model, False).getProviderMode() == "qnn-htp"
    assert _entries(tmp_path) == []


def test_ort_unwritable_cache_dir_compiles_without_a_cache(tmp_path, ort_env, monkeypatch) -> None:
    def refuse(*a, **k):
        raise PermissionError("read-only")

    monkeypatch.setattr(qnncontext.os, "makedirs", refuse)
    ort = ort_env(FakeOrt())
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "qnn-htp"
    assert _generated(ort) == [None]


def test_ort_cache_key_follows_model_runtime_device_and_soc(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx", b"v1")
    htp = tmp_path / "libs" / "QnnHtp.dll"
    htp.parent.mkdir()
    htp.write_bytes(b"qairt 1")

    def entry(**ort_kwargs):
        ort = ort_env(FakeOrt(**ort_kwargs), ortq=_fake_ortq(version=None, htp_path=str(htp)))
        OnnxRuntimeContext("m", model, False)
        return _entry_dir(ort).name

    base = entry()
    assert entry() == base                                   # stable for the same model and settings
    keys = {base}
    monkeypatch.setenv("QAI_ORTQNN_ENABLE_HTP_FP16", "0")    # a provider option
    keys.add(entry())
    monkeypatch.delenv("QAI_ORTQNN_ENABLE_HTP_FP16")
    keys.add(entry(device_metadata={"htp_arch": "v79"}))     # what ORT reports about the NPU device
    real_soc = OnnxRuntimeContext.__dict__["_soc_fingerprint"]
    monkeypatch.setattr(OnnxRuntimeContext, "_soc_fingerprint", staticmethod(lambda: ["another soc"]))
    keys.add(entry())
    monkeypatch.setattr(OnnxRuntimeContext, "_soc_fingerprint", real_soc)
    htp.write_bytes(b"qairt 2 - a different QNN backend")    # no __version__: the library files count
    keys.add(entry())
    Path(model).write_bytes(b"version two")                  # the model changed
    keys.add(entry())
    assert len(keys) == 6


def test_ort_only_entries_of_an_older_model_version_are_removed(tmp_path, ort_env, monkeypatch) -> None:
    cache = tmp_path / "cache"
    monkeypatch.setenv("QAI_ORTQNN_CACHE_DIR", str(cache))
    model = _model_file(tmp_path / "a", "m.onnx", b"v1")
    other = _model_file(tmp_path / "b", "m.onnx", b"other model, same name")

    def entry(path, **ortq_kwargs):
        ort = ort_env(FakeOrt(), ortq=_fake_ortq(**ortq_kwargs))
        OnnxRuntimeContext("m", path, False)
        return _entry_dir(ort).name

    v1 = entry(model)
    monkeypatch.setenv("QAI_ORTQNN_ENABLE_HTP_FP16", "0")
    v1_no_fp16 = entry(model)                            # other options: kept, they can still be used
    monkeypatch.delenv("QAI_ORTQNN_ENABLE_HTP_FP16")
    v1_other_runtime = entry(model, version="3.0")       # another Python environment on the same model: kept
    theirs = entry(other)
    (cache / "qai_ortqnn_cache" / "m_notours").mkdir()   # no metadata: not ours to delete
    assert len({v1, v1_no_fp16, v1_other_runtime}) == 3
    assert _entries(cache) == sorted([v1, v1_no_fp16, v1_other_runtime, theirs, "m_notours"])
    assert entry(model) == v1 and entry(model, version="3.0") == v1_other_runtime   # both environments keep theirs
    Path(model).write_bytes(b"version two")
    v2 = entry(model)
    assert _entries(cache) == sorted([v2, theirs, "m_notours"])   # an older version of the model can never match again


def test_ort_falls_back_to_the_cpu_by_default(tmp_path, ort_env) -> None:
    ort = ort_env(FakeOrt([RuntimeError("boom")]))
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "cpu"
    assert ort.sessions[-1][2] == ["CPUExecutionProvider"]
    ort = ort_env(FakeOrt(), with_ortq=False)
    assert OnnxRuntimeContext("m", _model_file(tmp_path, "m.onnx"), False).getProviderMode() == "cpu"


def test_ort_strict_npu_never_falls_back(tmp_path, ort_env, monkeypatch) -> None:
    ort_env(FakeOrt(), with_ortq=False)
    with pytest.raises(RuntimeError, match="strict_npu.*onnxruntime_qnn"):
        OnnxRuntimeContext("m", _model_file(tmp_path / "1", "m.onnx"), False, strict_npu=True)

    ort = ort_env(FakeOrt([RuntimeError("compile failed")]))
    with pytest.raises(RuntimeError, match="strict_npu.*compile failed"):
        OnnxRuntimeContext("m", _model_file(tmp_path / "2", "m.onnx"), False, strict_npu=True)
    assert all(s[2] != ["CPUExecutionProvider"] for s in ort.sessions)       # no CPU session was built

    ort_env(FakeOrt([RuntimeError("0xc000026f x86 emulation")]))
    with pytest.raises(RuntimeError, match="strict_npu"):
        OnnxRuntimeContext("m", _model_file(tmp_path / "3", "m.onnx"), False, strict_npu=True)

    ort_env(FakeOrt(npu=False))                                              # no NPU device
    with pytest.raises(RuntimeError, match="no NPU device"):
        OnnxRuntimeContext("m", _model_file(tmp_path / "4", "m.onnx"), False, strict_npu=True)

    ort_env(FakeOrt([["CPUExecutionProvider"]]))                             # session is CPU only
    with pytest.raises(RuntimeError, match="CPU only"):
        OnnxRuntimeContext("m", _model_file(tmp_path / "5", "m.onnx"), False, strict_npu=True)

    monkeypatch.setenv("QAI_ORTQNN_STRICT_NPU", "1")                         # the environment switch
    ort_env(FakeOrt([RuntimeError("compile failed")]))
    with pytest.raises(RuntimeError, match="strict_npu"):
        OnnxRuntimeContext("m", _model_file(tmp_path / "6", "m.onnx"), False)


def test_ort_explicit_use_cpu_wins_over_the_strict_environment_default(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort_env(FakeOrt())
    with pytest.raises(ValueError, match="mutually exclusive"):            # both explicit: a contradiction
        OnnxRuntimeContext("m", model, True, strict_npu=True)
    monkeypatch.setenv("QAI_ORTQNN_STRICT_NPU", "1")
    ort = ort_env(FakeOrt())
    ctx = OnnxRuntimeContext("m", model, True)                              # strict_npu=None: use_cpu wins
    assert ctx.getProviderMode() == "cpu" and ort.sessions == [(model, ort.sessions[0][1], ["CPUExecutionProvider"])]
    ort = ort_env(FakeOrt([RuntimeError("boom")]))
    assert OnnxRuntimeContext("m", model, False, strict_npu=False).getProviderMode() == "cpu"   # explicit False wins too


def test_ort_strict_npu_forbids_cpu_ep_nodes_in_every_qnn_session(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False, strict_npu=True)                  # cache generation
    ort2 = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False, strict_npu=True)                  # cached load
    assert _generated(ort2) == [None]
    for s in ort.sessions + ort2.sessions:
        assert s[1].entries["session.disable_cpu_ep_fallback"] == "1"
    monkeypatch.setenv("QAI_ORTQNN_CONTEXT_CACHE", "auto")                  # direct + cache retry
    ort = ort_env(FakeOrt([LAYOUT_ERROR]))
    ctx = OnnxRuntimeContext("m", _model_file(tmp_path, "n.onnx"), False, strict_npu=True)
    assert ctx.getProviderMode() == "qnn-htp" and len(ort.sessions) == 2
    assert all(s[1].entries["session.disable_cpu_ep_fallback"] == "1" for s in ort.sessions)
    ort = ort_env(FakeOrt())                                                # not strict: the option is not set
    OnnxRuntimeContext("m", _model_file(tmp_path, "o.onnx"), False)
    assert "session.disable_cpu_ep_fallback" not in ort.sessions[0][1].entries


def test_ort_thread_settings_are_opt_in(tmp_path, ort_env, monkeypatch) -> None:
    model = _model_file(tmp_path, "m.onnx")
    ort = ort_env(FakeOrt())
    OnnxRuntimeContext("m", model, False)
    assert (ort.sessions[0][1].intra_op_num_threads, ort.sessions[0][1].inter_op_num_threads) == (0, 0)  # untouched

    monkeypatch.setenv("QAI_ORTQNN_INTRA_OP_THREADS", "2")
    monkeypatch.setenv("QAI_ORTQNN_INTER_OP_THREADS", "not a number")        # ignored with a warning
    ort = ort_env(FakeOrt([RuntimeError("boom")]))
    OnnxRuntimeContext("m", _model_file(tmp_path, "m2.onnx"), False)         # QNN fails, CPU session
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
    out, timed = ctx.InferenceTimed([np.ones(4, dtype=np.float32)])
    assert float(out[0].sum()) == 8.0 and timed["request_id"] == 2
    timed["wall_us"] = -1
    assert ctx.GetLastTimings()["wall_us"] >= 0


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
        _, t = ctx.InferenceTimed([np.ones(4, dtype=np.float32)])
        assert t["request_id"] == 5 and t["mode"] == "onnxruntime"
