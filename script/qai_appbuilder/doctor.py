#=============================================================================
#
# Copyright (c) 2026, Qualcomm Innovation Center, Inc. All rights reserved.
#
# SPDX-License-Identifier: BSD-3-Clause
#
#=============================================================================
"""Environment check for qai_appbuilder (Windows on Snapdragon and Linux ARM64).

    python -m qai_appbuilder.doctor [--json] [--model PATH] [--no-probe]

It never loads a model and never changes anything: it looks at the platform, the installed package and
its bundled QNN libraries, the optional ONNX Runtime QNN packages, and (Linux) the FastRPC device nodes.
Each finding is ``ok``, ``warn``, ``fail`` or ``info``; the exit code is 1 when there is a ``fail``.

When the package itself cannot be imported, ``python -m qai_appbuilder.doctor`` cannot start either; run
this file directly (``python path/to/qai_appbuilder/doctor.py``): it does not import the package up front
and reports the import error as a finding.

What a check can tell: whether files, packages and device nodes are *there*. Whether the NPU really runs
a model is only known by running one (e.g. ``QNNContext(...).Inference(...)`` with ``profiling="basic"``).
"""
import argparse
import glob
import importlib
import importlib.util
import json
import os
import platform
import subprocess
import sys

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"

# Linux FastRPC / DMA-BUF device nodes that matter for the Hexagon NPU. Names differ per kernel / SoC.
_LINUX_RPC_NODES = ("/dev/fastrpc-cdsp", "/dev/fastrpc-cdsp-secure", "/dev/adsprpc-smd", "/dev/adsprpc-smd-secure")
_LINUX_HEAP_NODES = ("/dev/dma_heap/system", "/dev/dma_heap/qcom,system", "/dev/ion")


def _finding(name, status, detail, **extra):
    item = {"check": name, "status": status, "detail": detail}
    item.update(extra)
    return item


def _is_arm64() -> bool:
    return platform.machine().lower() in ("arm64", "aarch64")


def _glibc_version():
    """(major, minor) of the C library on Linux, or None."""
    try:
        name, ver = platform.libc_ver()
        if name == "glibc" and ver:
            major, minor = ver.split(".")[:2]
            return int(major), int(minor)
    except (ValueError, OSError):
        pass
    try:
        out = os.confstr("CS_GNU_LIBC_VERSION")  # "glibc 2.35"
        if out and out.startswith("glibc"):
            major, minor = out.split()[1].split(".")[:2]
            return int(major), int(minor)
    except (ValueError, OSError, AttributeError):
        pass
    return None


def check_platform():
    findings = []
    desc = f"{platform.system()} {platform.release()} ({platform.version()}), machine={platform.machine()}, " \
           f"python {platform.python_version()} {platform.architecture()[0]}"
    findings.append(_finding("platform", INFO, desc))
    if not _is_arm64():
        findings.append(_finding(
            "architecture", WARN,
            f"machine is {platform.machine()!r}: the Hexagon NPU (HTP) is reached from an ARM64 Python; "
            "an x64 Python on a Snapdragon PC runs under emulation and cannot use the HTP backend."))
    else:
        findings.append(_finding("architecture", OK, "ARM64 Python"))
    if sys.platform.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0]
            findings.append(_finding("cpu", INFO, str(cpu).strip()))
        except OSError:
            pass
    elif sys.platform.startswith("linux"):
        glibc = _glibc_version()
        if glibc:
            findings.append(_finding("glibc", INFO, f"{glibc[0]}.{glibc[1]}"))
    return findings


def _package_dir():
    spec = importlib.util.find_spec("qai_appbuilder")
    if spec is not None and spec.origin:
        return os.path.dirname(os.path.abspath(spec.origin))
    here = os.path.dirname(os.path.abspath(__file__))  # running this file directly from the package dir
    return here if os.path.isdir(os.path.join(here, "libs")) else None


def check_package():
    findings = []
    try:
        pkg = importlib.import_module("qai_appbuilder")
        findings.append(_finding("qai_appbuilder", OK, f"version {getattr(pkg, '__version__', '?')} at "
                                                       f"{os.path.dirname(getattr(pkg, '__file__', '') or '')}"))
    except Exception as e:  # noqa: BLE001 - the point is to report whatever went wrong
        findings.append(_finding("qai_appbuilder", FAIL, f"import failed: {type(e).__name__}: {e}"))
        return findings
    try:
        native = importlib.import_module("qai_appbuilder.appbuilder")
        has_timing = hasattr(getattr(native, "QNNContext", None), "GetLastTimings")
        findings.append(_finding("native module", OK, f"loaded; per-call timings: {'yes' if has_timing else 'no (older build)'}"))
    except Exception as e:  # noqa: BLE001
        findings.append(_finding("native module", FAIL, f"qai_appbuilder.appbuilder failed to load: {type(e).__name__}: {e}"))
    return findings


