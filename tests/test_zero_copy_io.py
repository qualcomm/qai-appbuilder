# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Regression tests for zero-copy I/O of QNNContext.Inference() / QNNContextProc.Inference().

Zero-copy I/O (on by default, QAI_APPBUILDER_ZERO_COPY_IO=0 turns it off) lets QNN read the input
arrays and write the output arrays in place. These tests check that it gives exactly the same
outputs as the copying path, for every kind of input array (contiguous, strided, float64,
unaligned, NATIVE dtype), and that inputs/outputs keep their usual ownership semantics.

The model tests need a real model and an accelerator, so they are skipped unless the environment
variable QAI_APPBUILDER_TEST_MODEL points to a model (.bin / .dlc / .so / .dll) that loads on this host:

    set QAI_APPBUILDER_TEST_MODEL=C:\\models\\real_esrgan_x4plus.bin
    set QAI_APPBUILDER_TEST_RUNTIME=HTP        (optional: HTP (default) or CPU)
    pytest tests/test_zero_copy_io.py -v

QAI_APPBUILDER_ZERO_COPY_IO is read once per process, so every configuration runs in its own
child process (this file run as a script); the parent compares the saved outputs bit for bit.
A quantized model (uint8/uint16 tensors) also covers the FLOAT-input conversion path.

The engine tests (test_engine_*: dynamic output shapes) need neither a model nor a
device: they build tests/native with CMake against the QNN SDK headers (QNN_SDK_ROOT), where a fake
backend stands in for QNN, and are skipped when CMake or the SDK is not available.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

MODEL_ENV = "QAI_APPBUILDER_TEST_MODEL"
RUNTIME_ENV = "QAI_APPBUILDER_TEST_RUNTIME"
ZERO_COPY_ENV = "QAI_APPBUILDER_ZERO_COPY_IO"
CHILD_TIMEOUT_S = 900


# ---------------------------------------------------------------------------
# Child process: load the model once, run all input variants, save the outputs.
# ---------------------------------------------------------------------------

_NATIVE_DTYPES = {
    "int8": "int8", "sfp8": "int8",
    "uint8": "uint8", "ufp8": "uint8",
    "int16": "int16", "sfp16": "int16",
    "uint16": "uint16", "ufp16": "uint16",
    "int32": "int32", "sfp32": "int32",
    "uint32": "uint32", "ufp32": "uint32",
    "int64": "int64", "uint64": "uint64",
    "float16": "float16", "fp16": "float16",
    "float32": "float32", "fp32": "float32", "float": "float32",
    "bool": "bool", "bool8": "bool",
}


def _make_input(np, rng, n_elems: int, dtype_name: str):
    dt = np.dtype(dtype_name)
    if dt.kind == "f":
        return rng.random(n_elems, dtype=np.float32).astype(dt)
    if dt.kind == "b":
        return rng.integers(0, 2, n_elems).astype(dt)
    info = np.iinfo(dt)
    return rng.integers(info.min, info.max, n_elems, dtype=dt, endpoint=True)


def _unaligned_copy(np, arr):
    """Same values as 'arr', in a buffer that is not 16-byte aligned (copy path in the engine)."""
    raw = np.zeros(arr.nbytes + 64, dtype=np.uint8)
    # 16-byte aligned start + 4 (or 8) bytes: still aligned to the element size, never to 16.
    start = (-raw.ctypes.data) % 16 + max(4, arr.dtype.itemsize)
    view = raw[start:start + arr.nbytes].view(arr.dtype)
    view[:] = arr
    assert view.ctypes.data % 16 != 0
    return view


def _strided_copy(np, arr):
    """Same values as 'arr' as a non-contiguous view (stride 2)."""
    big = np.zeros(arr.size * 2, dtype=arr.dtype)
    big[::2] = arr
    view = big[::2]
    assert not view.flags.c_contiguous
    return view


