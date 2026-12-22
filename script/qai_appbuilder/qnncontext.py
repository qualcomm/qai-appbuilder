
#=============================================================================
#
# Copyright (c) 2023, Qualcomm Innovation Center, Inc. All rights reserved.
#
# SPDX-License-Identifier: BSD-3-Clause
#
#=============================================================================
"""
QNN context wrappers for qai_appbuilder.

Runtime libraries (QnnHtp.dll, QnnSystem.dll, QnnHtpV*Stub.dll,
libQnnHtpV*Skel.so, ...) are bundled inside this package's ``libs/``
directory and are resolved automatically at runtime. Callers normally do
not need to specify a libs path; passing one explicitly is also supported
for advanced use cases (e.g. pointing at a custom QNN SDK build).
"""
import os
import sys
import functools
import time
import copy
import hashlib
import contextlib
import json
import shutil
import numpy as np
from qai_appbuilder import appbuilder

QNN_SYSTEM_LIB = "QnnSystem.dll"
QNN_LIB_EXT = ".dll"
QNN_LIB_PRE = ""
PATH_SLASH = "\\"
if sys.platform.startswith('linux'):
    QNN_SYSTEM_LIB = "libQnnSystem.so"
    QNN_LIB_EXT = ".so"
    QNN_LIB_PRE = "lib"
    PATH_SLASH = "/"

g_backend_lib_path = "None"
g_system_lib_path = "None"
g_runtime = None
g_base_path = os.path.dirname(os.path.abspath(__file__))
# Prepend/append the package dir to PATH using the platform separator (';' on
# Windows, ':' on Linux) so the spawned QAIAppSvc service binary is found.
_path_env = os.getenv('PATH')
g_base_path = (_path_env if _path_env else "") + os.pathsep + g_base_path + os.pathsep
# ---------------------------------------------------------------------------
# Active-context registry & fork safety (see GitHub issue #109)
# ---------------------------------------------------------------------------
# Python's ``del`` and ``gc.collect()`` provide no deterministic, idempotent
# resource release for the underlying C++ QNN contexts. In addition, on Linux
# ``multiprocessing`` defaults to ``fork()``, which clones all unreleased C++
# context state (HTP device handles, backend library handles, the internal
# model map, the QAIAppSvc IPC channel, ...) into the child process where those
# handles are invalid.
#
# To make lifecycle management safe we:
#   1. Track every live context object in a weak registry.
#   2. Expose a module-level ``release_all()`` that deterministically releases
#      every registered context. This is an OPT-IN helper the caller may invoke
#      explicitly; it is intentionally NOT wired to any fork handler.
#
# NOTE (issue #122): earlier revisions registered an ``os.register_at_fork``
# handler to "clean up" around ``fork()``. Both variants proved harmful and are
# deliberately NOT used:
#   * ``before=release_all`` drains the *parent's* live contexts on every fork,
#     so a caller that keeps a context across a fork loses it ("context has
#     been released").
#   * ``after_in_child`` that nulls ``m_context`` drops the last Python ref in
#     the child, which fires the pybind ``QNNContext`` destructor -> C++
#     ``ModelDestroy`` in the child. Because the child inherited the parent's
#     fastRPC/DSP session fds via ``fork()``, that tears down the DSP session
#     the parent is still using and the parent's next inference fails with
#     ``skelExecute ... err 1003``.
# A plain forked child that never touches QNN and exits via ``os._exit()`` skips
# C++ destructors entirely, so leaving the contexts untouched across a fork is
# the correct behavior.
#
# --------------------------------------------------------------------------
# Recommended patterns for concurrent / multi-process QNN usage
# --------------------------------------------------------------------------
# 1) Multi-threading (preferred for "front-end thread + inference thread"):
#    a single QNNContext's Inference() may be called repeatedly, sequentially,
#    from ONE dedicated worker thread while other Python threads (e.g. a GUI
#    main thread) keep running. The pybind layer releases the GIL for the
#    duration of the blocking C++ call (see issue #97 fix), so this pattern
#    does not block unrelated Python work. Two threads must NOT call
#    Inference() concurrently on two different QNNContext objects — that is a
#    separate, still-unsupported case due to QNN backend internal
#    characteristics (see issue #97 discussion), not something GIL release
#    changes.
#
#         ctx = QNNContext(model_name=..., model_path=...)
#         worker = threading.Thread(target=lambda: ctx.Inference(data))
#         worker.start()          # main thread stays responsive
#         worker.join()
#
# 2) Multi-process split (e.g. front-end process + back-end inference
#    process): fork() the child BEFORE any process in the tree has
#    initialized QNN (i.e. before the first QNNContext() / QNNConfig.Config()
#    call). Each process then creates and owns its own QNNContext
#    independently - this is fully supported and imposes no restriction.
#
#         if os.fork() == 0:
#             ctx = QNNContext(...)   # child's own context - always safe
#             ...
#         else:
#             ctx = QNNContext(...)   # parent's own context - always safe
#             ...
#
#    Calling fork() AFTER a process has already initialized QNN, and then
#    trying to use/create QNN contexts in the child, is explicitly
#    UNDEFINED BEHAVIOR: the child inherits FastRPC/DSP session file
#    descriptors and backend library static state from the parent, and no
#    safe way to rebuild independent QNN state in that child exists today
#    (see issue #97; a raw dlopen() on the same .so returns the parent's
#    already-loaded instance, not a fresh one). Do not rely on it working,
#    even if the code above did not raise.
#
# Child processes that themselves want to use QNN should create their own
# contexts (and may call ``release_all()`` first if desired).
import threading
import weakref

_active_contexts = weakref.WeakSet()
_active_contexts_lock = threading.RLock()


def _register_context(ctx):
    """Register a live context so it can be released deterministically."""
    with _active_contexts_lock:
        _active_contexts.add(ctx)


def _unregister_context(ctx):
    """Remove a context from the active registry (best-effort)."""
    with _active_contexts_lock:
        _active_contexts.discard(ctx)


def release_all():
    """Deterministically release every live QNN/Genie context.

    This drains the active-context registry and calls ``release()`` on each
    registered object. It is safe to call multiple times (each ``release()``
    is idempotent). It is an explicit, opt-in helper - it is NOT registered as
    a fork handler (see the note above for why automatic fork-time cleanup was
    removed).
    """
    with _active_contexts_lock:
        contexts = list(_active_contexts)
    for ctx in contexts:
        try:
            ctx.release()
        except Exception as e:  # never let cleanup raise
            print(f"[WARN] release_all: failed to release a context: {e}")