def check_libs():
    findings = []
    pkg_dir = _package_dir()
    if pkg_dir is None:
        return [_finding("bundled libs", WARN, "qai_appbuilder package directory not found")]
    libs = os.path.join(pkg_dir, "libs")
    if not os.path.isdir(libs):
        return [_finding("bundled libs", FAIL, f"no libs directory at {libs}")]
    if sys.platform.startswith("win"):
        required = ("QnnHtp.dll", "QnnSystem.dll")
        skel_glob, stub_glob = "QnnHtpV*Skel.so", "QnnHtpV*Stub.dll"
    else:
        required = ("libQnnHtp.so", "libQnnSystem.so")
        skel_glob, stub_glob = "libQnnHtpV*Skel.so", "libQnnHtpV*Stub.so"
    missing = [n for n in required if not os.path.isfile(os.path.join(libs, n))]
    if missing:
        findings.append(_finding("bundled libs", FAIL, f"missing in {libs}: {', '.join(missing)}"))
    else:
        findings.append(_finding("bundled libs", OK, f"{', '.join(required)} in {libs}"))
    skels = sorted(os.path.basename(p) for p in glob.glob(os.path.join(libs, skel_glob)))
    stubs = sorted(os.path.basename(p) for p in glob.glob(os.path.join(libs, stub_glob)))
    versions = sorted({n.split("Qnn")[-1][:6] for n in skels + stubs})
    if skels or stubs:
        findings.append(_finding("HTP architectures", INFO,
                                 "bundled for " + (", ".join(versions) or "?") +
                                 "; the one that matches the SoC is loaded at run time"))
    else:
        findings.append(_finding("HTP architectures", WARN, f"no QnnHtpV*Skel / Stub libraries found in {libs}"))
    return findings


def check_device_access():
    """Linux: FastRPC / DMA-BUF nodes. Windows: whether Windows sees an NPU (best effort)."""
    findings = []
    if sys.platform.startswith("linux"):
        found = [p for p in _LINUX_RPC_NODES if os.path.exists(p)]
        if not found:
            findings.append(_finding("FastRPC nodes", WARN,
                                     "none of " + ", ".join(_LINUX_RPC_NODES) +
                                     " exists: no cDSP FastRPC driver is visible (not a Snapdragon device, or the driver is not loaded)"))
        else:
            denied = [p for p in found if not os.access(p, os.R_OK | os.W_OK)]
            if denied:
                findings.append(_finding("FastRPC nodes", WARN,
                                         f"present: {', '.join(found)}; no read/write access to {', '.join(denied)} "
                                         "(add the user to the owning group or adjust the udev rule)"))
            else:
                findings.append(_finding("FastRPC nodes", OK, ", ".join(found)))
        heaps = [p for p in _LINUX_HEAP_NODES if os.path.exists(p)]
        findings.append(_finding("DMA-BUF heaps", INFO if heaps else WARN,
                                 ", ".join(heaps) if heaps else "no /dev/dma_heap/* or /dev/ion node found (needed only for shared buffers)"))
        adsp = os.environ.get("ADSP_LIBRARY_PATH", "")
        findings.append(_finding("ADSP_LIBRARY_PATH", INFO,
                                 adsp or "not set (qai_appbuilder sets it to its libs directory when QNNConfig.Config() runs)"))
    return findings


def check_windows_npu(probe=True):
    if not sys.platform.startswith("win") or not probe:
        return []
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
           "Get-PnpDevice -PresentOnly | Where-Object { $_.FriendlyName -match 'NPU|Hexagon' } | "
           "ForEach-Object { $_.FriendlyName + ' [' + $_.Status + ']' }"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return [_finding("NPU device", INFO, f"could not query Windows: {type(e).__name__}: {e}")]
    names = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    if names:
        bad = [n for n in names if "[OK]" not in n]
        return [_finding("NPU device", WARN if bad else OK, "; ".join(names))]
    return [_finding("NPU device", WARN, "Windows reports no device named NPU/Hexagon (driver missing or not a Snapdragon PC)")]


def _module_version(name):
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:  # noqa: BLE001
        return None


