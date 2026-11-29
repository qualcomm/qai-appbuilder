# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""
setup_qairt_env.py - QAIModelBuilder QAIRT Environment Setup Helper

Handles environment detection, configuration generation, and verification
for the model-builder integration.

Usage:
    python setup_qairt_env.py --gen-config [--root ROOT_DIR]
    python setup_qairt_env.py --verify
    python setup_qairt_env.py --check-all
    python setup_qairt_env.py --install-python-deps
    python setup_qairt_env.py --install-inference-deps        # also auto-runs app-builder dep aggregation
    python setup_qairt_env.py --install-app-builder-deps      # standalone re-run of Pack dep aggregation
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import platform
from pathlib import Path


# ─── Platform detection ───────────────────────────────────────────────────────

def _detect_platform() -> str:
    """Return 'windows', 'linux', or 'unsupported'."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "unsupported"


def _detect_arch() -> str:
    """Return 'x86_64', 'aarch64', or 'unknown'."""
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    if machine in ("aarch64", "arm64"):
        return "aarch64"
    return "unknown"


# ─── Constants ────────────────────────────────────────────────────────────────

# Single source of truth for the default QAIRT version: scripts/qairt_release.json.
# This file is run BOTH as ``python -m scripts.setup.setup_qairt_env`` and as a
# bare file path (Setup.bat passes "%SETUP_HELPER%"), so we read the manifest
# directly by path rather than relying on ``scripts`` being importable.
def _load_default_qairt_version() -> str:
    release_json = Path(__file__).resolve().parent.parent / "qairt_release.json"
    with open(release_json, encoding="utf-8") as fh:
        return json.load(fh)["qairt_version"]


def _appbuilder_version(qairt_version: str) -> str:
    """``qai_appbuilder`` release matching a QAIRT version: its first three numeric parts.

    ``2.51.40.260930`` -> ``2.51.40``. The wheel is versioned and released with the
    SDK (https://github.com/qualcomm/qai-appbuilder/releases), so it must follow
    ``qairt_release.json`` instead of being pinned separately.
    """
    m = re.match(r"^(\d+\.\d+\.\d+)", qairt_version)
    if not m:
        raise ValueError(f"qairt_version {qairt_version!r} is not A.B.C[.build]")
    return m.group(1)


_DEFAULT_QAIRT_VERSION = _load_default_qairt_version()

# Default QAIRT SDK version — override via env var QAIRT_VERSION or --sdk-version CLI arg
QAIRT_SDK_VERSION = os.environ.get("QAIRT_VERSION", _DEFAULT_QAIRT_VERSION)


def _default_qairt_sdk_root(root=None):
    """Return the platform default SDK root for a repository.

    Linux has no absolute default -- it resolves against *root* (the
    repository root) so the SDK stays with the project rather than
    landing in the invoking user's HOME directory. When *root* is not
    supplied (module-level fallback), this file's own on-disk location
    is used to find the repo root.
    """
    if sys.platform == "win32":
        return rf"C:\Qualcomm\AIStack\QAIRT\{QAIRT_SDK_VERSION}"
    repo_root = (
        Path(root) if root is not None else Path(__file__).resolve().parents[2]
    )
    return str(repo_root / "qairt" / QAIRT_SDK_VERSION)


QAIRT_SDK_DEFAULT = (
    os.environ.get("QAIRT_SDK_ROOT") or _default_qairt_sdk_root()
)
QAIRT_DOWNLOAD_URL = os.environ.get(
    "QAIRT_DOWNLOAD_URL",
    f"https://softwarecenter.qualcomm.com/api/download/software/sdks/"
    f"Qualcomm_AI_Runtime_Community/All/{QAIRT_SDK_VERSION}/v{QAIRT_SDK_VERSION}.zip"
)
VS_COMMUNITY_BASE = r"C:\Program Files\Microsoft Visual Studio\2022\Community"
VS_VCVARSALL = rf"{VS_COMMUNITY_BASE}\VC\Auxiliary\Build\vcvarsall.bat"
VS_VC_TARGETS = rf"{VS_COMMUNITY_BASE}\MSBuild\Microsoft\VC\v170"
VS_ARM64_PLATFORM = rf"{VS_VC_TARGETS}\Platforms\ARM64"
VSWHERE = r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe"

CONFIG_FILENAME = "qairt_env.json"

# SDK validity markers per platform
QAIRT_SDK_VALID_MARKER_WIN = (
    Path("bin") / "x86_64-windows-msvc" / "qnn-onnx-converter"
)
QAIRT_SDK_VALID_MARKER_LINUX_X64 = (
    Path("bin") / "x86_64-linux-clang" / "qnn-onnx-converter"
)
QAIRT_SDK_VALID_MARKER_LINUX_ARM64 = (
    Path("bin") / "aarch64-oe-linux-gcc11.2" / "qnn-net-run"
)
QAIRT_MIN_VERSION_LINUX_AARCH64 = "2.47.0"


def _linux_qairt_marker(sdk: Path) -> Path:
    """Return the QAIRT tool required for the current Linux architecture."""
    relative = (
        QAIRT_SDK_VALID_MARKER_LINUX_ARM64
        if _detect_arch() == "aarch64"
        else QAIRT_SDK_VALID_MARKER_LINUX_X64
    )
    return sdk / relative


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _detect_vc_targets_path(vs_install_path: str) -> str:
    """Auto-detect the VCTargetsPath under a VS installation.

    Scans <vs_install_path>/MSBuild/Microsoft/VC/ for versioned directories
    (v170, v180, etc.) and returns the highest version found with a trailing
    backslash (as MSBuild expects).

    Falls back to v170 if detection fails (backwards compatible with VS 2022).
    """
    vc_base = os.path.join(vs_install_path, "MSBuild", "Microsoft", "VC")
    if not os.path.isdir(vc_base):
        # Fallback: assume v170 (VS 2022)
        return os.path.join(vs_install_path, "MSBuild", "Microsoft", "VC", "v170") + "\\"

    # Find all vNNN directories
    versions = []
    for entry in os.listdir(vc_base):
        if entry.startswith("v") and entry[1:].isdigit():
            versions.append(entry)

    if not versions:
        return os.path.join(vc_base, "v170") + "\\"

    # Sort numerically and pick the highest
    versions.sort(key=lambda v: int(v[1:]))
    best = versions[-1]
    return os.path.join(vc_base, best) + "\\"


def _detect_vs_cmake_path(vs_install_path: str) -> str:
    """Find the cmake.exe bundled with a VS installation.

    Returns the directory containing cmake.exe, or empty string if not found.
    Standard location: <vs>/Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/
    """
    cmake_dir = os.path.join(
        vs_install_path, "Common7", "IDE", "CommonExtensions",
        "Microsoft", "CMake", "CMake", "bin"
    )
    if os.path.isfile(os.path.join(cmake_dir, "cmake.exe")):
        return cmake_dir
    return ""


def _root_dir(override=None):
    """Return QAIModelBuilder root directory."""
    if override:
        return Path(override).resolve()
    # This script lives in tools/, so root is one level up
    return Path(__file__).resolve().parent.parent.parent


def _config_path(root):
    return root / "data" / "config" / CONFIG_FILENAME


def _resolve_venv(root, venv_name):
    """Resolve a managed venv without crossing Linux repository boundaries."""
    if _detect_platform() == "linux":
        return Path(root) / "envs" / venv_name

    candidates = []

    # Prefer the active managed venv on Windows.
    try:
        exe_parts = Path(sys.executable).resolve().parts
        if venv_name in exe_parts:
            idx = exe_parts.index(venv_name)
            candidates.append(Path(*exe_parts[:idx + 1]))
    except Exception:
        pass

    # The venvs live in <root>/envs on every platform (Setup.bat / _setup_env.bat create them there).
    candidates.append(Path(root) / "envs" / venv_name)

    for candidate in candidates:
        if _python_exe(candidate).exists():
            return candidate
    return candidates[-1]


def _venv_310_path(root):
    """Return the converter environment used on the current host."""
    if _detect_platform() == "linux":
        if _detect_arch() == "aarch64":
            return Path(root) / "envs" / "venv_aarch64_312"
        return Path(root) / "envs" / "venv_x86_64_310"
    return _resolve_venv(root, ".venv_x64_310")


def _venv_arm64_path(root):
    """Host-arch runtime venv (external path).

    Linux: aarch64 Python 3.12 venv (venv_aarch64_312).
    Windows: resolved by host arch — aarch64 -> .venv_arm64_313,
    x86_64 -> .venv_x64_313. The function name is retained for
    backward compatibility with existing callers; on x64 hosts it now
    yields the x64 runtime venv rather than the arm64 one.
    """
    if _detect_platform() == "linux":
        name = "venv_aarch64_312"
    elif _detect_arch() == "aarch64":
        name = ".venv_arm64_313"
    else:
        name = ".venv_x64_313"
    return _resolve_venv(root, name)


def _python_exe(venv: Path) -> Path:
    """Return the python executable path for a venv, platform-aware."""
    if sys.platform == "win32":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def _install_pycache_pth(root, venv: Path) -> None:
    """Install the bytecode-cache redirect ``.pth`` into *venv* (best-effort).

    Routes ``__pycache__`` for every process using this venv (IDE, bare
    ``python`` / ``pytest``, automation agents) into
    ``<root>/data/caches/pycache`` instead of the source tree. Idempotent.
    A failure here must never abort setup, so all errors are swallowed.
    """
    try:
        helper = Path(__file__).resolve().parent / "install_pycache_pth.py"
        python = _python_exe(venv)
        _run(
            f'"{python}" "{helper}" --venv "{venv}" --repo-root "{root}"',
            capture=False,
        )
    except Exception:  # noqa: BLE001 — never break setup on a cache-hook failure
        pass


def _print_ok(msg):
    print(f"  [OK]   {msg}")


def _print_warn(msg):
    print(f"  [WARN] {msg}")


def _print_err(msg):
    print(f"  [ERR]  {msg}")


def _print_info(msg):
    print(f"  [INFO] {msg}")


def _check_linux_aarch64_version(sdk: Path):
    """Verify QAIRT SDK on Linux aarch64 meets minimum version (2.47).

    Parses version from sdk directory name, then falls back to _version /
    qairt-version.txt inside the SDK. Exits with code 1 if version is known
    and too low; only warns if version cannot be determined.
    """
    ver_str = None

    # Try directory name first (e.g. "2.48.0.260626")
    version_re = re.compile(r"^(\d+\.\d+(?:\.\d+)*)")
    m = version_re.match(sdk.name)
    if m:
        ver_str = m.group(1)

    # Fallback: look for version files inside SDK
    if ver_str is None:
        for vfile in ["_version", "qairt-version.txt"]:
            candidate = sdk / vfile
            try:
                if candidate.is_file():
                    content = candidate.read_text(encoding="utf-8", errors="ignore").strip()
                    mv = version_re.match(content)
                    if mv:
                        ver_str = mv.group(1)
                        break
            except OSError:
                pass

    if ver_str is None:
        _print_warn(
            "Cannot determine SDK version; skipping version check. "
            f"Ensure QAIRT SDK >= {QAIRT_MIN_VERSION_LINUX_AARCH64} for Linux aarch64 NPU inference."
        )
        return

    try:
        ver_tuple = tuple(int(x) for x in ver_str.split("."))
        min_tuple = tuple(int(x) for x in QAIRT_MIN_VERSION_LINUX_AARCH64.split("."))
    except ValueError:
        _print_warn(f"Cannot parse SDK version '{ver_str}'; skipping version check.")
        return

    if ver_tuple < min_tuple:
        _print_err(
            f"QAIRT SDK {ver_str} does not support Linux aarch64 NPU inference "
            f"(minimum: {QAIRT_MIN_VERSION_LINUX_AARCH64})"
        )
        sys.exit(1)


def _check_file(path, label):
    exists = Path(path).exists()
    if exists:
        _print_ok(f"{label}: {path}")
    else:
        _print_err(f"{label} NOT FOUND: {path}")
    return exists


#: Upper bound for one install command. Generous on purpose - tensorflow / torch wheels are hundreds of MB on slow
#: links - but finite: a stalled pip / uv used to hang setup forever.
_RUN_TIMEOUT_SEC = 3 * 60 * 60


def _kill_tree(pid):
    """Kill a process and everything it started (shell=True: cmd.exe -> pip / uv -> ...)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        else:
            os.killpg(os.getpgid(pid), 9)
    except Exception:  # noqa: BLE001 - best effort
        pass


def _run(cmd, capture=True, timeout=_RUN_TIMEOUT_SEC):
    try:
        pipe = subprocess.PIPE if capture else None
        proc = subprocess.Popen(
            cmd, stdout=pipe, stderr=pipe, text=True, shell=True,
            start_new_session=(os.name != "nt"),
        )
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            out, err = proc.communicate()
            msg = f"timed out after {timeout} s: {cmd}"
            _print_err(msg)
            return False, (out or "").strip(), msg
        return proc.returncode == 0, (out or "").strip(), (err or "").strip()
    except Exception as e:
        return False, "", str(e)


def _batch_check_imports(python, import_names):
    """Check importability of multiple packages in a single subprocess call.

    Uses importlib.util.find_spec — no module initialization, so it's fast
    even for heavy packages like torch or tensorflow.
    Returns a set of import names that are available.
    """
    parts = ["import importlib.util as _u, json as _j", "_r={}"]
    for name in import_names:
        parts.append(f"_r['{name}']=_u.find_spec('{name}') is not None")
    parts.append("print(_j.dumps(_r))")
    script = "; ".join(parts)
    ok, out, _ = _run(f'"{python}" -c "{script}"', timeout=300)
    if not ok or not out:
        return set()
    try:
        return {k for k, v in json.loads(out).items() if v}
    except Exception:
        return set()


# ─── Check functions ──────────────────────────────────────────────────────────

def check_venv_310(root):
    """Check x86_64 Python 3.10 venv."""
    venv = _venv_310_path(root)
    python = _python_exe(venv)
    if not python.exists():
        _print_err(f"venv_310 not found: {python}")
        return False

    ok, out, _ = _run(f'"{python}" -c "import platform; print(platform.machine(), platform.python_version())"')
    if ok:
        _print_ok(f"venv_310 Python: {out}")
        if "AMD64" not in out and "x86_64" not in out.lower():
            _print_warn("venv_310 may not be x86_64 architecture")
    else:
        _print_err(f"venv_310 Python not executable: {python}")
        return False
    return True


def check_qairt_sdk(sdk_root=None):
    """Check QAIRT SDK installation."""
    if _detect_platform() == "linux":
        arch = _detect_arch()
        if arch != "aarch64":
            _print_info("[SKIP] QAIRT SDK not applicable on Linux x86_64 (no NPU)")
            return True
        # Linux aarch64: check SDK exists and version
        sdk = Path(sdk_root or QAIRT_SDK_DEFAULT)
        if not _linux_qairt_marker(sdk).exists():
            _print_warn(f"QAIRT SDK not found: {sdk}")
            return False
        _check_linux_aarch64_version(sdk)
        _print_ok(f"QAIRT SDK: {sdk}")
        return True

    sdk = Path(sdk_root or QAIRT_SDK_DEFAULT)
    ok = True

    tools = [
        sdk / "bin" / "x86_64-windows-msvc" / "qnn-onnx-converter",
        sdk / "bin" / "aarch64-windows-msvc" / "qnn-model-lib-generator",
        sdk / "bin" / "aarch64-windows-msvc" / "qnn-context-binary-generator.exe",
        sdk / "lib" / "aarch64-windows-msvc" / "QnnHtp.dll",
        sdk / "lib" / "aarch64-windows-msvc" / "QnnHtpNetRunExtensions.dll",
        sdk / "lib" / "python",
    ]

    for t in tools:
        if not t.exists():
            _print_err(f"QAIRT tool missing: {t}")
            ok = False
        else:
            _print_ok(f"QAIRT tool: {t.name}")

    return ok


def check_vs2022(verbose=True):
    """Check VS 2022 Community with ARM64 support.

    NOT called by verify_all()/check_all_json() any more: Visual Studio is not required (only the
    DLC flow is supported). Kept only for manual use / the legacy DLL flow.
    """
    if _detect_platform() != "windows":
        _print_info("[SKIP] Visual Studio not applicable on Linux")
        return True

    ok = True

    if not Path(VSWHERE).exists():
        if verbose:
            _print_warn("vswhere.exe not found - VS 2022 may not be installed")
            _print_info("Install VS 2022 Community:")
            _print_info("  winget install Microsoft.VisualStudio.2022.Community")
        return False

    if not Path(VS_VCVARSALL).exists():
        if verbose:
            _print_err(f"vcvarsall.bat not found: {VS_VCVARSALL}")
            _print_info("Install 'Desktop development with C++' workload in VS 2022")
        ok = False
    else:
        _print_ok(f"vcvarsall.bat: {VS_VCVARSALL}")

    if not Path(VS_ARM64_PLATFORM).exists():
        if verbose:
            _print_err(f"VS ARM64 platform not found: {VS_ARM64_PLATFORM}")
            _print_info("Install 'MSVC v143 - VS 2022 C++ ARM64 build tools' via VS Installer:")
            _print_info(
                r'  "C:\Program Files (x86)\Microsoft Visual Studio\Installer\vs_installer.exe" '
                r'modify --installPath "C:\Program Files\Microsoft Visual Studio\2022\Community" '
                r'--add Microsoft.VisualStudio.Component.VC.Tools.ARM64 --quiet'
            )
        ok = False
    else:
        _print_ok(f"VS ARM64 platform: {VS_ARM64_PLATFORM}")

    return ok


def check_qai_appbuilder(root):
    """Check qai_appbuilder in the host-arch runtime .venv."""
    if _detect_platform() == "linux" and _detect_arch() != "aarch64":
        _print_info("[SKIP] qai_appbuilder not available on Linux x86_64")
        return True

    venv = _venv_arm64_path(root)
    python = _python_exe(venv)
    if not python.exists():
        _print_err(f"Runtime .venv not found: {python}")
        _print_info("Run Setup.bat first")
        return False

    ok, out, err = _run(
        f'"{python}" -c "import qai_appbuilder; '
        f'print(getattr(qai_appbuilder, \'__version__\', \'installed\'))"'
    )
    if ok:
        _print_ok(f"qai_appbuilder: {out}")
    else:
        _print_err(f"qai_appbuilder not available: {err}")
        if _detect_platform() == "linux":
            _print_info("Run setup.sh to install qai_appbuilder")
        else:
            _print_info("Run Setup.bat to install qai_appbuilder")
        return False
    return True


def check_inference_deps(root):
    """Check Pillow and numpy in the host-arch runtime .venv."""
    venv = _venv_arm64_path(root)
    python = _python_exe(venv)
    if not python.exists():
        return False

    all_ok = True
    for pkg in ["PIL", "numpy"]:
        ok, out, _ = _run(f'"{python}" -c "import {pkg}; print({pkg}.__version__)"')
        if ok:
            _print_ok(f"{pkg}: {out}")
        else:
            _print_warn(f"{pkg} not installed in .venv")
            all_ok = False
    return all_ok


def check_converter_deps(root):
    """The x64 conversion venv imports the conversion stack (onnx, torch); verify used to stop at "python runs"."""
    python = _python_exe(_venv_310_path(root))
    if not python.exists():
        return False
    all_ok = True
    for pkg in ["onnx", "torch"]:
        ok, out, _ = _run(f'"{python}" -c "import {pkg}; print({pkg}.__version__)"', timeout=600)
        if ok:
            _print_ok(f"{pkg}: {out}")
        else:
            _print_warn(f"{pkg} not importable in venv_310")
            all_ok = False
    return all_ok


# ─── Generate config ──────────────────────────────────────────────────────────

def gen_config(root, sdk_root=None, host_arch=None):
    """Generate data/config/qairt_env.json."""
    root = Path(root)
    # Re-evaluate QAIRT_SDK_ROOT env var at call time (not just module import time)
    # so callers setting os.environ["QAIRT_SDK_ROOT"] before calling gen_config see
    # the updated value without needing to also pass --sdk-root explicitly.
    if sdk_root is None:
        _sdk_root_env = os.environ.get("QAIRT_SDK_ROOT", "")
        sdk = (
            Path(_sdk_root_env)
            if _sdk_root_env
            else Path(_default_qairt_sdk_root(root))
        )
    else:
        sdk = Path(sdk_root)
    config_file = _config_path(root)
    config_file.parent.mkdir(parents=True, exist_ok=True)

    # ── Linux path ────────────────────────────────────────────────────────────
    if _detect_platform() == "linux":
        arch = _detect_arch()
        if not _linux_qairt_marker(sdk).exists():
            if arch == "aarch64":
                _print_warn(
                    "QAIRT SDK not found on Linux aarch64; NPU inference will be unavailable"
                )
            else:
                _print_warn(
                    "QAIRT SDK not found on Linux x86_64; model conversion features will be unavailable"
                )
        elif arch == "aarch64":
            _check_linux_aarch64_version(sdk)

        _actual_version = sdk.name if sdk.exists() else QAIRT_SDK_VERSION
        # On Linux aarch64, venv_x86_64_310 is never created; point
        # python_x64_venv at venv_aarch64_312 so Step 11d/11e resolve
        # a venv that actually exists on this platform.
        _linux_x64_venv = (
            _venv_arm64_path(root) if arch == "aarch64" else _venv_310_path(root)
        )
        config = {
            "_comment": "Auto-generated by setup_qairt_env.py. Do not edit manually.",
            "_version": _actual_version,
            "qairt_sdk_root": str(sdk),
            "qairt_download_url": QAIRT_DOWNLOAD_URL,
            "python_x64_venv": str(_linux_x64_venv),
            "python_arm64_venv": str(_venv_arm64_path(root)),
            "vs_vcvarsall": "",
            "vc_targets_path": "",
            "vs_cmake_path": "",
            "qairt_lib_dir": "",
            "platform": "linux",
            "arch": arch,
        }
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        print(f"[OK] Generated: {config_file}")
        print(f"     QAIRT SDK root: {config.get('qairt_sdk_root', '?')}")
        return config

    # ── Windows path: SDK path validation — NO fallback ───────────────────────
    # The configured version (from scripts/qairt_release.json) is the ONLY SDK
    # this project is validated against. If it is not present/complete on disk,
    # FAIL LOUDLY instead of silently retargeting a different on-disk version:
    # another QAIRT version may be ABI/operator-incompatible with our toolchain,
    # so quietly pointing qairt_env.json at it would produce a config that
    # "works" but yields wrong/broken conversions. The operator must install the
    # pinned version (or pass an explicit --sdk-root) before config generation.
    _sdk_valid_marker = sdk / QAIRT_SDK_VALID_MARKER_WIN
    if not _sdk_valid_marker.exists():
        _print_err(f"QAIRT SDK not found or incomplete: {sdk}")
        _print_err(f"Expected converter tool: {_sdk_valid_marker}")
        _print_err(
            "Refusing to fall back to a different on-disk QAIRT version — it may "
            "be incompatible with this project's toolchain."
        )
        _print_err(
            "Install the pinned QAIRT SDK (see scripts/qairt_release.json), or "
            "pass --sdk-root pointing at a valid install, then re-run."
        )
        # Non-zero exit so Setup.bat / callers can detect the failure and stop
        # rather than proceed with a bogus config.
        sys.exit(1)

    # Visual Studio is NOT used (only the DLC flow is supported, which needs no compiler), so
    # these keys are written empty. They are kept in the JSON for backward compatibility with
    # readers that do cfg.get("vs_vcvarsall", "") etc.
    vcvarsall = ""
    vc_targets = ""
    vs_cmake_path = ""

    # By here the pinned SDK exists on disk (else we exited above), so its
    # directory name is the authoritative installed version.
    _actual_version = sdk.name

    # Per-arch venv paths (literal, arch-independent meaning preserved for
    # backward compat) plus the host-arch-resolved runtime venv/subdir.
    _arm64_venv = _resolve_venv(root, ".venv_arm64_313")
    _x64_venv = _resolve_venv(root, ".venv_x64_313")
    # host_arch override: Setup.bat passes --host-arch to honour --arch x64 on
    # ARM64 WoS (where platform.machine() always returns "ARM64" regardless of
    # the intended install arch). Normalise the Setup.bat convention ("arm64" /
    # "x64") to our internal representation ("aarch64" / "x86_64").
    if host_arch:
        _ha = host_arch.lower()
        _arch = "aarch64" if _ha == "arm64" else "x86_64"
    else:
        _arch = _detect_arch()
    if _arch == "aarch64":
        _runtime_venv = _arm64_venv
        _runtime_subdir = "arm64x-windows-msvc"
    else:
        _runtime_venv = _x64_venv
        _runtime_subdir = "x86_64-windows-msvc"

    config = {
        "_comment": "Auto-generated by setup_qairt_env.py. Do not edit manually.",
        "_version": _actual_version,
        "qairt_sdk_root": str(sdk),
        "qairt_download_url": QAIRT_DOWNLOAD_URL,
        "python_x64_venv": str(_venv_310_path(root)),
        "python_arm64_venv": str(_arm64_venv),
        "python_runtime_venv": str(_runtime_venv),
        "qairt_runtime_subdir": _runtime_subdir,
        "vs_vcvarsall": vcvarsall,
        "vc_targets_path": vc_targets,
        "vs_cmake_path": vs_cmake_path,
        "platform": "windows",
        "arch": _arch,
    }

    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)

    print(f"[OK] Generated: {config_file}")
    # Print only a compact summary instead of dumping the full multi-line JSON
    # (the complete config is already persisted to config_file). This keeps the
    # Setup.bat install log readable; inspect config_file for full details.
    print(f"     QAIRT SDK root: {config.get('qairt_sdk_root', '?')}")
    return config