# ---------------------------------------------------------------------------
# Per-call timing snapshots (GetLastTimings / Benchmark)
# ---------------------------------------------------------------------------
def _elapsed_us(t0_ns: int, t1_ns: int) -> int:
    """Microseconds between two time.perf_counter_ns() readings."""
    return max(0, int((t1_ns - t0_ns) // 1000))


class _TimingStore:
    """Per-context store of timing snapshots, one per finished call.

    A snapshot is a plain dict that is never modified after ``commit()``; ``last()`` hands out a deep
    copy, so a caller can neither change what is stored nor see a half-written entry. Every call gets
    a ``request_id`` from ``begin()``; when calls finish out of order the one that started last is kept.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._started = 0
        self._last = None

    def begin(self) -> int:
        with self._lock:
            self._started += 1
            return self._started

    @property
    def calls_started(self) -> int:
        with self._lock:
            return self._started

    def commit(self, snapshot: dict) -> None:
        with self._lock:
            if self._last is None or snapshot["request_id"] > self._last["request_id"]:
                self._last = snapshot

    def last(self):
        with self._lock:
            return copy.deepcopy(self._last) if self._last is not None else None


def _flatten_timings(snap: dict) -> dict:
    """Numeric metrics of one snapshot as a flat {name: value} dict (profile events get a prefix)."""
    flat = {}
    for key, value in snap.items():
        if key in ("request_id", "ok") or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            flat[key] = value
    profile = snap.get("profile")
    if isinstance(profile, dict):
        for group in ("qnn", "htp"):
            for key, value in (profile.get(group) or {}).items():
                if isinstance(value, (int, float)):
                    flat[f"{group}_{key}"] = value
        if isinstance(profile.get("read_us"), (int, float)):
            flat["profile_read_us"] = profile["read_us"]
    return flat


def _distribution(values) -> dict:
    a = np.asarray(values, dtype=np.float64)
    return {
        "n": int(a.size),
        "mean": float(a.mean()),
        "std": float(a.std()),
        "min": float(a.min()),
        "p50": float(np.percentile(a, 50)),
        "p90": float(np.percentile(a, 90)),
        "p99": float(np.percentile(a, 99)),
        "max": float(a.max()),
    }


def _new_qnn_context(args, profiling):
    """``appbuilder.QNNContext(*args)``, with a QNN profiling level of its own when ``profiling`` is not None.

    The level is a constructor argument of the native context and applies to that model only. The
    process-wide level (``QNNConfig.Config(profiling_level=...)`` / ``ProfilingLevel.SetProfilingLevel()``)
    is neither read nor changed, so contexts that other threads create at the same time cannot pick it up.
    """
    if profiling is None:
        return appbuilder.QNNContext(*args)
    return appbuilder.QNNContext(*args, ProfilingLevel.Parse(profiling))



def timer(func):
    @functools.wraps(func)
    def wrapper_timer(*args, **kwargs):
        tic = time.perf_counter()
        value = func(*args, **kwargs)
        toc = time.perf_counter()
        elapsed_time = toc - tic
        print(f"Elapsed time: {elapsed_time:0.4f} seconds")
        return value
    return wrapper_timer


def reshape_input(input):
    for i in range(len(input)):
        try:
            input[i] = input[i].reshape(-1,)
        except (ValueError, TypeError, IndexError, AttributeError) as e:
            print(f"reshape {input[i]} error:{e}")
    return input


def reshape_output(output, outputshape_list):
    for i in range(len(output)):
        try:
            output[i] = output[i].reshape(outputshape_list[i])
        except (ValueError, TypeError, IndexError) as e:
            print(f"reshape {outputshape_list[i]} error:{e}")
    return output

def _onnx_dtype_to_simple(dtype_str: str) -> str:
    s = str(dtype_str or "").lower()
    if "float16" in s:
        return "float16"
    if "float" in s:
        return "float32"
    if "uint64" in s:
        return "uint64"
    if "int64" in s:
        return "int64"
    if "uint32" in s:
        return "uint32"
    if "int32" in s:
        return "int32"
    if "uint16" in s:
        return "uint16"
    if "int16" in s:
        return "int16"
    if "uint8" in s:
        return "uint8"
    if "int8" in s:
        return "int8"
    if "bool" in s:
        return "bool"
    return "float32"


def _onnx_simple_to_np_dtype(dtype_name: str):
    name = str(dtype_name or "").lower()
    mapping = {
        "float16": np.float16,
        "fp16": np.float16,
        "float32": np.float32,
        "fp32": np.float32,
        "float": np.float32,
        "int8": np.int8,
        "uint8": np.uint8,
        "int16": np.int16,
        "uint16": np.uint16,
        "int32": np.int32,
        "uint32": np.uint32,
        "int64": np.int64,
        "uint64": np.uint64,
        "bool": np.bool_,
    }
    return mapping.get(name, np.float32)


class OnnxRuntimeContext:
    """ONNX Runtime backend used when model_path points to *.onnx."""

    def __init__(self, model_name: str, model_path: str, use_cpu: bool, strict_npu=None):
        """
        Args:
            use_cpu: True: run on the CPU execution provider.
            strict_npu: True: never run on the CPU. A missing QNN execution provider, a missing NPU
                device, a failed NPU session or a graph that needs the CPU execution provider raises
                RuntimeError instead of silently falling back; cannot be combined with use_cpu=True.
                None: follow the environment variable ``QAI_ORTQNN_STRICT_NPU`` (default off), which
                is only a default: an explicit use_cpu=True takes precedence over it.
        """
        import importlib
        import platform

        try:
            # qai_appbuilder.onnxwrapper may have already registered itself as
            # "onnxruntime". For true ONNX execution here, force-load the real
            # onnxruntime package.
            mod = sys.modules.get("onnxruntime")
            if mod is not None and str(getattr(mod, "__name__", "")).startswith("qai_appbuilder.onnxwrapper"):
                sys.modules.pop("onnxruntime", None)
            ort = importlib.import_module("onnxruntime")
        except Exception as e:
            raise ImportError(
                "onnxruntime is required for .onnx model_path in qai_appbuilder.QNNContext"
            ) from e

        self.model_name = model_name
        self.model_path = model_path
        self._provider_mode = "cpu"
        self._provider_options = {}
        self._timings = _TimingStore()
        if strict_npu is None:
            # The environment variable is a default; an explicit use_cpu=True of the caller wins over it.
            strict_npu = False if use_cpu else self._env_true("QAI_ORTQNN_STRICT_NPU", "0")
        self._strict_npu = bool(strict_npu)
        if self._strict_npu and use_cpu:
            raise ValueError("strict_npu=True and use_cpu=True are mutually exclusive")

        ortq = None
        if not use_cpu:
            try:
                ortq = importlib.import_module("onnxruntime_qnn")
            except Exception as e:
                if self._strict_npu:
                    raise RuntimeError(
                        f"strict_npu: onnxruntime_qnn could not be imported ({e}); "
                        "refusing to run on the CPU."
                    ) from e
                print(f"[OnnxRuntimeContext] Warning: Failed to import onnxruntime_qnn: {e}")
                ortq = None

        self.session = self._create_session(ort, ortq)
        self._inputs = self.session.get_inputs()
        self._outputs = self.session.get_outputs()

    @staticmethod
    def _env_true(name: str, default: str = "0") -> bool:
        v = str(os.environ.get(name, default) or default).strip().lower()
        return v in ("1", "true", "yes", "on")

    @staticmethod
    def _prepend_ld_library_path(path: str) -> None:
        if not path:
            return
        cur = os.environ.get("LD_LIBRARY_PATH", "")
        parts = [x for x in cur.split(":") if x]
        if path not in parts:
            os.environ["LD_LIBRARY_PATH"] = path if not cur else f"{path}:{cur}"

    @staticmethod
    def _context_cache_mode() -> str:
        """How the EPContext cache is used: QAI_ORTQNN_CONTEXT_CACHE = on | auto | off.

        on (default, the behavior before this setting existed): the first run compiles the graph into an
        EPContext cache and later runs load that cache, so a new process does not compile the model again.
        auto: load the graph directly; use the cache only to retry once after the known layout-transform
        error (see QAI_ORTQNN_TRY_CONTEXT_CACHE).
        off: never create or load an EPContext cache.
        """
        raw = os.environ.get("QAI_ORTQNN_CONTEXT_CACHE", "")
        v = str(raw or "").strip().lower()
        if v in ("", "1", "true", "yes", "on", "always"):
            return "on"
        if v in ("0", "false", "no", "off", "never"):
            return "off"
        if v == "auto":
            return "auto"
        print(f"[OnnxRuntimeContext] Warning: ignoring QAI_ORTQNN_CONTEXT_CACHE={raw!r} (use on, auto or off)")
        return "on"

    @staticmethod
    def _apply_session_tuning(so) -> None:
        """Optional ORT thread settings from QAI_ORTQNN_INTRA_OP_THREADS / QAI_ORTQNN_INTER_OP_THREADS.

        Unset (the default) leaves ORT's own defaults untouched.
        """
        for env_name, attr in (("QAI_ORTQNN_INTRA_OP_THREADS", "intra_op_num_threads"),
                               ("QAI_ORTQNN_INTER_OP_THREADS", "inter_op_num_threads")):
            raw = os.environ.get(env_name)
            if raw is None or not str(raw).strip():
                continue
            try:
                n = int(str(raw).strip())
                if n < 0:
                    raise ValueError(raw)
            except ValueError:
                print(f"[OnnxRuntimeContext] Warning: ignoring {env_name}={raw!r} (need an integer >= 0)")
                continue
            setattr(so, attr, n)

    # ------------------------------------------------------------------
    # EPContext cache: one directory per model and settings (see _context_cache_entry)
    # ------------------------------------------------------------------
    _CACHE_FORMAT = 1                      # bump when the layout or the key of an entry changes
    _CACHE_DIR_NAME = "qai_ortqnn_cache"
    _CACHE_META_NAME = "cache_meta.json"

    @staticmethod
    def _stable(value):
        """A JSON value that is the same in every process (never an object repr with an address in it)."""
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        name = getattr(value, "name", None)    # enum members
        if isinstance(name, str):
            return name
        try:
            return sorted((str(k), OnnxRuntimeContext._stable(v)) for k, v in dict(value).items())
        except Exception:
            return type(value).__name__

    @staticmethod
    def _file_fingerprint(path):
        """[path, size, mtime_ns] of a file; [path] when it cannot be read, [] without a path."""
        if not path:
            return []
        p = os.path.normcase(os.path.abspath(str(path)))
        try:
            st = os.stat(p)
        except OSError:
            return [p]
        return [p, st.st_size, st.st_mtime_ns]

    @staticmethod
    def _dist_version(*names) -> str:
        """Installed version of the first of these distributions that exists ('' when none does)."""
        try:
            from importlib import metadata
        except ImportError:
            return ""
        for name in names:
            try:
                return str(metadata.version(name))
            except Exception:
                continue
        return ""

    @staticmethod
    def _soc_fingerprint():
        """What identifies this SoC without loading anything: a compiled QNN context only loads on the NPU
        generation it was compiled for."""
        import platform
        parts = [sys.platform, platform.machine()]
        if sys.platform.startswith("win"):
            parts.append(os.environ.get("PROCESSOR_IDENTIFIER", ""))
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                    r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                    parts.append(str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip())
            except (ImportError, OSError):
                parts.append("")
        else:
            for p in ("/sys/devices/soc0/soc_id", "/sys/devices/soc0/machine", "/sys/devices/soc0/family",
                      "/proc/device-tree/model"):
                try:
                    with open(p, "rb") as fh:
                        parts.append(fh.read(256).decode("utf-8", "replace").strip("\x00\r\n "))
                except OSError:
                    parts.append("")
        return parts

    @classmethod
    def _device_fingerprint(cls, device):
        """Identity of the chosen OrtEpDevice: vendor, ids and the metadata ORT reports for it."""
        def attr(obj, name):
            try:
                return getattr(obj, name, None)
            except Exception:
                return None

        hw = attr(device, "device")
        return [cls._stable(attr(device, "ep_vendor")), cls._stable(attr(device, "ep_metadata")),
                cls._stable(attr(hw, "type")), cls._stable(attr(hw, "vendor")), cls._stable(attr(hw, "vendor_id")),
                cls._stable(attr(hw, "device_id")), cls._stable(attr(hw, "metadata"))]

    def _context_cache_entry(self, ort, ortq, device, backend_path) -> dict:
        """Where the EPContext cache of this model *and* these settings lives.

        Each entry is a directory ``<cache dir>/qai_ortqnn_cache/<model stem>_<key>/`` that holds the context
        model, the context binary the QNN EP writes next to it, and ``cache_meta.json``, which is written last
        and marks the entry complete. The key covers what changes the compiled context or whether it still
        loads: the model file (path, size, mtime), the onnxruntime / onnxruntime_qnn versions (taken from the
        installed distributions when a module has no ``__version__``), the QNN EP and QNN backend libraries
        (path, size, mtime: they change with the QAIRT version even without version metadata), the provider
        options, the NPU device ORT reports and the SoC. Cache dir: QAI_ORTQNN_CACHE_DIR, default the model's
        own directory. (Files next to a model, e.g. external weight data, are not part of the key.)
        """
        model_fp = self._file_fingerprint(self.model_path)
        try:
            ep_library = ortq.get_library_path() if hasattr(ortq, "get_library_path") else None
        except Exception:
            ep_library = None
        runtime = [
            str(getattr(ort, "__version__", "") or self._dist_version("onnxruntime", "onnxruntime-qnn")),
            str(getattr(ortq, "__version__", "") or self._dist_version("onnxruntime-qnn", "onnxruntime_qnn")),
            self._file_fingerprint(ep_library),
            self._file_fingerprint(backend_path),
        ]
        key_src = {
            "format": self._CACHE_FORMAT,
            "model": model_fp,
            "runtime": runtime,
            "provider_options": sorted([str(k), str(v)] for k, v in self._provider_options.items()),
            "device": self._device_fingerprint(device),
            "soc": self._soc_fingerprint(),
        }
        blob = json.dumps(key_src, sort_keys=True, default=lambda o: type(o).__name__)
        key = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
        stem = os.path.splitext(os.path.basename(self.model_path))[0]
        root = os.environ.get("QAI_ORTQNN_CACHE_DIR", "").strip() or os.path.dirname(os.path.abspath(self.model_path))
        entry_dir = os.path.join(root, self._CACHE_DIR_NAME, f"{stem}_{key}")
        return {
            "key": key,
            "dir": entry_dir,
            "ctx": os.path.join(entry_dir, f"{stem}_ctx.onnx"),
            "meta": os.path.join(entry_dir, self._CACHE_META_NAME),
            "prefix": f"{stem}_",
            "model_path": os.path.normcase(os.path.abspath(self.model_path)),
            "model": model_fp,
            "runtime": runtime,
        }

    @staticmethod
    def _read_cache_meta(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            return None
        return meta if isinstance(meta, dict) else None

    def _cache_entry_state(self, entry):
        """``(state, reason)`` of the cache entry on disk. Only an entry that is provably unusable is "damaged".

        - ``"absent"``: no entry directory.
        - ``"incomplete"``: a directory without ``cache_meta.json``: it was never committed (the process that wrote
          it died, or is still compiling), so nothing in it can be trusted.
        - ``"damaged"``: ``cache_meta.json`` is not valid JSON or does not describe this entry, the context model is
          missing, or a file that the metadata lists is missing or shorter than recorded (truncated).
        - ``"unreadable"``: ``cache_meta.json`` cannot be read right now (permissions, a lock): nothing is known.
        - ``"ok"``: committed, and every recorded file is there in full. It may still fail to load.
        """
        if not os.path.isdir(entry["dir"]):
            return "absent", ""
        try:
            with open(entry["meta"], "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except FileNotFoundError:
            return "incomplete", "it was never committed (cache_meta.json is missing)"
        except ValueError as e:
            return "damaged", f"cache_meta.json is not valid JSON ({e})"
        except OSError as e:
            return "unreadable", f"cache_meta.json cannot be read ({e})"
        if not isinstance(meta, dict) or meta.get("format") != self._CACHE_FORMAT or meta.get("key") != entry["key"]:
            return "damaged", "cache_meta.json does not describe this entry"
        files = meta.get("files")
        if isinstance(files, dict):
            for name, size in files.items():
                try:
                    actual = os.path.getsize(os.path.join(entry["dir"], str(name)))
                except OSError:
                    return "damaged", f"{name} is missing"
                if not isinstance(size, int) or actual < size:
                    return "damaged", f"{name} is truncated ({actual} of {size} bytes)"
        if not os.path.isfile(entry["ctx"]):
            return "damaged", "the context model is missing"
        return "ok", ""

    @staticmethod
    def _entry_files(entry) -> dict:
        """{path relative to the entry directory: size} of everything the entry holds (except its metadata)."""
        files = {}
        for root, _dirs, names in os.walk(entry["dir"]):
            for name in names:
                path = os.path.join(root, name)
                if path == entry["meta"] or name.endswith(".tmp"):
                    continue
                try:
                    files[os.path.relpath(path, entry["dir"]).replace(os.sep, "/")] = os.path.getsize(path)
                except OSError:
                    continue
        return files

    def _commit_cache_entry(self, entry) -> None:
        """Write cache_meta.json, atomically and last: only from now on the entry counts as complete. It lists the
        files of the entry with their sizes, which is how a missing or truncated file is recognized later."""
        meta = {"format": self._CACHE_FORMAT, "key": entry["key"], "model_path": entry["model_path"],
                "model": entry["model"], "runtime": entry["runtime"], "files": self._entry_files(entry),
                "created": int(time.time())}
        tmp = f"{entry['meta']}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, indent=1)
            os.replace(tmp, entry["meta"])
        except OSError as e:
            print(f"[OnnxRuntimeContext] Warning: could not write {entry['meta']} ({e}); "
                  "the context cache is compiled again next time.")
            with contextlib.suppress(OSError):
                os.remove(tmp)

    @staticmethod
    def _remove_cache_entry(entry) -> None:
        if os.path.isdir(entry["dir"]):
            shutil.rmtree(entry["dir"], ignore_errors=True)

    @staticmethod
    def _set_aside_cache_entry(entry):
        """Rename the entry directory (``<dir>.suspect``) so that a new entry can be compiled while the old one is
        still intact. Returns the new path, or None when it cannot be renamed (e.g. a file is still open)."""
        aside = entry["dir"] + ".suspect"
        try:
            if os.path.isdir(aside):
                shutil.rmtree(aside)        # left over from an earlier run
            os.rename(entry["dir"], aside)
        except OSError:
            return None
        return aside

    @staticmethod
    def _restore_cache_entry(entry, aside) -> None:
        """Put a set-aside entry back: it was not proven bad, so it stays what it was."""
        try:
            os.rename(aside, entry["dir"])
        except OSError as e:
            print(f"[OnnxRuntimeContext] Warning: could not restore the context cache {entry['dir']} ({e}); "
                  f"it is kept at {aside}.")

    def _remove_stale_cache_entries(self, entry) -> None:
        """Delete the other entries of this model file whose model file is not the current one any more (an older
        version of it): they can never be used again. Everything else is kept, because it can still be valid for
        someone: entries of other models, entries for other provider options or devices, entries compiled with
        other onnxruntime / onnxruntime_qnn / QNN libraries (another Python environment may use the same model
        directory), and directories without our metadata."""
        parent = os.path.dirname(entry["dir"])
        try:
            names = os.listdir(parent)
        except OSError:
            return
        for name in names:
            path = os.path.join(parent, name)
            if path == entry["dir"] or not name.startswith(entry["prefix"]) or not os.path.isdir(path):
                continue
            meta = self._read_cache_meta(os.path.join(path, self._CACHE_META_NAME))
            if not meta or meta.get("model_path") != entry["model_path"]:
                continue
            if meta.get("model") != entry["model"]:
                print(f"[OnnxRuntimeContext] Removing context cache of an older version of the model: {path}")
                shutil.rmtree(path, ignore_errors=True)

    def _qnn_session_options(self, ort, device):
        """SessionOptions of a QNN session on ``device`` (thread settings, strict placement, provider options)."""
        so = ort.SessionOptions()
        self._apply_session_tuning(so)
        if self._strict_npu:
            # ORT fails the session instead of assigning a node to the CPU execution provider.
            so.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        # NOTE: We intentionally do NOT disable ORT-level graph optimizations or
        # set enable_htp_graph_finalization_optimization_level here. Doing so
        # prevents ORT's layout transformer from reconciling the
        # com.ms.internal.nhwc nodes the QNN EP inserts. Leaving the defaults in
        # place mirrors the proven yolov8_det-npu.py path.
        so.add_provider_for_devices([device], self._provider_options)
        return so

    def _cached_qnn_session(self, ort, ortq, device, backend_path):
        """QNN session through the EPContext cache: load the committed cache entry, or compile the model into a
        new one.

        A cache entry is deleted only when it is known to be bad:

        - it is incomplete (never committed) or damaged (invalid or foreign metadata, a missing or truncated
          file): it is deleted and compiled again;
        - its files look intact but it fails to load: the failure may have nothing to do with the cache (NPU busy,
          out of memory, ...), so the entry is only set aside, and the model is compiled into a new entry. If that
          works, the old entry was the problem and is deleted; if it does not, the old entry is put back;
        - its metadata cannot be read, or it cannot be set aside: the entry is not touched and the model is
          compiled without a cache this time.
        """
        entry = self._context_cache_entry(ort, ortq, device, backend_path)
        print(f"[OnnxRuntimeContext]ctx_path: {entry['ctx']}")
        state, why = self._cache_entry_state(entry)
        aside = None
        if state == "ok":
            try:
                print(f"[OnnxRuntimeContext]Loading cached context from: {entry['ctx']}")
                return ort.InferenceSession(entry["ctx"], self._qnn_session_options(ort, device))
            except Exception as e:
                aside = self._set_aside_cache_entry(entry)
                if aside is None:
                    print(f"[OnnxRuntimeContext] Warning: the cached context could not be loaded ({e}) and cannot be "
                          "set aside; leaving it as it is and compiling the model without a cache.")
                    return ort.InferenceSession(self.model_path, self._qnn_session_options(ort, device))
                print(f"[OnnxRuntimeContext] Warning: the cached context could not be loaded ({e}). Its files look "
                      "intact, so it is only deleted if the model compiles into a new cache.")
        elif state == "unreadable":
            print(f"[OnnxRuntimeContext] Warning: {why}; leaving the context cache as it is and compiling the "
                  "model without a cache.")
            return ort.InferenceSession(self.model_path, self._qnn_session_options(ort, device))
        elif state != "absent":     # incomplete / damaged: provably not usable
            print(f"[OnnxRuntimeContext] Deleting the unusable context cache {entry['dir']}: {why}")
            self._remove_cache_entry(entry)
        try:
            os.makedirs(entry["dir"], exist_ok=True)
        except OSError as e:
            print(f"[OnnxRuntimeContext] Warning: cannot create the context cache directory {entry['dir']} ({e}); "
                  "compiling the model without a cache.")
            if aside:
                self._restore_cache_entry(entry, aside)
            return ort.InferenceSession(self.model_path, self._qnn_session_options(ort, device))
        so = self._qnn_session_options(ort, device)
        so.add_session_config_entry("ep.context_enable", "1")
        so.add_session_config_entry("ep.context_file_path", entry["ctx"])
        print(f"[OnnxRuntimeContext]Generating context cache at: {entry['ctx']}")
        try:
            sess = ort.InferenceSession(self.model_path, so)
        except Exception:
            self._remove_cache_entry(entry)    # never leave a half-written entry behind
            if aside:
                self._restore_cache_entry(entry, aside)
            raise
        if aside:
            # The model compiles, so the earlier failure was caused by that cache entry: now it is proven bad.
            print(f"[OnnxRuntimeContext] The model compiles without the old context cache; deleting it ({aside}).")
            shutil.rmtree(aside, ignore_errors=True)
        if os.path.isfile(entry["ctx"]):
            self._commit_cache_entry(entry)
            self._remove_stale_cache_entries(entry)
        else:
            print("[OnnxRuntimeContext] Warning: the QNN execution provider wrote no context cache; "
                  "the model is compiled again next time.")
            self._remove_cache_entry(entry)
        return sess

    def _check_placement(self, sess) -> None:
        """strict_npu: a session that only has the CPU execution provider is not an NPU session."""
        if not self._strict_npu:
            return
        providers = list(sess.get_providers())
        if not [p for p in providers if p != "CPUExecutionProvider"]:
            raise RuntimeError(f"strict_npu: the session runs on the CPU only (providers: {providers})")

    @staticmethod
    def _select_backend_path(ortq):
        backend = str(os.environ.get("QAI_ORTQNN_BACKEND", "htp")).strip().lower()
        if backend == "cpu" and hasattr(ortq, "get_qnn_cpu_path"):
            return ortq.get_qnn_cpu_path()
        if backend == "gpu" and hasattr(ortq, "get_qnn_gpu_path"):
            return ortq.get_qnn_gpu_path()
        return ortq.get_qnn_htp_path()

    @staticmethod
    def _model_has_epcontext(model_path):
        """Return True if the ONNX graph already contains an EPContext node.

        Such models are precompiled QNN context wrappers and must be loaded
        directly (never recompiled). Detection reads only the graph structure
        (no external data); any failure conservatively returns False so the
        normal compile path is used.
        """
        try:
            import onnx
            m = onnx.load(model_path, load_external_data=False)
            return any(n.op_type == "EPContext" for n in m.graph.node)
        except Exception:
            return False

    def _build_qnn_session(self, ort, ortq, use_context_cache: bool):
        """Build a single QNN/HTP ORT InferenceSession.

        Mirrors yolov8_det-npu.py::create_session():
          1. Register the onnxruntime_qnn EP library (idempotent).
          2. Discover the QNN OrtEpDevice (NPU/HTP).
          3. Configure SessionOptions with backend_path (+ fp16) and bind the
             QNN device via add_provider_for_devices.

        When ``use_context_cache`` is True we additionally ask the QNN EP to
        compile the graph into an EPContext (.onnx_ctx.onnx) binary, which is
        the documented workaround for the
        "Conv ... com.ms.internal.nhwc ... graph is now invalid" layout-transform
        failure seen with some onnxruntime_qnn builds on raw float32 models.
        """
        # Check if ortq has the required methods
        if not hasattr(ortq, 'get_ep_name'):
            raise RuntimeError(
                "onnxruntime_qnn module does not have 'get_ep_name' method. "
                "This may indicate an incompatible version of onnxruntime_qnn. "
                "Please ensure onnxruntime_qnn is properly installed."
            )
        if not hasattr(ortq, 'get_library_path'):
            raise RuntimeError(
                "onnxruntime_qnn module does not have 'get_library_path' method. "
                "This may indicate an incompatible version of onnxruntime_qnn. "
                "Please ensure onnxruntime_qnn is properly installed."
            )

        # Register the QNN EP library (tolerate repeated registration).
        try:
            ort.register_execution_provider_library(
                ortq.get_ep_name(),
                ortq.get_library_path(),
            )
        except Exception as _e:
            if "already registered" not in str(_e):
                raise

        # Discover QNN OrtEpDevice (prefer the NPU device when available).
        qnn_devices = [
            d for d in ort.get_ep_devices()
            if getattr(d, "ep_name", "") == ortq.get_ep_name()
        ]
        if not qnn_devices:
            raise RuntimeError("No QNN OrtEpDevice discovered after registration")

        def _is_npu(dev):
            try:
                return "NPU" in str(getattr(dev, "device").type).upper()
            except Exception:
                return False

        npu_devices = [d for d in qnn_devices if _is_npu(d)]
        if self._strict_npu and not npu_devices:
            raise RuntimeError(
                "strict_npu: the QNN execution provider exposes no NPU device "
                f"(devices: {[str(getattr(d, 'device', d)) for d in qnn_devices]})"
            )
        chosen_device = npu_devices[0] if npu_devices else qnn_devices[0]

        backend_path = self._select_backend_path(ortq)
        self._provider_options = {
            "backend_path": backend_path,
        }

        if self._env_true("QAI_ORTQNN_ENABLE_HTP_FP16", "1"):
            self._provider_options["enable_htp_fp16_precision"] = "1"

        print(f"[OnnxRuntimeContext]use_context_cache: {use_context_cache}")
        if self._model_has_epcontext(self.model_path):
            # The model is ALREADY a precompiled EPContext wrapper (its graph
            # contains an EPContext node pointing at a QNN *_qairt_context.bin).
            # Do NOT set ep.context_enable / ep.context_file_path here: asking the
            # QNN EP to *recompile* an already-compiled context makes it return a
            # NULL EPContext node ("OrtEp::Compile() returned a NULL EPContext
            # node"), after which the CPU fallback cannot run the QNN-sourced
            # EPContext node. Just load it directly and let the QNN EP consume
            # the embedded/adjacent context binary.
            print("[OnnxRuntimeContext] Model is already an EPContext graph; "
                  "loading precompiled QNN context directly (no recompile).")
            return ort.InferenceSession(self.model_path, self._qnn_session_options(ort, chosen_device))
        if use_context_cache:
            # Compile/serialize the QNN HTP graph into an EPContext binary once; later runs load the
            # prebuilt context instead of re-partitioning and compiling the float32 graph. The entry
            # is keyed over the model and the settings (see _context_cache_entry).
            return self._cached_qnn_session(ort, ortq, chosen_device, backend_path)
        return ort.InferenceSession(self.model_path, self._qnn_session_options(ort, chosen_device))

    def _cpu_session(self, ort):
        so = ort.SessionOptions()
        self._apply_session_tuning(so)
        return ort.InferenceSession(self.model_path, sess_options=so, providers=["CPUExecutionProvider"])

    def _create_session(self, ort, ortq):
        """Create an ORT InferenceSession, preferring the QNN HTP (NPU) backend.

        Strategy:
          1. Create the QNN/HTP session. By default (QAI_ORTQNN_CONTEXT_CACHE=on) this goes through the
             EPContext cache: the first run compiles the model into it, later runs load it. With auto /
             off the model is loaded directly.
          2. auto only: if that fails with the known layout-transform error, retry once
             using the EPContext precompile workaround.
          3. Fall back to CPUExecutionProvider on any remaining failure, unless
             strict_npu is set: then RuntimeError is raised instead.
        """
        strict = self._strict_npu
        if ortq is None:
            if strict:
                raise RuntimeError("strict_npu: onnxruntime_qnn is not available; refusing to run on the CPU.")
            self._provider_mode = "cpu"
            self._provider_options = {}
            print(f"[OnnxRuntimeContext] Running on CPU. ")
            return self._cpu_session(ort)

        cache_mode = self._context_cache_mode()
        first_uses_cache = cache_mode == "on"
        last_exc = None

        # Attempt 1: QNN/HTP session (through the EPContext cache unless the mode is auto / off).
        try:
            sess = self._build_qnn_session(ort, ortq, use_context_cache=first_uses_cache)
            self._check_placement(sess)
            self._provider_mode = "qnn-htp"
            print(f"[OnnxRuntimeContext]Running on HTP (NPU). "
                  f"Active providers: {sess.get_providers()}")
            return sess
        except Exception as e:
            last_exc = e
            err = str(e)
            print(f"[OnnxRuntimeContext] QNN/HTP session failed: {err}")

            # Check for x86 emulation errors on ARM64 systems
            if "0xc000026f" in err or "x86 emulation" in err.lower() or "internal error" in err.lower():
                print("[OnnxRuntimeContext] ERROR: x86 emulation subsystem error detected!")
                print("[OnnxRuntimeContext] This may indicate an incompatible onnxruntime_qnn build")
                print("[OnnxRuntimeContext] for your ARM64 system (Windows on Snapdragon).")
                if strict:
                    raise RuntimeError(f"strict_npu: no NPU session for {self.model_path}: {err}") from e
                print("[OnnxRuntimeContext] Falling back to CPU execution.")
                self._provider_mode = "cpu"
                self._provider_options = {}
                return self._cpu_session(ort)

            # Attempt 2 (mode auto): EPContext precompile workaround for the layout-transform
            # bug ("com.ms.internal.nhwc ... graph is now invalid"). Mode on already used it.
            if ("com.ms.internal.nhwc" in err or "graph is now invalid" in err) and \
               cache_mode == "auto" and self._env_true("QAI_ORTQNN_TRY_CONTEXT_CACHE", "1"):
                try:
                    print("[OnnxRuntimeContext] Retrying with EPContext precompile "
                          "(ep.context_file_path) workaround ...")
                    sess = self._build_qnn_session(ort, ortq, use_context_cache=True)
                    self._check_placement(sess)
                    self._provider_mode = "qnn-htp"
                    print(f"[OnnxRuntimeContext]Running on HTP (NPU) via EPContext. "
                          f"Active providers: {sess.get_providers()}")
                    return sess
                except Exception as e2:
                    last_exc = e2
                    print(f"[OnnxRuntimeContext] EPContext workaround also failed: {e2}")
                    print("[OnnxRuntimeContext] This onnxruntime_qnn build cannot run "
                          "this raw float32 ONNX graph on the HTP. Use a QNN-optimized "
                          "(e.g. Olive QnnPreprocess) or quantized ONNX model, or a "
                          "compiled .bin model, to execute on the NPU.")

        if strict:
            raise RuntimeError(
                f"strict_npu: could not create an NPU session for {self.model_path}; "
                f"CPU fallback is disabled. Last error: {last_exc}"
            ) from last_exc

        # Fallback: CPU.
        self._provider_mode = "cpu"
        self._provider_options = {}
        sess = self._cpu_session(ort)
        print(f"[OnnxRuntimeContext]Running on CPU. "
              f"Active providers: {sess.get_providers()}")
        return sess

    def _shape_list(self, shape):
        out = []
        for d in list(shape or []):
            try:
                out.append(int(d))
            except Exception:
                out.append(-1)
        return out

    def _prepare_input(self, value, expected_shape, expected_dtype):
        arr = np.asarray(value)

        target_dtype = _onnx_simple_to_np_dtype(expected_dtype)
        if arr.dtype != target_dtype:
            arr = arr.astype(target_dtype, copy=False)

        if arr.ndim <= 1 and expected_shape:
            concrete = [d for d in expected_shape if isinstance(d, int) and d > 0]
            if len(concrete) == len(expected_shape):
                expected_size = 1
                for d in concrete:
                    expected_size *= d
                if expected_size == arr.size:
                    arr = arr.reshape(expected_shape)

        return np.ascontiguousarray(arr)

    def _run(self, input):
        """One inference: (outputs, timing snapshot of exactly this call); the snapshot is also recorded."""
        rid = self._timings.begin()
        t0 = time.perf_counter_ns()
        if isinstance(input, dict):
            feed = {}
            for i in self._inputs:
                if i.name not in input:
                    raise ValueError(f"Missing input: {i.name}")
                shp = self._shape_list(i.shape)
                dt = _onnx_dtype_to_simple(i.type)
                feed[i.name] = self._prepare_input(input[i.name], shp, dt)
        else:
            if len(input) != len(self._inputs):
                raise ValueError(
                    f"Input count mismatch: got {len(input)}, expected {len(self._inputs)}"
                )
            feed = {}
            for idx, i in enumerate(self._inputs):
                shp = self._shape_list(i.shape)
                dt = _onnx_dtype_to_simple(i.type)
                feed[i.name] = self._prepare_input(input[idx], shp, dt)

        t1 = time.perf_counter_ns()
        output = self.session.run([o.name for o in self._outputs], feed)
        t2 = time.perf_counter_ns()
        # ORT does not break the run down further: session_run_us covers input binding, execution on
        # the selected provider and output allocation.
        snap = {
            "request_id": rid,
            "ok": True,
            "mode": "onnxruntime",
            "provider_mode": self._provider_mode,
            "wall_us": _elapsed_us(t0, t2),
            "input_prep_us": _elapsed_us(t0, t1),
            "session_run_us": _elapsed_us(t1, t2),
        }
        self._timings.commit(snap)
        return output, snap

    def Inference(self, input, *args):
        return self._run(input)[0]

    def InferenceTimed(self, input, *args):
        """Inference() that also returns the timing snapshot of exactly this call: ``(outputs, timings)``."""
        output, snap = self._run(input)
        return output, copy.deepcopy(snap)

    def GetLastTimings(self):
        """Timing snapshot (dict) of the most recently finished Inference(), or None (one calling thread;
        with several use InferenceTimed())."""
        return self._timings.last()

    def getInputShapes(self, graph_index: int = 0):
        return [self._shape_list(i.shape) for i in self._inputs]

    def getOutputShapes(self, graph_index: int = 0):
        return [self._shape_list(o.shape) for o in self._outputs]

    def getInputDataType(self, graph_index: int = 0):
        return [_onnx_dtype_to_simple(i.type) for i in self._inputs]

    def getOutputDataType(self, graph_index: int = 0):
        return [_onnx_dtype_to_simple(o.type) for o in self._outputs]

    def getGraphName(self, graph_index: int = 0):
        return self.model_name

    def getInputName(self, graph_index: int = 0):
        return [i.name for i in self._inputs]

    def getOutputName(self, graph_index: int = 0):
        return [o.name for o in self._outputs]

    def getProfilingEvent(self, eventType):
        return {}

    def getProviderMode(self):
        """Return 'qnn-htp' when running on the QNN/HTP NPU, or 'cpu'."""
        return self._provider_mode

    def release(self):
        """Release the underlying ORT InferenceSession (idempotent)."""
        sess = getattr(self, "session", None)
        if sess is not None:
            self.session = None
            del sess

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()
        return False


class LogLevel:
    ERROR = 1
    WARN = 2
    INFO = 3
    VERBOSE = 4
    DEBUG = 5

    @staticmethod
    def SetLogLevel(log_level, log_path):
        appbuilder.set_log_level(log_level, log_path)


class ProfilingLevel:
    """
    file:///C:/Qualcomm/AIStack/QNN/2.19.0.240124/docs/QNN/general/htp/htp_backend.html?highlight=rpc_control_latency#qnn-htp-profiling
    """
    OFF = 0
    BASIC = 1
    DETAILED = 2
    INVALID = 3

    @staticmethod
    def SetProfilingLevel(profiling_level):
        """Process-wide QNN profiling level of the contexts created afterwards without their own ``profiling=``.

        It is read once, when a model is loaded; a context created with ``profiling=`` neither reads nor
        changes it. Set it before creating those contexts: a model that another thread loads at the same
        moment gets either the old or the new level.
        """
        appbuilder.set_profiling_level(profiling_level)

    @staticmethod
    def Parse(value) -> int:
        """Level from a name ("off" / "basic" / "detailed", any case), a ProfilingLevel value, or None (off)."""
        if value is None:
            return ProfilingLevel.OFF
        if isinstance(value, str):
            names = {"off": ProfilingLevel.OFF, "none": ProfilingLevel.OFF,
                     "basic": ProfilingLevel.BASIC, "detailed": ProfilingLevel.DETAILED}
            key = value.strip().lower()
            if key not in names:
                raise ValueError(f"unknown profiling level {value!r}; use 'off', 'basic' or 'detailed'")
            return names[key]
        if isinstance(value, bool) or int(value) not in (ProfilingLevel.OFF, ProfilingLevel.BASIC, ProfilingLevel.DETAILED):
            raise ValueError(f"unknown profiling level {value!r}; use 'off', 'basic' or 'detailed'")
        return int(value)


class Runtime:
    """Available runtimes for model execution on Qualcomm hardware."""
    CPU = "Cpu"
    HTP = "Htp"
    GPU = "Gpu"


class DataType:
    """Available runtimes for model execution on Qualcomm hardware."""
    FLOAT = "float"
    NATIVE = "native"


class PerfProfile:
    """
    Set the HTP perf profile.
    file:///C:/Qualcomm/AIStack/QNN/2.19.0.240124/docs/QNN/general/htp/htp_backend.html?highlight=rpc_control_latency#qnn-htp-performance-infrastructure-api

    .. note::
        The per-call ``perf_profile`` argument of ``Inference()`` is accepted for
        backward compatibility but has no effect (in earlier builds, up to the first 2.51.40
        release, it was applied and overrode a global profile). A non-DEFAULT value logs
        one WARN per process, visible only at log level WARN or higher. Use
        ``SetPerfProfileGlobal()`` / ``RelPerfProfileGlobal()`` and pass DEFAULT.
    """
    DEFAULT             = "default"     # not change the perf profile.
    HIGH_PERFORMANCE    = "high_performance"
    BURST               = "burst"

    @staticmethod
    def SetPerfProfileGlobal(perf_profile):
        """
        Set the perf profile globally. We can set HTP to 'burst' and keep it for running inference several times, the use RelPerfProfileGlobal to reset it.
        Keep the 'perf_profile' parameter of 'Inference()' as 'PerfProfile.DEFAULT' for QNNContext & QNNContextProc.
        Call it after QNNConfig.Config(); before Config() it does nothing. A call made before the first model is
        loaded is recorded and applied on load. (Earlier builds, up to the first 2.51.40 release: such a call is ignored, and a non-DEFAULT
        per-call value overwrites this global setting.)
        """
        global g_runtime
        if g_runtime == Runtime.GPU:
            return
        if g_runtime is None:
            return
        try:
            appbuilder.set_perf_profile(perf_profile)
        except Exception as e:
            print(f"[WARN] Failed to set perf profile: {e}")

    @staticmethod
    def RelPerfProfileGlobal():
        """
        Release the perf profile which set by function SetPerfProfileGlobal().
        """
        global g_runtime
        if g_runtime == Runtime.GPU:
            return
        if g_runtime is None:
            return
        try:
            appbuilder.rel_perf_profile()
        except Exception as e:
            print(f"[WARN] Failed to release perf profile: {e}")


class OutputPool:
    """
    Control the output buffer pool used by ``QNNContext.Inference()``.

    Output arrays of 256 KB or more are taken from a process-wide pool. When an array is
    garbage-collected its memory goes back to the pool instead of to the OS, so the next
    inference does not pay the page-fault cost again (this matters for large outputs such as LLM
    logits). The trade-off: up to ``GetLimitMB()`` MB (default 256) of released output memory can
    stay allocated in the process after the arrays are gone.

    - The pool is enabled by default. Set the environment variable
      ``QAI_APPBUILDER_OUTPUT_POOL_MB`` before the first inference (``0`` disables it), or call
      ``SetLimitMB()`` at runtime.
    - Idle memory is also released whenever a model is destroyed.
    - ``QNNContextProc`` (separate-process models) does not use the pool.
    """

    @staticmethod
    def Trim():
        """Free all idle pool memory now (arrays still in use are not affected)."""
        appbuilder.output_pool_trim()

    @staticmethod
    def SetLimitMB(mb):
        """
        Set the maximum idle pool size in MB; 0 disables pooling. Idle memory above the new limit
        is freed immediately. Returns the previous limit in MB.
        """
        mb = int(mb)
        if mb < 0:
            raise ValueError("OutputPool.SetLimitMB: mb must be >= 0")
        return appbuilder.output_pool_set_limit_mb(mb)

    @staticmethod
    def GetLimitMB():
        """Return the maximum idle pool size in MB."""
        return appbuilder.output_pool_get_limit_mb()

    @staticmethod
    def GetIdleBytes():
        """Return the number of bytes currently held idle by the pool."""
        return appbuilder.output_pool_get_idle_bytes()


class QNNConfig:
    """Config QNN SDK libraries path, runtime(CPU/HTP/GPU), log level, and profiling level.

    QNN SDK libraries are bundled with the ``qai_appbuilder`` package and
    resolved automatically from the package's ``libs/`` directory, so
    ``qnn_lib_path`` is optional in normal usage.
    """

    @staticmethod
    def Config(runtime: str = Runtime.HTP,
               log_level: int = LogLevel.ERROR,
               profiling_level: int = ProfilingLevel.OFF,
               log_path: str = "None"
               ):
        """Configure the QNN runtime.

        Parameters
        ----------
        runtime : str
            One of the values from :class:`Runtime` (e.g. ``Runtime.HTP``).
        log_level : int
            Log verbosity, see :class:`LogLevel`.
        profiling_level : int
            Profiling verbosity, see :class:`ProfilingLevel`: the process-wide level of the contexts
            created afterwards without their own ``profiling=`` (see :meth:`ProfilingLevel.SetProfilingLevel`).
        log_path : str
            Optional log file path; ``"None"`` disables file logging.
        """
        global g_backend_lib_path, g_system_lib_path, g_runtime
        g_runtime = runtime
        # Fall back to the libs bundled with this package when no valid
        # explicit path is supplied.
        qnn_lib_path = "None"
        if qnn_lib_path in (None, "None", "") or not os.path.exists(qnn_lib_path):
            base_path = os.path.dirname(os.path.abspath(__file__))
            qnn_lib_path = os.path.join(base_path, "libs")

        if not sys.platform.startswith("win"):
            ADSP_LIBRARY_PATH = os.environ.get('ADSP_LIBRARY_PATH')
            if ADSP_LIBRARY_PATH is None or len(ADSP_LIBRARY_PATH) < 2:
                os.environ["ADSP_LIBRARY_PATH"] = qnn_lib_path

        if qnn_lib_path != "None":
            if runtime == Runtime.GPU:
                g_backend_lib_path = qnn_lib_path + PATH_SLASH + QNN_LIB_PRE + "QnnGpu" + QNN_LIB_EXT
            else:
                g_backend_lib_path = qnn_lib_path + PATH_SLASH + QNN_LIB_PRE + "Qnn" + runtime + QNN_LIB_EXT
            g_system_lib_path = qnn_lib_path + PATH_SLASH + QNN_SYSTEM_LIB

        if not os.path.exists(g_backend_lib_path):
            raise ValueError(f"backend library does not exist: {g_backend_lib_path}")
        if not os.path.exists(g_system_lib_path):
            raise ValueError(f"system library does not exist: {g_system_lib_path}")

        LogLevel.SetLogLevel(log_level, log_path)
        ProfilingLevel.SetProfilingLevel(profiling_level)


class _QNNContextBase:
    """
    Shared implementation for QNNContext / QNNLoraContext / QNNContextProc:
    - model path validation
    - backend/system lib path resolving
    - common getters (issue#24)
    - inference reshape workflow
    - resource cleanup (deterministic, idempotent release - issue#109)
    """

    def __init__(self):
        # Instance-level flag: set True once the underlying C++ context has been
        # released. Declared here (not as a class attribute) so each instance
        # gets its own independent flag and there is no risk of the class-level
        # default being read before the first write.
        self._released = False
        # issue#97: record the PID that created this context so we can detect
        # inherited instances in fork()ed children and skip C++ teardown.
        self._creator_pid = os.getpid()
        # Timing snapshots of finished calls, see GetLastTimings().
        self._timings = _TimingStore()

    def _validate_model_path(self):
        if self.model_path == "None":
            raise ValueError("model_path must be specified!")
        if not os.path.exists(self.model_path):
            raise ValueError(f"Model path does not exist: {self.model_path}")

    def _resolve_lib_paths(self, backend_lib_path: str, system_lib_path: str):
        if backend_lib_path == "None":
            backend_lib_path = g_backend_lib_path
        if system_lib_path == "None":
            system_lib_path = g_system_lib_path
        return backend_lib_path, system_lib_path

    def _ensure_live(self, op: str):
        """Raise if the context has already been released (issue#109, issue#4)."""
        # issue#97: detect inherited context in a fork()ed child.
        if getattr(self, "_creator_pid", None) is not None and os.getpid() != self._creator_pid:
            raise RuntimeError(
                f"Cannot perform '{op}': this QNN context was created in process "
                f"{self._creator_pid} and inherited via fork() into child process "
                f"{os.getpid()}. The inherited QNN/FastRPC state cannot be used "
                f"safely. Use multiprocessing with the 'spawn' start method, or "
                f"create the child process before initializing QNN."
            )
        if getattr(self, "_released", False) or getattr(self, "m_context", None) is None:
            raise RuntimeError(
                f"Cannot perform '{op}': context "
                f"'{getattr(self, 'model_name', '<unknown>')}' has been released."
            )

    def _call_ctx_getter(self, method_name: str, graph_index: int = 0):
        self._ensure_live(method_name)
        method = getattr(self.m_context, method_name)
        if hasattr(self, "proc_name"):
            return method(self.proc_name)
        return method(graph_index)

    # issue#24
    def getInputShapes(self, graph_index: int = 0):
        return self._call_ctx_getter("getInputShapes", graph_index)

    def getOutputShapes(self, graph_index: int = 0):
        return self._call_ctx_getter("getOutputShapes", graph_index)

    def getInputDataType(self, graph_index: int = 0):
        return self._call_ctx_getter("getInputDataType", graph_index)

    def getOutputDataType(self, graph_index: int = 0):
        return self._call_ctx_getter("getOutputDataType", graph_index)

    def getGraphName(self, graph_index: int = 0):
        return self._call_ctx_getter("getGraphName", graph_index)

    def getInputName(self, graph_index: int = 0):
        return self._call_ctx_getter("getInputName", graph_index)

    def getOutputName(self, graph_index: int = 0):
        return self._call_ctx_getter("getOutputName", graph_index)

    def getProfilingEvent(self, eventType):
        self._ensure_live("getProfilingEvent")
        return self.m_context.getProfilingEvent(eventType)

    # ------------------------------------------------------------------
    # Timing: GetLastTimings() / Benchmark()
    # ------------------------------------------------------------------
    def _timing_store(self):
        """The _TimingStore that holds the snapshots of this context's calls."""
        return self._timings

    def GetLastTimings(self):
        """Where the time of the most recently finished ``Inference()`` went, or None before the first call.

        Returns an independent snapshot (a dict that is never changed afterwards) with its own
        ``request_id``. All durations are wall-clock microseconds (integers). Meant for code that calls the
        context from one thread: when several threads share it, the most recent call (the one that started
        last) may be another thread's, so use ``InferenceTimed()``, which returns the snapshot of exactly
        that call.

        Keys of a context that runs a QNN model in this process (``mode == "in_process"``):

        - ``wall_us``: the whole ``Inference()`` call as the application sees it (end to end).
        - ``total_us``: the part spent in the native binding; ``py_overhead_us = wall_us - total_us`` is the
          Python wrapper (input/output reshape, metadata look-ups).
        - ``arg_prepare_us``: validate / convert the numpy inputs.  ``input_prep_us``: bind or copy the inputs
          and prepare the output buffers.  ``execute_us``: ``QnnGraph_execute()`` only.  ``output_post_us``:
          read back / convert the outputs.  ``out_wrap_us``: build the numpy outputs.  ``other_us``: the rest
          (engine check-out, locks, GIL hand-over).  ``native_call_us`` / ``engine_total_us``: the enclosing
          native call and the engine part of it.
        - ``profile`` (only for calls made with ``InferenceTimed()`` or ``Benchmark()`` on a context with
          profiling on, i.e. created with ``profiling="basic"`` / ``"detailed"`` or after
          ``QNNConfig.Config(profiling_level=...)``, and only the events the backend reported): ``qnn``
          (execute, queue_wait, preprocess, device, postprocess) and ``htp`` (host_rpc, rpc, accel,
          accel_excl_wait, accel_cycles), plus ``read_us``, the cost of reading the events. Plain
          ``Inference()`` does not read them, because walking the events costs time on every call. HTP
          profiling costs time itself, so measure latency with profiling off and use it to explain a latency.

        Other contexts report what they can measure: ``mode == "process"`` (QNNContextProc: ``wall_us`` and
        the native ``total_us``), ``"onnxruntime"`` (``wall_us``, ``input_prep_us``, ``session_run_us``),
        ``"python_wall"`` (``wall_us`` only).
        """
        return self._timing_store().last()

    def _native_inference(self, input, perf_profile, graph_index, read_profile=False):
        """Run one in-process QNN inference: ``(outputs, timing snapshot of exactly this call)``; the snapshot
        is also recorded for GetLastTimings(). No race: it comes back with the outputs of this call.
        ``read_profile``: also read the QNN profile events (InferenceTimed() / Benchmark() only)."""
        self._ensure_live("Inference")
        rid = self._timings.begin()
        t0 = time.perf_counter_ns()
        native = {}

        def infer(_in):
            timed = getattr(self.m_context, "InferenceTimed", None)
            if timed is None:  # native module older than this Python layer: no breakdown
                return self.m_context.Inference(_in, perf_profile, graph_index, self.input_data_type, self.output_data_type)
            out, native_timings = timed(_in, perf_profile, graph_index, self.input_data_type, self.output_data_type,
                                        read_profile)
            native.update(native_timings)
            return out

        output = self._inference_and_reshape(input, infer, graph_index=graph_index)
        wall_us = _elapsed_us(t0, time.perf_counter_ns())
        snap = dict(native) if native else {"mode": "python_wall", "ok": bool(output)}
        snap["request_id"] = rid
        snap["wall_us"] = wall_us
        if "total_us" in snap:
            snap["py_overhead_us"] = max(0, wall_us - snap["total_us"])
        self._timings.commit(snap)
        return output, snap

    def _wall_timed(self, fn):
        """Run fn() and record only its wall time (contexts without a finer breakdown): ``(outputs, snapshot)``."""
        rid = self._timings.begin()
        t0 = time.perf_counter_ns()
        output = fn()
        snap = {"request_id": rid, "ok": True, "mode": "python_wall",
                "wall_us": _elapsed_us(t0, time.perf_counter_ns())}
        self._timings.commit(snap)
        return output, snap

    def _benchmark(self, timed_call, warmup, runs, gap_ms):
        """Time ``timed_call()`` ``warmup + runs`` times and summarize the runs. ``timed_call()`` runs one
        complete inference and returns ``(outputs, timing snapshot of exactly that call)``.

        The first call is reported on its own (``first_call``; ``cold`` is True when it is also the
        first inference of this context, i.e. it may include one-time costs); it counts as one of the
        ``warmup`` calls, or as the first measured run when ``warmup`` is 0. The ``warmup`` calls are
        left out of ``steady_state``, which summarizes the ``runs`` calls after them per metric
        (n, mean, std, min, p50, p90, p99, max). ``gap_ms`` sleeps between calls, which shows what a
        paced workload (not a back-to-back loop) sees after the clocks and caches cool down.

        Every sample is the snapshot that its own call returned (never ``GetLastTimings()``), so calls that
        other threads make meanwhile cannot take its place. The numbers still only mean something when the
        benchmark has the context, and the NPU, to itself: call it from one thread and do not use the same
        context from other threads while it runs.
        """
        warmup, runs = int(warmup), int(runs)
        if warmup < 0:
            raise ValueError("warmup must be >= 0")
        if runs < 1:
            raise ValueError("runs must be >= 1")
        gap_s = float(gap_ms) / 1000.0
        if gap_s < 0:
            raise ValueError("gap_ms must be >= 0")

        store = self._timing_store()
        cold = store.calls_started == 0
        first = None
        warm_wall = []
        samples = []   # flat metrics of each measured run
        profiled = False
        failed = 0
        total = warmup + runs
        for i in range(total):
            _, snap = timed_call()
            if i == 0:
                first = copy.deepcopy(snap)
            if i < warmup:
                warm_wall.append(snap["wall_us"])
            else:
                if snap.get("ok") is False:
                    failed += 1
                else:
                    samples.append(_flatten_timings(snap))
                    profiled = profiled or isinstance(snap.get("profile"), dict)
            if gap_s > 0 and i < total - 1:
                time.sleep(gap_s)

        steady = {}
        for name in sorted({k for smp in samples for k in smp}):
            values = [smp[name] for smp in samples if name in smp]
            steady[name] = _distribution(values)
        mean_wall_us = steady["wall_us"]["mean"] if "wall_us" in steady else None
        return {
            "warmup": warmup,
            "runs": runs,
            "gap_ms": float(gap_ms),
            "failed_runs": failed,
            "profiling": profiled,
            "first_call": {"cold": cold, "timings": first},
            "warmup_wall_us": warm_wall,
            "steady_state": steady,
            # Back-to-back throughput of the measured runs; meaningless as a rate when gap_ms > 0.
            "busy_throughput_per_s": (1e6 / mean_wall_us) if mean_wall_us else None,
        }

    def _inference_and_reshape(self, input, infer_fn, graph_index: int = 0):
        self._ensure_live("Inference")
        input = reshape_input(input)
        output = infer_fn(input)
        outputshape_list = self.getOutputShapes(graph_index)
        output = reshape_output(output, outputshape_list)
        return output

    @property
    def is_released(self) -> bool:
        """True once the underlying C++ context has been released."""
        return getattr(self, "_released", False) or getattr(self, "m_context", None) is None

    def release(self):
        """Deterministically release the underlying C++ context.

        Idempotent: guarded by ``_released`` so repeated calls (including via
        ``gc.collect()`` or ``__del__``) are safe no-ops. After release the
        context must not be used for inference, metadata queries, etc."""
        if getattr(self, "_released", False):
            return
        self._released = True
        # issue#97: in a fork()ed child, do NOT call del on the inherited C++
        # context — the pybind destructor would trigger QNN teardown APIs
        # (contextFree, backendFree) via inherited FastRPC fds, corrupting the
        # parent's DSP session. Simply drop the Python reference; the C++ side
        # has its own PID guard in ~QnnInferenceEngine() as a safety net. The
        # leaked C++ object is reclaimed by the OS when the child exits.
        creator_pid = getattr(self, "_creator_pid", None)
        if creator_pid is not None and os.getpid() != creator_pid:
            self.m_context = None
            try:
                _unregister_context(self)
            except Exception:
                pass
            return
        m_context = getattr(self, "m_context", None)
        if m_context is not None:
            self.m_context = None
            try:
                del m_context
            except Exception as e:
                print(f"[WARN] Failed to release context "
                      f"'{getattr(self, 'model_name', '<unknown>')}': {e}")
        # Drop our registry entry so release_all() won't revisit us.
        try:
            _unregister_context(self)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()
        return False


class QNNContext(_QNNContextBase):
    """High-level Python wrapper for a AppBuilder model."""

    def __init__(self,
                 model_name: str = "None",
                 model_path: str = "None",
                 backend_lib_path: str = "None",
                 system_lib_path: str = "None",
                 is_async: bool = False,
                 input_data_type: str = DataType.FLOAT,
                 output_data_type: str = DataType.FLOAT,
                 deviceID: int = 0,
                 coreIdsStr: str = "None",
                 enable_graphs=None,
                 profiling=None,
                 strict_npu=None
                 ) -> None:
        """Load a QNN model from `model_path`
        Args:
            model_path (str): model path
            profiling: QNN profiling level for this context only: ``"off"``, ``"basic"`` or
                ``"detailed"`` (or a :class:`ProfilingLevel` value). It makes the backend collect its own
                timing events (``profile`` of :meth:`InferenceTimed` / :meth:`Benchmark`) at the cost of
                some latency. It is passed to the native context when the model is loaded; the
                process-wide level of ``QNNConfig.Config(profiling_level=...)`` is not changed, so
                contexts created by other threads at the same time are not affected. ``None`` (default):
                the process-wide level. Applies to QNN models; ignored for .onnx / .tflite / .pte models.
            strict_npu: .onnx models only: never run on the CPU; fail with RuntimeError instead of
                falling back (``None``: environment variable ``QAI_ORTQNN_STRICT_NPU``). QNN context
                binaries always run on the configured QNN backend.
        """
        super().__init__()
        self.model_path = model_path
        self.model_name = model_name
        self.input_data_type = input_data_type
        self.output_data_type = output_data_type
        model_suffix = os.path.splitext(str(model_path))[1].lower()
        self._is_onnx_model = model_suffix == ".onnx"
        self._is_tflite_model = model_suffix == ".tflite"
        self._is_executorch_model = model_suffix == ".pte"

        self._validate_model_path()

        if self._is_onnx_model:
            self.m_context = OnnxRuntimeContext(model_name, model_path, False, strict_npu=strict_npu)
            _register_context(self)
            return

        if self._is_tflite_model:
            self._validate_tflite_options(
                is_async=is_async,
                deviceID=deviceID,
                coreIdsStr=coreIdsStr,
                enable_graphs=enable_graphs,
            )
            if sys.platform.startswith("win"):
                context_type = getattr(appbuilder, "TFLiteCpuContext", None)
                if context_type is None:
                    raise RuntimeError(
                        "Windows CPU TFLite support is disabled in this qai_appbuilder build. "
                        "Build with APPBUILDER_ENABLE_TFLITE_CPU=ON and TFLITE_ROOT."
                    )
                self.m_context = context_type(model_name, model_path)
            else:
                context_type = getattr(appbuilder, "TFLiteQnnContext", None)
                if context_type is None:
                    raise RuntimeError(
                        "TFLite support is disabled in this qai_appbuilder build. "
                        "Build on Linux ARM64 with APPBUILDER_ENABLE_TFLITE=ON, "
                        "TFLITE_ROOT, and QNN_SDK_ROOT."
                    )
                if backend_lib_path == "None":
                    backend_lib_path = ""
                self.m_context = context_type(model_name, model_path, backend_lib_path)
            _register_context(self)
            return

        if self._is_executorch_model:
            self._validate_executorch_options(
                is_async=is_async,
                deviceID=deviceID,
                coreIdsStr=coreIdsStr,
                enable_graphs=enable_graphs,
            )
            context_type = getattr(appbuilder, "ExecuTorchContext", None)
            if context_type is None:
                raise RuntimeError(
                    "ExecuTorch support is disabled in this qai_appbuilder build. "
                    "Build with APPBUILDER_ENABLE_EXECUTORCH=ON and EXECUTORCH_ROOT."
                )
            if backend_lib_path == "None":
                backend_lib_path = ""
            self.m_context = context_type(model_name, model_path, backend_lib_path)
            _register_context(self)
            return

        backend_lib_path, system_lib_path = self._resolve_lib_paths(backend_lib_path, system_lib_path)

        self.m_context = _new_qnn_context(
            (model_name, model_path, backend_lib_path, system_lib_path,
             is_async, input_data_type, output_data_type, deviceID, coreIdsStr, list(enable_graphs) if enable_graphs else []),
            profiling)
        _register_context(self)

    def _timing_store(self):
        if self._is_onnx_model:
            return self.m_context._timings
        return self._timings

    @staticmethod
    def _validate_tflite_options(*, is_async, deviceID, coreIdsStr, enable_graphs):
        unsupported = []
        if is_async:
            unsupported.append("is_async")
        if deviceID not in (0, None):
            unsupported.append("deviceID")
        if coreIdsStr not in ("", "None", None):
            unsupported.append("coreIdsStr")
        if enable_graphs:
            unsupported.append("enable_graphs")
        if unsupported:
            raise ValueError(
                ".tflite models do not support QNN-only options: " + ", ".join(unsupported)
            )

    @staticmethod
    def _validate_executorch_options(*, is_async, deviceID, coreIdsStr, enable_graphs):
        unsupported = []
        if is_async:
            unsupported.append("is_async")
        if deviceID not in (0, None):
            unsupported.append("deviceID")
        if coreIdsStr not in ("", "None", None):
            unsupported.append("coreIdsStr")
        if enable_graphs:
            unsupported.append("enable_graphs")
        if unsupported:
            raise ValueError(
                ".pte models do not support QNN-only options: " + ", ".join(unsupported)
            )

    def _timed_inference(self, input, perf_profile, graphIndex, read_profile):
        """One inference: ``(outputs, timing snapshot of exactly this call)``."""
        if self._is_onnx_model:
            self._ensure_live("Inference")
            return self.m_context._run(input)

        if self._is_tflite_model:
            if perf_profile != PerfProfile.DEFAULT:
                raise ValueError(".tflite models do not support performance profiles")
            if graphIndex != 0:
                raise ValueError(".tflite models expose a single graph; graphIndex must be 0")
            return self._wall_timed(lambda: self._inference_and_reshape(
                input,
                lambda _in: self.m_context.Inference(_in, graphIndex),
                graph_index=graphIndex,
            ))

        if self._is_executorch_model:
            if perf_profile != PerfProfile.DEFAULT:
                raise ValueError(".pte models do not support performance profiles")
            return self._wall_timed(lambda: self._inference_and_reshape(
                input,
                lambda _in: self.m_context.Inference(_in, graphIndex),
                graph_index=graphIndex,
            ))

        return self._native_inference(input, perf_profile, graphIndex, read_profile)

    #@timer
    def Inference(self, input, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        return self._timed_inference(input, perf_profile, graphIndex, read_profile=False)[0]

    def InferenceTimed(self, input, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        """``Inference()`` that also returns where the time of exactly this call went: ``(outputs, timings)``.

        ``timings`` has the keys described in :meth:`GetLastTimings`. Unlike ``GetLastTimings()`` it cannot
        belong to another thread's call, so use it when several threads share a context. On a context with
        profiling on it also reads the QNN profile events of the call (``profile``); plain ``Inference()``
        does not, because walking the events costs time on every call.
        """
        output, snap = self._timed_inference(input, perf_profile, graphIndex, read_profile=True)
        return output, copy.deepcopy(snap)

    def GetLastTimings(self):
        if self._is_onnx_model:
            self._ensure_live("GetLastTimings")
            return self.m_context.GetLastTimings()
        return super().GetLastTimings()

    def Benchmark(self, input, warmup=10, runs=100, gap_ms=0.0, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        """Run the inference of ``input`` ``warmup + runs`` times and return the timing statistics.

        See :meth:`_QNNContextBase._benchmark` for the report layout: ``first_call`` (cold start when it is
        the first inference of this context), the discarded warm-up calls, and the ``steady_state``
        distribution of every metric of :meth:`GetLastTimings` (``wall_us`` is the end-to-end latency,
        ``execute_us`` the graph execution). ``gap_ms`` pauses between calls. Each call is timed like
        :meth:`InferenceTimed`, so a context created with ``profiling="basic"`` also gets the HTP RPC /
        accelerator times (this slows each call). Call it from one thread, with the context to itself.
        """
        return self._benchmark(lambda: self._timed_inference(input, perf_profile, graphIndex, read_profile=True),
                               warmup, runs, gap_ms)

    def isOnnxModel(self):
        """True when the loaded model is a *.onnx file served by onnxruntime(-qnn)."""
        return self._is_onnx_model

    def isTFLiteModel(self):
        """True when the loaded model is served by the native TFLite/QNN delegate."""
        return self._is_tflite_model

    def isExecuTorchModel(self):
        """True when the loaded model is served by the native ExecuTorch runtime."""
        return self._is_executorch_model

    def getProviderMode(self):
        """Return the provider mode reported by the selected alternate backend."""
        if self._is_onnx_model or self._is_tflite_model or self._is_executorch_model:
            return self.m_context.getProviderMode()
        return "qnn"


class QNNContextProc(_QNNContextBase):
    """High-level Python wrapper for a AppBuilder model. Load and run the model in separate process."""

    def __init__(self,
                 model_name: str = "None",
                 proc_name: str = "None",
                 model_path: str = "None",
                 backend_lib_path: str = "None",
                 system_lib_path: str = "None",
                 is_async: bool = False,
                 input_data_type: str = DataType.FLOAT,
                 output_data_type: str = DataType.FLOAT,
                 deviceID: int = 0,
                 coreIdsStr: str = "None"
                 ) -> None:
        """Load a QNN model from `model_path`
        Args:
            model_path (str): model path
        """
        super().__init__()
        self.model_path = model_path
        self.proc_name = proc_name
        self.input_data_type = input_data_type
        self.output_data_type = output_data_type
        self.model_name = model_name

        if self.proc_name == "None":
            raise ValueError("proc_name must be specified!")
        self._validate_model_path()

        backend_lib_path, system_lib_path = self._resolve_lib_paths(backend_lib_path, system_lib_path)

        # Ensure the package dir is on PATH so the native side can spawn the
        # QAIAppSvc service binary (posix_spawnp / CreateProcess search PATH).
        os.environ['PATH'] = g_base_path
        os.putenv('PATH', g_base_path)
        self.m_context = appbuilder.QNNContext(model_name, proc_name, model_path, backend_lib_path, system_lib_path,
                                              is_async, input_data_type, output_data_type, deviceID, coreIdsStr)
        _register_context(self)

    def _timed_inference(self, shareMemory, input, perf_profile, graphIndex):
        """One inference in the model's process: ``(outputs, timing snapshot of exactly this call)``."""
        self._ensure_live("Inference")
        total_input_bytes = sum(arr.nbytes for arr in input)
        if total_input_bytes > shareMemory.share_memory_size:
            raise ValueError(f"Input data size {total_input_bytes} exceeds share memory size {shareMemory.share_memory_size}, you need to create a larger share memory for model {self.model_name} @ process {self.proc_name}.")

        rid = self._timings.begin()
        t0 = time.perf_counter_ns()
        native = {}

        def infer(_in):
            args = (shareMemory.m_memory, _in, perf_profile, graphIndex, self.input_data_type, self.output_data_type)
            timed = getattr(self.m_context, "InferenceTimed", None)
            if timed is None:  # native module older than this Python layer: wall time only
                return self.m_context.Inference(*args)
            out, native_timings = timed(*args)
            native.update(native_timings)
            return out

        output = self._inference_and_reshape(input, infer)
        wall_us = _elapsed_us(t0, time.perf_counter_ns())
        snap = {"request_id": rid, "ok": bool(output), "mode": "process", "wall_us": wall_us}
        if native.get("mode") == "process" and "total_us" in native:
            snap["total_us"] = native["total_us"]   # the whole call incl. the IPC round trip
            snap["py_overhead_us"] = max(0, wall_us - native["total_us"])
        self._timings.commit(snap)
        return output, snap

    #@timer
    def Inference(self, shareMemory, input, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        return self._timed_inference(shareMemory, input, perf_profile, graphIndex)[0]

    def InferenceTimed(self, shareMemory, input, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        """``Inference()`` that also returns the timing snapshot of exactly this call: ``(outputs, timings)``
        (``wall_us``, and ``total_us`` including the IPC round trip)."""
        output, snap = self._timed_inference(shareMemory, input, perf_profile, graphIndex)
        return output, copy.deepcopy(snap)

    def Benchmark(self, shareMemory, input, warmup=10, runs=100, gap_ms=0.0, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        """Like :meth:`QNNContext.Benchmark`, for a model in a separate process (``wall_us`` includes the IPC).
        Call it from one thread, with the context to itself."""
        return self._benchmark(lambda: self._timed_inference(shareMemory, input, perf_profile, graphIndex),
                               warmup, runs, gap_ms)

    def InferenceAsync(self, shareMemory, input, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        """Launch inference asynchronously on the Svc side.
        Returns a request_id string; the Svc main loop remains unblocked.
        Call InferenceWait(request_id, shareMemory) to collect the outputs."""
        self._ensure_live("InferenceAsync")
        total_input_bytes = sum(arr.nbytes for arr in input)
        if total_input_bytes > shareMemory.share_memory_size:
            raise ValueError(f"Input data size {total_input_bytes} exceeds share memory size.")
        reshaped = reshape_input(list(input))
        return self.m_context.InferenceAsync(shareMemory.m_memory, reshaped, perf_profile, graphIndex,
                                             self.input_data_type, self.output_data_type)

    def InferenceWait(self, request_id, shareMemory):
        """Wait for the async inference identified by request_id and return
        the reshaped output arrays."""
        self._ensure_live("InferenceWait")
        output = self.m_context.InferenceWait(request_id, shareMemory.m_memory, self.output_data_type)
        outputshape_list = self.getOutputShapes()
        return reshape_output(output, outputshape_list)


class QNNLoraContext(_QNNContextBase):
    """High-level Python wrapper for a AppBuilder model."""

    def __init__(self,
                 model_name: str = "None",
                 model_path: str = "None",
                 backend_lib_path: str = "None",
                 system_lib_path: str = "None",
                 lora_adapters=None,
                 is_async: bool = False,
                 input_data_type: str = DataType.FLOAT,
                 output_data_type: str = DataType.FLOAT,
                 deviceID: int = 0,
                 coreIdsStr: str = "None",
                 enable_graphs=None,
                 profiling=None
                 ) -> None:
        """Load a QNN model from `model_path`
        Args:
            model_name: name of the model
            model_path (str): model path
            bin_files (str) : List of LoraAdapter class objects.
            profiling: QNN profiling level for this context only (``None``: the process-wide level), see
                :class:`QNNContext`.
        """
        super().__init__()
        self.model_name = model_name
        self.model_path = model_path
        self.lora_adapters = lora_adapters
        self.input_data_type = input_data_type
        self.output_data_type = output_data_type

        # Keep original behavior/order: iterate adapters before validating model_path.
        m_lora_adapters = []
        for adapter in lora_adapters:
            m_lora_adapters.append(adapter.m_adapter)

        self._validate_model_path()
        backend_lib_path, system_lib_path = self._resolve_lib_paths(backend_lib_path, system_lib_path)

        self.m_context = _new_qnn_context(
            (model_name, model_path, backend_lib_path, system_lib_path, m_lora_adapters,
             is_async, input_data_type, output_data_type, deviceID, coreIdsStr, list(enable_graphs) if enable_graphs else []),
            profiling)
        _register_context(self)

    #@timer
    def Inference(self, input, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        return self._native_inference(input, perf_profile, graphIndex)[0]

    def InferenceTimed(self, input, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        """Like :meth:`QNNContext.InferenceTimed`: ``(outputs, timings)`` of exactly this call."""
        output, snap = self._native_inference(input, perf_profile, graphIndex, read_profile=True)
        return output, copy.deepcopy(snap)

    def Benchmark(self, input, warmup=10, runs=100, gap_ms=0.0, perf_profile=PerfProfile.DEFAULT, graphIndex=0):
        """Like :meth:`QNNContext.Benchmark` (one calling thread, with the context to itself)."""
        return self._benchmark(lambda: self._native_inference(input, perf_profile, graphIndex, read_profile=True),
                               warmup, runs, gap_ms)

    def apply_binary_update(self, lora_adapters=None):
        self._ensure_live("apply_binary_update")
        self.lora_adapters = lora_adapters
        m_lora_adapters = []
        for adapter in lora_adapters:
            m_lora_adapters.append(adapter.m_adapter)
        self.m_context.ApplyBinaryUpdate(m_lora_adapters)


class QNNShareMemory:
    """High-level Python wrapper for a AppBuilder model."""

    def __init__(self,
                 share_memory_name: str = "None",
                 share_memory_size: int = 0,
                 ) -> None:
        """Load a QNN model from `model_path`
        Args:
            model_path (str): model path
        """
        # Instance-level flag so each QNNShareMemory object tracks its own
        # release state independently (no shared class-level default).
        self._released = False
        self.share_memory_name = share_memory_name
        self.m_memory = appbuilder.ShareMemory(share_memory_name, share_memory_size)
        self.share_memory_size = share_memory_size

    def release(self):
        """Deterministically release the shared memory (idempotent)."""
        if getattr(self, "_released", False):
            return
        self._released = True
        m_memory = getattr(self, "m_memory", None)
        if m_memory is not None:
            self.m_memory = None
            try:
                del m_memory
            except Exception as e:
                print(f"[WARN] Failed to release share memory "
                      f"'{getattr(self, 'share_memory_name', '<unknown>')}': {e}")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()
        return False


class LoraAdapter:  # this will just hold data
    m_adapter = None

    def __init__(self, graph_name, lora_file_paths):
        self.m_adapter = appbuilder.LoraAdapter(graph_name, lora_file_paths)  # cpp object