def check_onnxruntime():
    """The ONNX path of QNNContext imports the ``onnxruntime_qnn`` module (the QNN execution provider
    plugin). The 'onnxruntime-qnn' distribution of some releases is a different thing: an onnxruntime
    build with the QNN EP inside, which provides no such module, so the distribution name proves nothing."""
    findings = []
    ort_ver = _module_version("onnxruntime")
    if ort_ver is None:
        findings.append(_finding("onnxruntime", INFO, "not installed: .onnx models are unavailable"))
    else:
        findings.append(_finding("onnxruntime", OK, f"version {ort_ver}"))
    dist_ver = _module_version("onnxruntime-qnn")
    try:
        qnn_found = importlib.util.find_spec("onnxruntime_qnn") is not None
    except (ImportError, ValueError):
        qnn_found = False
    if not qnn_found:
        detail = ("module 'onnxruntime_qnn' (QNN execution provider plugin) is not importable: .onnx models run on "
                  "the CPU, or fail when strict_npu is set")
        if dist_ver:
            detail += f"; the installed 'onnxruntime-qnn' {dist_ver} distribution provides no such module"
        findings.append(_finding("onnxruntime_qnn", WARN, detail))
        if sys.platform.startswith("linux"):
            glibc = _glibc_version()
            if glibc and glibc < (2, 34):
                findings.append(_finding("onnxruntime-qnn on this Linux", WARN,
                                         f"glibc {glibc[0]}.{glibc[1]} is older than 2.34, which the Linux ARM64 onnxruntime-qnn wheel needs"))
        return findings
    try:
        mod = importlib.import_module("onnxruntime_qnn")
        findings.append(_finding("onnxruntime_qnn", OK, f"importable, version {getattr(mod, '__version__', dist_ver or '?')}"))
    except Exception as e:  # noqa: BLE001
        findings.append(_finding("onnxruntime_qnn", FAIL, f"import failed: {type(e).__name__}: {e}"))
    return findings


def check_environment():
    names = sorted(k for k in os.environ if k.startswith(("QAI_", "QNN_")) or k == "ADSP_LIBRARY_PATH")
    if not names:
        return [_finding("environment", INFO, "no QAI_* / QNN_* variables set")]
    def short(v):
        return v if len(v) <= 60 else v[:57] + "..."
    return [_finding("environment", INFO, ", ".join(f"{k}={short(os.environ[k])}" for k in names))]


def check_model(path):
    if not path:
        return []
    if not os.path.exists(path):
        return [_finding("model", FAIL, f"does not exist: {path}")]
    ext = os.path.splitext(path)[1].lower()
    size_mb = os.path.getsize(path) / (1024 * 1024) if os.path.isfile(path) else 0
    kinds = {".onnx": "ONNX (ONNX Runtime QNN EP)", ".bin": "QNN context binary", ".dlc": "QAIRT DLC",
             ".so": "QNN model library", ".dll": "QNN model library", ".tflite": "TFLite", ".pte": "ExecuTorch"}
    kind = kinds.get(ext)
    status = OK if kind else WARN
    return [_finding("model", status, f"{path} ({size_mb:.1f} MB, {kind or 'unknown extension ' + repr(ext)})")]


def run_checks(model=None, probe=True):
    """All findings as a list of dicts with ``check``, ``status`` and ``detail``."""
    findings = []
    for fn in (check_platform, check_package, check_libs, check_device_access):
        findings.extend(fn())
    findings.extend(check_windows_npu(probe))
    findings.extend(check_onnxruntime())
    findings.extend(check_environment())
    findings.extend(check_model(model))
    return findings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m qai_appbuilder.doctor", description="Check the qai_appbuilder environment.")
    ap.add_argument("--json", action="store_true", help="print the findings as JSON")
    ap.add_argument("--model", help="also check that this model file exists and has a known type")
    ap.add_argument("--no-probe", action="store_true", help="do not start helper processes (Windows: PowerShell NPU query)")
    args = ap.parse_args(argv)
    findings = run_checks(model=args.model, probe=not args.no_probe)
    if args.json:
        print(json.dumps(findings, indent=2))
    else:
        for f in findings:
            print(f"[{f['status'].upper():4}] {f['check']}: {f['detail']}")
        counts = {s: sum(1 for f in findings if f["status"] == s) for s in (FAIL, WARN)}
        print(f"\n{counts[FAIL]} failure(s), {counts[WARN]} warning(s).")
    return 1 if any(f["status"] == FAIL for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