# ─── Install Python deps ──────────────────────────────────────────────────────

def install_python_deps(root):
    """Install QAIRT converter dependencies into venv_310 (x86_64 Python 3.10).

    Package versions are pinned to match the validated QAIRT 2.45 toolchain.
    torch/torchvision use the CPU-only PyTorch index (x86_64 venv_310 is for
    model conversion only, not GPU inference).
    """
    venv = _venv_310_path(root)
    python = _python_exe(venv)

    if not python.exists():
        _python310 = shutil.which("python3.10")
        if not _python310:
            _print_err(
                "python3.10 not found on PATH — cannot create venv_310.\n"
                "  Install with: sudo apt install python3.10 python3.10-venv"
            )
            return False
        _print_info(f"Creating venv_310 at {venv} ...")
        venv.mkdir(parents=True, exist_ok=True)
        _ok, _, _err = _run(f'"{_python310}" -m venv "{venv}"', capture=False)
        if not _ok or not python.exists():
            _print_err(f"Failed to create venv_310: {_err}")
            return False
        _print_ok(f"venv_310 created: {venv}")
        _install_pycache_pth(root, venv)

    # ── Pinned package list for QAIRT 2.45 converter environment ─────────────
    # venv_310 is x86_64 Python 3.10 (model conversion only, not GPU inference).
    # Most packages install from PyPI; torch/torchvision use the CPU-only
    # PyTorch index (use_torch_index=True) to avoid pulling CUDA wheels
    # (nvidia-cudnn-cu13 etc.) that PyPI's default Linux x86_64 torch includes.
    #
    # Version selection rationale (validated against QAIRT 2.45):
    #   torch (latest)   : torch 2.x uses new ONNX exporter (~4x faster export for large models)
    #                      opset 18 is minimum for torch 2.x; numpy 1.26.x compatible
    #   torchvision (latest): matches latest torch
    #   onnxscript       : REQUIRED for torch 2.x new ONNX exporter (torch.onnx.export)
    #   numpy<2          : pinned to 1.26.x; onnx 1.19.1 + ml_dtypes 0.5.x validated combination
    #   tensorflow (latest): 2.16+ required; works with numpy 1.26.x
    #   onnx==1.19.1     : validated combination with numpy<2 + ml_dtypes>=0.5.0
    #   ml_dtypes>=0.5.0 : required by onnx 1.19.1 at import time; 0.5.x validated with numpy 1.26.4
    #   onnxruntime==1.23.2: latest; numpy 1.26.x compatible
    #   onnxsim==0.4.36  : validated ONNX simplification
    #   tflite==2.18.0   : validated TFLite model export
    #   opencv-python==4.11.0.86: last version supporting numpy<2 (4.12+ requires numpy>=2)
    #   NOTE: basicsr users must patch degradations.py for torchvision >= 0.16
    #         (functional_tensor removed; use try/except ImportError fallback)
    #
    # Format: (pip_spec, import_name, use_torch_index)
    # fmt: off
    packages = [
        # ── protobuf ──────────────────────────────────────────────────────
        # Listed explicitly for visibility; uv resolves the compatible version
        # automatically alongside onnx and tensorflow in a single batch install.
        ("protobuf",                "google.protobuf",  False),
        # ── QAIRT converter core ──────────────────────────────────────────
        # onnx 1.19.1 + ml_dtypes>=0.5.0 + numpy<2: validated combination.
        # ml_dtypes is listed explicitly because onnx 1.19.1 imports it at
        # __init__ time; pip/uv pulls it automatically but explicit pinning
        # prevents accidental upgrade to a future incompatible version.
        ("numpy==1.26.4",            "numpy",           False),  # locked: validated with onnx 1.19.1 + ml_dtypes 0.5.1 + opencv 4.11
        ("ml_dtypes==0.5.1",        "ml_dtypes",        False),  # locked: required by onnx 1.19.1 at import time
        ("onnx==1.19.1",            "onnx",             False),
        ("onnxruntime==1.23.2",     "onnxruntime",      False),
        ("onnxsim==0.4.36",         "onnxsim",          False),
        ("pandas",                  "pandas",           False),  # required by qnn-onnx-converter arch_linter
        # ── Model export (pinned versions) ───────────────────────────────
        # torch/torchvision: use +cpu local-version suffix so pip can ONLY
        # find these wheels on the CPU index (PyPI has no +cpu builds).
        # Combined with --extra-index-url this is the most reliable way to
        # avoid pulling CUDA wheels (nvidia-cudnn-cu13, nvidia-nccl-cu13 …).
        ("torch==2.11.0+cpu",       "torch",            True),   # +cpu: only on CPU index, never on PyPI
        ("torchvision==0.26.0+cpu", "torchvision",      True),   # +cpu: only on CPU index, never on PyPI
        ("onnxscript",              "onnxscript",       False),  # REQUIRED for torch 2.x ONNX exporter
        # ── TensorFlow / TFLite ──────────────────────────────────────────
        ("tensorflow==2.21.0",      "tensorflow",       False),
        ("tflite==2.18.0",          "tflite",           False),
        # ── Image pre/post-processing ─────────────────────────────────────
        ("Pillow",                  "PIL",              False),
        ("opencv-python==4.11.0.86", "cv2",             False),  # locked: last version supporting numpy<2; 4.12+ requires numpy>=2
        # ── Data science / utilities ──────────────────────────────────────
        ("scipy",                   "scipy",            False),
        ("matplotlib",              "matplotlib",       False),
        ("tqdm",                    "tqdm",             False),
        ("pyyaml",                  "yaml",             False),  # required by qai_inspect_onnxio.py
        ("requests",                "requests",         False),
    ]
    # fmt: on

    # Linux: substitute opencv-python → opencv-python-headless (no GUI deps)
    if _detect_platform() == "linux":
        packages = [
            (spec.replace("opencv-python==", "opencv-python-headless=="), imp, use_idx)
            if spec.startswith("opencv-python==") else (spec, imp, use_idx)
            for spec, imp, use_idx in packages
        ]

    uv_linux = root / "data" / "bin" / "uv" / "uv"
    uv_win = root / "data" / "bin" / "uv" / "uv.exe"
    if _detect_platform() == "linux":
        _uv_which = shutil.which("uv")
        uv = uv_linux if uv_linux.exists() else (Path(_uv_which) if _uv_which else None)
    else:
        uv = uv_win if uv_win.exists() else None

    # Every spec is handed to the installer on every run, not only the ones whose module is missing: an
    # import-name check ignores versions (numpy 2.x passed for "numpy==1.26.4") and accepts a package an
    # interrupted install left half-written, which then never got repaired. When everything already matches,
    # uv / pip finish quickly without downloading anything.
    to_install = [(pip_spec, use_torch_index) for pip_spec, _imp, use_torch_index in packages]

    print(f"[INFO] Installing / checking {len(to_install)} packages in venv_310...")

    # CPU-only PyTorch index: avoids pulling CUDA wheels (nvidia-cudnn-cu13 etc.)
    # from PyPI on Linux x86_64 where the default torch build includes CUDA.
    _torch_cpu_index = "https://download.pytorch.org/whl/cpu"
    _TORCH_FINDLINKS_CN = "https://mirrors.aliyun.com/pytorch-wheels/cpu/"

    # Separate packages: normal (PyPI) vs torch (CPU-only index)
    to_install_normal = [spec for spec, use_idx in to_install if not use_idx]
    to_install_torch = [spec for spec, use_idx in to_install if use_idx]

    if uv and uv.exists():
        # Batch-install normal packages via uv
        install_ok = True
        if to_install_normal:
            specs = " ".join(f'"{s}"' for s in to_install_normal)
            print(f"[INFO] Batch-installing {len(to_install_normal)} packages via uv...")
            ok, _, _ = _run(f'"{uv}" pip install {specs} --python "{python}"', capture=False)
            if not ok:
                _print_warn("Batch install failed, retrying one-by-one...")
                for spec in to_install_normal:
                    print(f"[INFO] Installing {spec}...")
                    ok2, _, _ = _run(f'"{uv}" pip install "{spec}" --python "{python}"', capture=False)
                    if not ok2:
                        _print_err(f"Failed to install {spec}")
                        install_ok = False
    else:
        install_ok = True

    # Install torch/torchvision with CPU-only index.
    # Use +cpu version suffix (e.g. torch==2.11.0+cpu) so pip can ONLY find
    # the wheel on the CPU extra-index — PyPI has no +cpu builds, so there is
    # no risk of accidentally pulling the CUDA wheel regardless of uv/pip
    # fallback behaviour.  --extra-index-url (not --index-url) keeps PyPI
    # available for the wheel's own non-CUDA dependencies.
    # One pip call for both (separately, torchvision could re-resolve torch). The +cpu wheels exist only on
    # the PyTorch index, so under the cn profile they come from the aliyun mirror (find-links; same source
    # as install_builder_env.py), with the official index as the fallback - and the other way round.
    if to_install_torch:
        specs = " ".join(f'"{s}"' for s in to_install_torch)
        cn = os.environ.get("QAI_NET_PROFILE", "").lower() == "cn"
        sources = [f"--find-links {_TORCH_FINDLINKS_CN}", f"--extra-index-url {_torch_cpu_index}"]
        if not cn:
            sources.reverse()
        print(f"[INFO] Installing {' + '.join(to_install_torch)} (CPU-only, pip)...")
        ok = False
        for src in sources:
            ok, _, _ = _run(f'"{python}" -m pip install {specs} {src}', capture=False)
            if ok:
                break
            _print_warn(f"torch install via {src.split()[-1]} failed; trying the other source...")
        if not ok:
            _print_err(f"Failed to install {' + '.join(to_install_torch)}")
            install_ok = False

    if not (uv and uv.exists()):
        # pip fallback for normal packages (uv not available)
        _uv_label = "uv" if _detect_platform() == "linux" else "uv.exe"
        _print_warn(f"{_uv_label} not found, falling back to pip for normal packages...")
        for spec in to_install_normal:
            print(f"[INFO] Installing {spec}...")
            ok, _, err = _run(f'"{python}" -m pip install "{spec}" --quiet', capture=False)
            if not ok:
                _print_err(f"Failed to install {spec}")
                install_ok = False

    return install_ok