def _child(args) -> int:
    import numpy as np
    from qai_appbuilder import (DataType, LogLevel, ProfilingLevel, QNNConfig, QNNContext,
                                QNNContextProc, QNNShareMemory, Runtime)

    runtime = {"HTP": Runtime.HTP, "CPU": Runtime.CPU}[args.runtime.upper()]
    QNNConfig.Config(runtime, LogLevel.WARN, ProfilingLevel.OFF)

    native = args.mode == "native"
    kw = dict(input_data_type=DataType.NATIVE, output_data_type=DataType.NATIVE) if native else {}
    tag = f"zc_{os.getpid()}"
    share = None
    if args.proc:
        ctx = QNNContextProc(tag, f"proc_{tag}", args.model, **kw)
    else:
        ctx = QNNContext(tag, args.model, **kw)

    in_shapes = ctx.getInputShapes()
    assert in_shapes, f"model {args.model} did not load (see the log above)"
    in_types = ctx.getInputDataType()
    out_shapes = ctx.getOutputShapes()
    n_elems = [int(np.prod(s)) for s in in_shapes]
    if native:
        unknown = [t for t in in_types if t.lower() not in _NATIVE_DTYPES]
        if unknown:
            print(f"SKIP: no numpy dtype for NATIVE input types {unknown}")
            return 3
        dtypes = [_NATIVE_DTYPES[t.lower()] for t in in_types]
    else:
        dtypes = ["float32"] * len(in_shapes)

    if args.proc:
        in_bytes = sum(n * 8 for n in n_elems)                     # float64 inputs included
        out_bytes = sum(int(np.prod(s)) * 8 for s in out_shapes)  # upper bound for any dtype
        share = QNNShareMemory(f"shm_{tag}", in_bytes + out_bytes + (1 << 20))

    def run(inputs):
        inputs = list(inputs)
        out = ctx.Inference(share, inputs) if args.proc else ctx.Inference(inputs)
        assert out, "Inference() returned no outputs"
        return out

    rng = np.random.default_rng(1234)
    sets = [[_make_input(np, rng, n, d) for n, d in zip(n_elems, dtypes)] for _ in range(3)]

    saved = {}

    def save(name, out):
        for j, o in enumerate(out):
            saved[f"{name}_{j}"] = np.array(o, copy=True)

    for k, inputs in enumerate(sets):
        save(f"set{k}", run(inputs))
    save("strided", run([_strided_copy(np, a) for a in sets[0]]))
    save("unaligned", run([_unaligned_copy(np, a) for a in sets[1]]))
    if not native:
        save("float64", run([a.astype(np.float64) for a in sets[2]]))

    # Equal inputs give equal outputs.
    a = [np.array(o, copy=True) for o in run(sets[0])]
    b = run(sets[0])
    for x, y in zip(a, b):
        assert np.array_equal(x, y), "repeated inference gave different outputs"

    if not args.proc:
        # QNNContext: every call returns new, writable output arrays, and outputs kept alive
        # across later calls are not overwritten. (QNNContextProc outputs are views of the shared
        # memory by design, so the next call reuses them.)
        a = run(sets[0])
        for x, y in zip(a, b):
            assert x.ctypes.data != y.ctypes.data, "two calls returned the same output buffer"
            assert x.flags.writeable, "output array is read-only"
        keep = run(sets[1])
        keep_copy = [np.array(o, copy=True) for o in keep]
        for _ in range(3):
            run(sets[2])
        for x, y in zip(keep, keep_copy):
            assert np.array_equal(x, y), "a kept output was overwritten by a later inference"

    # The inputs are not modified.
    before = [np.array(x, copy=True) for x in sets[0]]
    run(sets[0])
    for x, y in zip(sets[0], before):
        assert np.array_equal(x, y), "an input array was modified by Inference()"

    # An input with too few elements is rejected instead of being read past its end.
    small = [x.copy() for x in sets[0]]
    small[0] = small[0][:-1]
    try:
        run(small)
    except ValueError:
        pass
    else:
        raise AssertionError("an input with too few elements was not rejected")

    if not native:
        # FLOAT mode: extra elements give a RuntimeWarning and are ignored.
        large = [np.concatenate([x, np.ones(7, dtype=x.dtype)]) for x in sets[0]]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            out = run(large)
        assert any(issubclass(w.category, RuntimeWarning) for w in caught), \
            "an input with too many elements gave no RuntimeWarning"
        for j, o in enumerate(out):
            assert np.array_equal(o, saved[f"set0_{j}"]), "extra input elements changed the output"

    np.savez(args.out, **saved)
    ctx.release()
    if share is not None:
        share.release()
    print(f"OK {len(saved)} outputs saved to {args.out}")
    return 0


# ---------------------------------------------------------------------------
# Parent: pytest tests.
# ---------------------------------------------------------------------------

def _run_child(tmp_path: Path, name: str, mode: str, zero_copy: bool, proc: bool = False) -> Path:
    out = tmp_path / f"{name}.npz"
    env = dict(os.environ)
    if zero_copy:
        env.pop(ZERO_COPY_ENV, None)  # default: on
    else:
        env[ZERO_COPY_ENV] = "0"
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child", "--out", str(out), "--mode", mode,
           "--model", os.environ[MODEL_ENV], "--runtime", os.environ.get(RUNTIME_ENV, "HTP")]
    if proc:
        cmd.append("--proc")
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=CHILD_TIMEOUT_S)
    if res.returncode == 3:
        pytest.skip(res.stdout.strip().splitlines()[-1])
    assert res.returncode == 0, (f"child '{name}' failed ({res.returncode})\n"
                                 f"--- stdout ---\n{res.stdout[-4000:]}\n--- stderr ---\n{res.stderr[-4000:]}")
    return out


def _assert_same_outputs(ref: Path, got: Path) -> None:
    import numpy as np

    with np.load(ref) as r, np.load(got) as g:
        assert sorted(r.files) == sorted(g.files)
        for key in r.files:
            x, y = r[key], g[key]
            assert x.dtype == y.dtype and x.shape == y.shape, f"{key}: {x.dtype}{x.shape} vs {y.dtype}{y.shape}"
            assert x.tobytes() == y.tobytes(), f"{key}: outputs differ (bit-exact comparison)"