def install_inference_deps(root):
    """Install inference dependencies into the host-arch runtime .venv."""
    venv = _venv_arm64_path(root)
    python = _python_exe(venv)

    if not python.exists():
        if _detect_platform() == "linux":
            _python312 = shutil.which("python3.12")
            if not _python312:
                _print_err(
                    "python3.12 not found on PATH — cannot create venv_aarch64_312.\n"
                    "  Install with: sudo apt install python3.12 python3.12-venv"
                )
                return False
            _print_info(f"Creating venv_aarch64_312 at {venv} ...")
            venv.mkdir(parents=True, exist_ok=True)
            _ok, _, _err = _run(f'"{_python312}" -m venv "{venv}"', capture=False)
            if not _ok or not python.exists():
                _print_err(f"Failed to create venv_aarch64_312: {_err}")
                return False
            _print_ok(f"venv_aarch64_312 created: {venv}")
            _install_pycache_pth(root, venv)
        else:
            # Windows: venv must be pre-created by Setup.bat; not created here.
            _print_err(f"Runtime .venv not found: {python}")
            return False

    # Find uv (platform-aware)
    if _detect_platform() == "linux":
        uv_local = root / "data" / "bin" / "uv" / "uv"
        _uv_which = shutil.which("uv")
        uv = uv_local if uv_local.exists() else (Path(_uv_which) if _uv_which else None)
        if not uv:
            _print_warn("uv not found; falling back to pip (slower)."
                        " Install uv for faster installs: curl -LsSf https://astral.sh/uv/install.sh | sh")
    else:
        uv = root / "data" / "bin" / "uv" / "uv.exe"
        if not uv.exists():
            _print_err(f"uv.exe not found: {uv}")
            return False

    # Common inference + post-processing libraries for ARM64 .venv
    # Format: (pip_spec, import_name, use_torch_index)
    # use_torch_index=True for torch/torchvision when ARM64 Windows wheels are needed.
    # On Linux: torch/torchvision aarch64 CPU wheels use the same PyTorch index.
    # fmt: off
    if _detect_platform() == "linux":
        packages = [
            # ── Image processing ──────────────────────────────────────────────
            ("Pillow",                      "PIL",              False),
            # Locked to 4.11.0.86: last version supporting numpy<2.
            # opencv 5.x requires numpy>=2 which conflicts with onnx 1.19.1.
            ("opencv-python-headless==4.11.0.86", "cv2",       False),
            # ── Numerical / data ──────────────────────────────────────────────
            # numpy pinned to 1.26.4: validated with onnx 1.19.1 + ml_dtypes 0.5.1
            ("numpy==1.26.4",               "numpy",            False),
            ("ml_dtypes==0.5.1",            "ml_dtypes",        False),
            ("pandas",                      "pandas",           False),
            # ── ONNX converter toolchain ──────────────────────────────────────
            # On Linux aarch64 this venv serves as both the inference venv AND
            # the converter venv (venv_x86_64_310 is not created on this arch).
            ("protobuf",                    "google.protobuf",  False),
            ("onnx==1.19.1",                "onnx",             False),
            ("onnxruntime",                 "onnxruntime",      False),
            ("onnxsim==0.4.36",             "onnxsim",          False),
            ("onnxscript",                  "onnxscript",       False),
            # ── Visualization / utilities ─────────────────────────────────────
            ("matplotlib",                  "matplotlib",       False),
            ("tqdm",                        "tqdm",             False),
            ("pyyaml",                      "yaml",             False),
            ("requests",                    "requests",         False),
            # ── PyTorch (Linux aarch64) ───────────────────────────────────────
            # IMPORTANT: install torch/torchvision BEFORE ultralytics.
            # ultralytics lists torch as a dependency; if torch is not yet
            # installed when ultralytics is installed, pip will pull in the
            # PyPI CUDA version (nvidia-cudnn-cu13, cuda-toolkit …).
            # By installing CPU torch first, ultralytics sees it already
            # present and skips the CUDA pull.
            # Try CPU-only index first; falls back to PyPI if no aarch64 wheel.
            ("torch",                       "torch",            True),
            ("torchvision",                 "torchvision",      True),
            # ── Object detection / vision ─────────────────────────────────────
            # ultralytics 8.4.128: validated on linux aarch64 with numpy 1.26.4
            # NOTE: ultralytics pulls in opencv-python 5.x (numpy>=2 required);
            # we re-pin opencv-python and numpy AFTER ultralytics below.
            ("ultralytics==8.4.128",        "ultralytics",      False),
            # tensorflow/tflite: no official arm64 Linux wheels — skip
            #
            # ── Re-pin numpy + opencv + scipy LAST (ultralytics pulls opencv-python 5.x
            #    which requires numpy>=2; re-pinning here ensures the final state
            #    is numpy==1.26.4 + opencv-python==4.11.0.86 + scipy<1.15) ──────────
            ("opencv-python==4.11.0.86",    "cv2",              False),
            # scipy<1.15: 1.15+ requires numpy>=2.0; must be re-pinned after
            # ultralytics raises numpy to 2.5.2 (via opencv-python 5.x dep)
            ("scipy<1.15",                  "scipy",            False),
            ("numpy==1.26.4",               "numpy",            False),
            # ── QAI Appbuilder (Linux aarch64 wheel on PyPI) ──────────────────────────────────
            (f"qai-appbuilder=={_appbuilder_version(_DEFAULT_QAIRT_VERSION)}", "qai_appbuilder", False),
        ]
    elif _detect_arch() == "aarch64":
        packages = [
            # ── Image processing ──────────────────────────────────────────────
            ("Pillow",          "PIL",          False),
            # opencv / MarkupSafe / soundfile / kaldi-native-fbank used to come from
            # vendor/whl/ (vendor-deps.7z). PyPI has native cp313 win_arm64 wheels for all
            # of them now, so they install like on x64. (pyclipper is no longer installed:
            # nothing in this repo imports it, and PyPI has no win_arm64 wheel.)
            ("opencv-python-headless", "cv2",   False),
            # ── Numerical / data ──────────────────────────────────────────────
            ("numpy",           "numpy",        False),
            ("scipy",           "scipy",        False),
            # ── Pack post-processing deps ───────────────────────────────────
            ("MarkupSafe",          "markupsafe",         False),
            # >=0.14.0: 0.13.1 on PyPI is the generic wheel without libsndfile.
            ("soundfile>=0.14.0",   "soundfile",          False),
            ("kaldi-native-fbank",  "kaldi_native_fbank", False),
            # ── Visualization / utilities ─────────────────────────────────────
            ("matplotlib",      "matplotlib",   False),
            ("tqdm",            "tqdm",         False),
            ("pyyaml",          "yaml",         False),
            ("requests",        "requests",     False),
            # ── ONNXRuntime-QNN (NPU + CPU execution providers) ───────────────
            # Provides QNNExecutionProvider so PRECOMPILED_QNN_ONNX / EPContext
            # `.onnx` models load on the Hexagon NPU (CPU fallback included). The
            # import name is plain ``onnxruntime``; in the ARM64 inference venv we
            # never install the *standard* ``onnxruntime`` (that one lives in the
            # x64 conversion venv), so probing ``onnxruntime`` here is safe — a hit
            # means the QNN build is already present. ARM64 Windows cp313 wheel is
            # on PyPI, so NO --index-url. Mutually exclusive with standard
            # ``onnxruntime`` (installing one uninstalls the other).
            ("onnxruntime-qnn==1.24.4", "onnxruntime", False),
            # ── PyTorch (ARM64 Windows — ONLY these need --index-url) ─────────
            # ARM64 Windows wheels are NOT on PyPI; must use PyTorch ARM64 index
            ("torch",           "torch",        True),
            ("torchvision",     "torchvision",  True),
        ]
    else:
        # ── Windows x64 ────────────────────────────────────────────────────────
        # Everything resolves from PyPI (no vendored win_arm64 wheels). CPU
        # inference backend: standard onnxruntime (QnnCpu via .dlc), qai-appbuilder
        # x64 wheel, and torch/torchvision x64 wheels (published on PyPI — NO
        # --index-url). opencv + markupsafe/pyclipper/soundfile/kaldi_native_fbank
        # are all available on PyPI for x64.
        packages = [
            # ── Image processing ──────────────────────────────────────────────
            ("Pillow",                  "PIL",          False),
            ("opencv-python-headless",  "cv2",          False),
            # ── Numerical / data ──────────────────────────────────────────────
            ("numpy",                   "numpy",        False),
            ("scipy",                   "scipy",        False),
            # ── Visualization / utilities ─────────────────────────────────────
            ("matplotlib",              "matplotlib",   False),
            ("tqdm",                    "tqdm",         False),
            ("pyyaml",                  "yaml",         False),
            ("requests",                "requests",     False),
            # ── Pack post-processing deps ───────────────────────────────────────
            ("MarkupSafe",              "markupsafe",   False),
            ("pyclipper",               "pyclipper",    False),
            ("soundfile",               "soundfile",    False),
            ("kaldi-native-fbank",      "kaldi_native_fbank", False),
            # ── ONNXRuntime (CPU EP; onnxruntime-qnn is Windows ARM64 only) ───
            ("onnxruntime",             "onnxruntime",  False),
            # qai-appbuilder is NOT listed: the PyPI win_amd64 wheel is an ARM64EC build that cannot load on
            # an Intel/AMD CPU. x64 gets the GitHub release wheel (<tag>.1) from _setup_env.bat
            # :install_qai_appbuilder / Setup.bat :qai_appbuilder_x64, which run before this step.
            # ── PyTorch (x64 Windows wheels ARE on PyPI) ──────────────────────
            # Flagged True only to merge them into ONE job (see below); on x64 that job uses no --index-url.
            ("torch",                   "torch",        True),
            ("torchvision",             "torchvision",  True),
        ]
    # fmt: on
    print(f"[INFO] Installing {len(packages)} inference packages into .venv...")

    # Every job runs on every call (see install_python_deps): the import-name check accepted wrong versions,
    # half-written packages and - on ARM64 - a standard onnxruntime in place of onnxruntime-qnn.
    failed = []

    # Build the install jobs. Every package that comes from the PyTorch index
    # (torch + torchvision) is merged into ONE job at the position of the first
    # one: installed one by one, `torch` resolves to the newest release and
    # `torchvision` then pins an older torch, so uv installs and then replaces
    # torch (a wasted ~70 MB download + install). A single resolve picks a
    # matching pair at once. Order is kept (torch still precedes ultralytics).
    jobs = []
    torch_job = None
    for pip_spec, import_name, use_torch_index in packages:
        if use_torch_index:
            if torch_job is None:
                torch_job = {"specs": [], "torch": True}
                jobs.append(torch_job)
            torch_job["specs"].append(pip_spec)
        else:
            jobs.append({"specs": [pip_spec], "torch": False})

    for job in jobs:
        use_torch_index = job["torch"]
        label = " + ".join(job["specs"])
        pip_spec = " ".join(f'"{s}"' for s in job["specs"])  # ready to splice into a command line

        print(f"[INFO] Installing {label}...")
        # Build index URL for torch/torchvision
        if use_torch_index:
            if _detect_platform() == "linux":
                _torch_index = "https://download.pytorch.org/whl/cpu"
            elif _detect_arch() == "aarch64":
                _torch_index = "https://download.pytorch.org/whl"
            else:
                _torch_index = None  # Windows x64: PyPI (mirrored) - merged job only
        else:
            _torch_index = None

        if _torch_index and _detect_platform() == "linux":
            # On Linux, always use pip (not uv) for torch/torchvision.
            # Try CPU-only index first to avoid CUDA wheels (nvidia-cudnn-cu13,
            # cuda-toolkit etc.) that PyPI's aarch64 torch may include.
            # If the CPU index has no aarch64 wheel, fall back to PyPI and warn.
            install_cmd = (
                f'"{python}" -m pip install {pip_spec} '
                f'--index-url {_torch_index}'
            )
            print(f"[DEBUG] cmd (pip, CPU index): {install_cmd}")
            ok, out, err = _run(install_cmd, capture=False)
            print(f"[DEBUG] returncode ok={ok}")
            if not ok:
                _print_warn(
                    f"CPU index has no wheel for {label}; "
                    "falling back to PyPI (may install CUDA version on aarch64)"
                )
                fallback_cmd = f'"{python}" -m pip install {pip_spec}'
                print(f"[DEBUG] fallback cmd: {fallback_cmd}")
                ok, out, err = _run(fallback_cmd, capture=False)
                print(f"[DEBUG] returncode ok={ok}")
                if not ok:
                    _print_err(f"Failed to install {label} (non-fatal)")
                    print(f"[WARN] Skipping {label} (non-fatal)")
                    failed.append(label)
                    continue
        elif uv:
            # Prefer uv (faster) for non-Linux or non-torch packages
            if _torch_index:
                install_cmd = (
                    f'"{uv}" pip install {pip_spec} '
                    f'--python "{python}" '
                    f'--index-url {_torch_index}'
                )
            else:
                install_cmd = f'"{uv}" pip install {pip_spec} --python "{python}"'
            print(f"[DEBUG] cmd: {install_cmd}")
            ok, out, err = _run(install_cmd, capture=False)
            print(f"[DEBUG] returncode ok={ok}")
            if not ok:
                _print_warn(f"uv failed for {label}, retrying with pip...")
                if _torch_index:
                    _pip_cmd = f'"{python}" -m pip install {pip_spec} --index-url {_torch_index}'
                else:
                    _pip_cmd = f'"{python}" -m pip install {pip_spec}'
                print(f"[DEBUG] pip retry cmd: {_pip_cmd}")
                ok, _, _ = _run(_pip_cmd, capture=False)
                if not ok:
                    _print_err(f"Failed to install {label} (uv + pip both failed)")
                    print(f"[WARN] Skipping {label} (non-fatal)")
                    failed.append(label)
                    continue
        else:
            # pip fallback (uv not available)
            if _torch_index:
                install_cmd = f'"{python}" -m pip install {pip_spec} --index-url {_torch_index}'
            else:
                install_cmd = f'"{python}" -m pip install {pip_spec}'
            print(f"[DEBUG] pip cmd: {install_cmd}")
            ok, out, err = _run(install_cmd, capture=False)
            print(f"[DEBUG] returncode ok={ok}")
            if not ok:
                _print_err(f"Failed to install {label}")
                print(f"[WARN] Skipping {label} (non-fatal)")
                failed.append(label)
                continue
        _print_ok(f"{label} installed")

    if failed:
        _print_warn(f"{len(failed)} inference package job(s) failed: {', '.join(failed)}")

    # Auto-chain App Builder Pack dependency aggregation. Done here (rather
    # than from a separate .bat step) so the install flow — Setup.bat Step 8,
    # which only invokes `--install-inference-deps` — automatically gets
    # the merged Pack deps without any .bat edits. The aggregator is
    # best-effort and never fails this function.
    # _setup_env.bat --builder sets QAI_SKIP_PACK_DEPS=1: there Pack deps are a
    # separate opt-in (--with-apps), so the builder must not pull them in.
    if os.environ.get("QAI_SKIP_PACK_DEPS") == "1":
        _print_info("App Builder Pack deps skipped (QAI_SKIP_PACK_DEPS=1; use --with-apps).")
        return not failed
    try:
        install_app_builder_deps(root)
    except Exception as e:  # noqa: BLE001 — never let aggregation crash setup
        _print_warn(f"App Builder Pack deps aggregation skipped: {e}")

    # The callers treat a False as a [WARN] (non-fatal) - but it must not be reported as success either.
    return not failed


# ─── App Builder Pack dep aggregation ─────────────────────────────────────────
#
# The pure aggregation logic (parse / normalize / dedup / skip / --no-deps
# bucketing) was sunk into ``scripts/setup/_pack_deps.py`` so this module and
# the install-time thin entry ``scripts/setup/install_app_builder_deps.py``
# share a single, unit-tested, platform-neutral implementation (refactor
# docs/85-tasks/install-uninstall-v1-alignment-plan.md, D-1). The actual install
# is delegated to that thin entry's ``main()`` which also applies ``--no-deps``
# for openai-whisper (V1 既有缺陷修正, D-2).


def install_app_builder_deps(root):
    """Aggregate every Pack's requirements.txt and install into the runtime venv.

    Delegates to the canonical thin entry
    ``scripts.setup.install_app_builder_deps:main`` (shared aggregation via
    :mod:`scripts.setup._pack_deps`, with ``--no-deps`` handling for
    openai-whisper). Kept as a thin shim so the historical auto-chain from
    :func:`install_inference_deps` keeps working without a separate .bat step.

    Non-fatal: individual package failures only warn; this returns True unless
    a prerequisite (venv / uv.exe) is missing.
    """
    root = Path(root)
    venv = _venv_arm64_path(root)
    python = _python_exe(venv)
    if not python.exists():
        _print_err(f"ARM64 .venv not found: {python}")
        return False

    try:
        from scripts.setup.install_app_builder_deps import main as _pack_main
    except ModuleNotFoundError:
        sys.path.insert(0, str(root))
        from scripts.setup.install_app_builder_deps import main as _pack_main

    _pack_main()
    return True