def _require_model():
    model = os.environ.get(MODEL_ENV, "")
    if not model:
        pytest.skip(f"set {MODEL_ENV} to a model that loads on this host to run the zero-copy I/O tests")
    if not Path(model).is_file():
        pytest.fail(f"{MODEL_ENV}={model} does not exist")


@pytest.mark.parametrize("mode", ["float", "native"])
def test_zero_copy_matches_copy_path(tmp_path: Path, mode: str) -> None:
    """Default (zero-copy) and QAI_APPBUILDER_ZERO_COPY_IO=0 give bit-identical outputs."""
    _require_model()
    ref = _run_child(tmp_path, f"copy_{mode}", mode, zero_copy=False)
    got = _run_child(tmp_path, f"zerocopy_{mode}", mode, zero_copy=True)
    _assert_same_outputs(ref, got)


def test_qnncontextproc_matches_in_process(tmp_path: Path) -> None:
    """QNNContextProc (service process, shared memory) gives the outputs of the in-process copy path."""
    _require_model()
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        pytest.skip("QNNContextProc is supported on Windows and Linux only")
    ref = _run_child(tmp_path, "copy_float", "float", zero_copy=False)
    got = _run_child(tmp_path, "proc_float", "float", zero_copy=True, proc=True)
    _assert_same_outputs(ref, got)


# ---------------------------------------------------------------------------
# Engine tests without a model (tests/native): dynamic output shapes.
# ---------------------------------------------------------------------------

NATIVE_DIR = Path(__file__).resolve().parent / "native"
NATIVE_EXE = "zero_copy_io_engine_test"
NATIVE_BUILD_TIMEOUT_S = 1800


def _run_logged(cmd, timeout: int, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)


@pytest.fixture(scope="module")
def native_engine_test(tmp_path_factory) -> Path:
    """Builds tests/native once (needs CMake, a C++20 compiler and QNN_SDK_ROOT)."""
    import shutil

    cmake = shutil.which("cmake")
    if cmake is None:
        pytest.skip("CMake not found: it builds the native engine tests (tests/native)")
    sdk = os.environ.get("QNN_SDK_ROOT", "").strip().strip('"')  # tolerate set QNN_SDK_ROOT="..."
    if not sdk or not (Path(sdk) / "include" / "QNN" / "QnnTypes.h").is_file():
        pytest.skip("set QNN_SDK_ROOT to a QNN/QAIRT SDK to build the native engine tests (tests/native)")
    env = dict(os.environ, QNN_SDK_ROOT=sdk)
    build = tmp_path_factory.mktemp("native_tests")
    steps = (("configure", [cmake, "-S", str(NATIVE_DIR), "-B", str(build)]),
             ("build", [cmake, "--build", str(build), "--config", "Release", "--parallel"]))
    for step, cmd in steps:
        res = _run_logged(cmd, NATIVE_BUILD_TIMEOUT_S, env=env)
        if res.returncode != 0:
            log = (res.stdout + res.stderr)[-6000:]
            if step == "configure" and "CMAKE_CXX_COMPILER" in log:
                pytest.skip("CMake found no C++ compiler for the native engine tests (tests/native)")
            pytest.fail(f"native engine tests: CMake {step} failed\n{log}")
    exe_name = NATIVE_EXE + (".exe" if sys.platform == "win32" else "")
    for candidate in (build / "Release" / exe_name, build / exe_name):
        if candidate.is_file():
            return candidate
    pytest.fail(f"native engine tests: {exe_name} not found under {build}")


def _run_native(exe: Path, case: str, zero_copy: bool) -> None:
    env = dict(os.environ)
    if zero_copy:
        env.pop(ZERO_COPY_ENV, None)  # default: on
    else:
        env[ZERO_COPY_ENV] = "0"
    res = _run_logged([str(exe), case], 300, env=env)
    assert res.returncode == 0, (f"{exe.name} {case} failed ({res.returncode})\n"
                                 f"--- stdout ---\n{res.stdout[-6000:]}\n--- stderr ---\n{res.stderr[-4000:]}")


@pytest.mark.parametrize("zero_copy", [True, False], ids=["zero_copy", "copy"])
def test_engine_dynamic_output_shapes(native_engine_test: Path, zero_copy: bool) -> None:
    """Outputs whose shape changes between calls (100 -> 40 -> 100 ... elements) come back with exactly the
    elements of each call, and no buffer smaller than the tensor's dataSize is ever bound to an output."""
    _run_native(native_engine_test, "dynamic-output", zero_copy)


@pytest.mark.parametrize("zero_copy", [True, False], ids=["zero_copy", "copy"])
def test_engine_inference_timings(native_engine_test: Path, zero_copy: bool) -> None:
    """The per-call InferenceTimings add up, a failed call reports none, and the QNN profile events are
    found at every level of the event tree (first and shallowest of a type wins; NODE events are skipped)."""
    _run_native(native_engine_test, "timings", zero_copy)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--child", action="store_true", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", choices=["float", "native"], default="float")
    ap.add_argument("--model", required=True)
    ap.add_argument("--runtime", default="HTP")
    ap.add_argument("--proc", action="store_true")
    sys.exit(_child(ap.parse_args()))