# ─── Verify ───────────────────────────────────────────────────────────────────

def verify_all(root, sdk_root=None):
    """Run all checks and report status."""
    root = Path(root)
    print("\n" + "=" * 60)
    print("  model-builder Environment Verification")
    print("=" * 60)

    results = {}

    print("\n[1] x86_64 Python 3.10 venv (for model conversion):")
    results["venv_310"] = check_venv_310(root)
    if results["venv_310"]:
        results["converter_deps"] = check_converter_deps(root)

    print(f"\n[2] QAIRT SDK {QAIRT_SDK_VERSION}:")
    results["qairt_sdk"] = check_qairt_sdk(sdk_root)

    # Visual Studio is NOT checked: the supported DLC flow (ONNX -> DLC -> .bin) needs no compiler.
    _venv_arch_label = "ARM64" if _detect_arch() == "aarch64" else "x64"
    print(f"\n[3] qai_appbuilder in {_venv_arch_label} .venv (for inference):")
    results["qai_appbuilder"] = check_qai_appbuilder(root)

    print("\n[4] Inference dependencies (Pillow, numpy):")
    results["inference_deps"] = check_inference_deps(root)

    print("\n" + "=" * 60)
    all_ok = all(results.values())
    if all_ok:
        print("  [OK] All checks passed! model-builder is ready.")
    else:
        failed = [k for k, v in results.items() if not v]
        print(f"  [WARN] Some checks failed: {', '.join(failed)}")
        print("  Run Setup.bat (Step 8) to fix missing dependencies.")
    print("=" * 60 + "\n")

    return all_ok


# ─── Check all (JSON output) ──────────────────────────────────────────────────


def _inspect_qairt_sdk(sdk: Path):
    """Return rich info about QAIRT SDK status.

    Distinguishes between "not found" and "permission denied", and enumerates
    sibling version directories in the parent so AI agents / users can tell
    whether the requested version is actually installed but unreadable, vs
    genuinely missing.
    """
    sdk = Path(sdk)
    info = {
        "path": str(sdk),
        "exists": False,
        "parent_accessible": None,
        "available_versions": [],
        "valid_versions": [],
        "suggested": None,
        "error": None,
    }
    exe_rel = Path("bin") / "aarch64-windows-msvc" / "qnn-context-binary-generator.exe"

    # 1) Check whether the requested SDK itself has the expected binary
    try:
        info["exists"] = (sdk / exe_rel).exists()
    except (PermissionError, OSError) as e:
        info["error"] = f"permission_denied: {e}"

    # 2) Enumerate sibling versions in the parent directory
    parent = sdk.parent
    version_re = re.compile(r"^\d+\.\d+\.\d+(?:\.\d+)?$")
    try:
        parent_exists = parent.exists()
    except (PermissionError, OSError) as e:
        info["parent_accessible"] = False
        if info["error"] is None:
            info["error"] = f"parent_permission_denied: {e}"
        parent_exists = False

    if parent_exists:
        try:
            entries = [p for p in parent.iterdir() if p.is_dir() and version_re.match(p.name)]
            info["parent_accessible"] = True

            def _ver_key(name):
                parts = name.split(".")
                try:
                    return tuple(int(x) for x in parts)
                except ValueError:
                    return tuple()

            # Sort descending by numeric version tuple
            entries.sort(key=lambda p: _ver_key(p.name), reverse=True)
            info["available_versions"] = [p.name for p in entries]

            valid = []
            for p in entries:
                try:
                    if (p / exe_rel).exists():
                        valid.append(p.name)
                except (PermissionError, OSError):
                    # Skip unreadable subdir but don't fail overall
                    continue
            info["valid_versions"] = valid

            # Pick suggested: prefer requested SDK name if it's valid, else highest valid
            requested = sdk.name
            if requested in valid:
                info["suggested"] = str(parent / requested)
            elif valid:
                info["suggested"] = str(parent / valid[0])
        except (PermissionError, OSError) as e:
            info["parent_accessible"] = False
            if info["error"] is None:
                info["error"] = f"parent_permission_denied: {e}"
    else:
        if info["parent_accessible"] is None:
            info["parent_accessible"] = False
        if info["error"] is None:
            info["error"] = "not_found"

    return info


def check_all_json(root, sdk_root=None):
    """Check all dependencies and output JSON status."""
    root = Path(root)

    def _exists(p):
        return Path(p).exists()

    venv_310 = _venv_310_path(root)
    venv_arm64 = _venv_arm64_path(root)
    sdk = Path(sdk_root or QAIRT_SDK_DEFAULT)

    status = {
        "venv_310": {
            "path": str(venv_310),
            "exists": _exists(_python_exe(venv_310)),
        },
        "venv_arm64": {
            "path": str(venv_arm64),
            "exists": _exists(_python_exe(venv_arm64)),
        },
        "qairt_sdk": _inspect_qairt_sdk(sdk),
        "vs2022": {
            "applicable": False,
            "reason": "not required: only the DLC flow is supported (no compiler needed)",
        },
        "config": {
            "path": str(_config_path(root)),
            "exists": _exists(_config_path(root)),
        },
        "platform": _detect_platform(),
    }

    print(json.dumps(status, indent=2))
    return status


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    # Declare globals before any use
    global QAIRT_SDK_VERSION, QAIRT_SDK_DEFAULT, QAIRT_DOWNLOAD_URL

    parser = argparse.ArgumentParser(description="QAIModelBuilder QAIRT Environment Setup Helper")
    parser.add_argument("--root", help="QAIModelBuilder root directory (default: parent of this script)")
    parser.add_argument("--sdk-root", help=f"QAIRT SDK root (default: {QAIRT_SDK_DEFAULT})")
    parser.add_argument("--sdk-version", help=f"QAIRT SDK version (default: {QAIRT_SDK_VERSION}). "
                        "Also sets QAIRT_VERSION env var for this process.")
    parser.add_argument("--download-url", help="QAIRT SDK download URL override. "
                        "Also sets QAIRT_DOWNLOAD_URL env var for this process.")
    parser.add_argument("--gen-config", action="store_true", help="Generate data/config/qairt_env.json")
    parser.add_argument("--verify", action="store_true", help="Verify all dependencies")
    parser.add_argument("--check-all", action="store_true", help="Check all dependencies (JSON output)")
    parser.add_argument("--install-python-deps", action="store_true", help="Install Python deps into venv_310")
    parser.add_argument("--install-inference-deps", action="store_true", help="Install inference deps into .venv")
    parser.add_argument(
        "--install-app-builder-deps",
        action="store_true",
        help="Aggregate factory/chat_features/app-builder/models/*/requirements.txt and "
             "install into the ARM64 .venv (called automatically by "
             "--install-inference-deps; this flag is for re-running standalone)."
    )
    parser.add_argument(
        "--host-arch",
        choices=["arm64", "x64"],
        help="Override host architecture detection (arm64 or x64). Used by "
             "Setup.bat --arch to install a cross-arch stack on WoS machines "
             "where platform.machine() always reports ARM64.",
    )

    args = parser.parse_args()

    # Apply version/URL overrides before using module-level constants
    if args.sdk_version:
        os.environ["QAIRT_VERSION"] = args.sdk_version
        QAIRT_SDK_VERSION = args.sdk_version
        if not args.sdk_root:
            QAIRT_SDK_DEFAULT = _default_qairt_sdk_root()
        QAIRT_DOWNLOAD_URL = (
            f"https://softwarecenter.qualcomm.com/api/download/software/sdks/"
            f"Qualcomm_AI_Runtime_Community/All/{QAIRT_SDK_VERSION}/v{QAIRT_SDK_VERSION}.zip"
        )
    if args.download_url:
        os.environ["QAIRT_DOWNLOAD_URL"] = args.download_url
        QAIRT_DOWNLOAD_URL = args.download_url

    # ── Override architecture detection when --host-arch is specified ──────────
    # On ARM64 WoS hosts, platform.machine() always reports "ARM64" regardless of
    # the user's intent (Setup.bat --arch x64 installs x64 stack under Prism
    # emulation). Monkey-patching _detect_arch ensures ALL downstream functions
    # (gen_config, install_inference_deps, _venv_arm64_path, etc.) consistently
    # see the intended arch without changing every function signature.
    if args.host_arch:
        _ha = args.host_arch.lower()
        _forced_arch = "aarch64" if _ha == "arm64" else "x86_64"
        global _detect_arch
        _detect_arch = lambda: _forced_arch  # noqa: E731

    root = _root_dir(args.root)

    if args.gen_config:
        gen_config(root, args.sdk_root, host_arch=args.host_arch)
    elif args.verify:
        ok = verify_all(root, args.sdk_root)
        sys.exit(0 if ok else 1)
    elif args.check_all:
        check_all_json(root, args.sdk_root)
    elif args.install_python_deps:
        ok = install_python_deps(root)
        sys.exit(0 if ok else 1)
    elif args.install_inference_deps:
        ok = install_inference_deps(root)
        sys.exit(0 if ok else 1)
    elif args.install_app_builder_deps:
        ok = install_app_builder_deps(root)
        sys.exit(0 if ok else 1)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
