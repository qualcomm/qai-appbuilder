# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""Pre-compile the app, its site-packages and the stdlib, printing progress.

Run by installer/_setup_env.bat (step 7b) with the runtime venv's python, from the app root::

    envs\\.venv_x64_313\\Scripts\\python.exe scripts\\setup\\precompile_pyc.py [DIR ...]

Why: every launcher sets PYTHONPYCACHEPREFIX=data\\caches\\pycache. With a prefix set Python ignores the
__pycache__ folders next to the sources (the interpreter's stdlib included), so without this the first start
after an install compiled thousands of files itself - slow enough on a slow or freshly scanned (Defender)
machine to miss the desktop shell's start-up limit. The .pyc files go to the same prefix the app reads (this
process inherits PYTHONPYCACHEPREFIX from the batch file).

Output (read by the installer window, which moves its progress bar along)::

    [PYC] 3120/9850 files (31%)
    [OK]   pre-compiled 9850 files in 24 s (12 skipped)

Never fails the setup: a file that cannot be compiled (py2 leftovers, templates) is only counted as skipped,
and the exit code is 0 unless the arguments are wrong.
"""

from __future__ import annotations

import compileall
import os
import sys
import sysconfig
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

#: Folders of the app tree, relative to the working directory (the app root).
APP_DIRS = ("src", "apps", "interfaces", "factory")
#: One progress line per this share of the files.
STEP_PERCENT = 5
#: Files per worker task: small enough for smooth progress, large enough to keep the pool overhead low.
CHUNK = 200


def default_dirs() -> list[Path]:
    """The app folders, this interpreter's site-packages and its stdlib (existing ones only, no duplicates)."""
    paths = sysconfig.get_paths()
    cands = [Path(d) for d in APP_DIRS] + [Path(paths["purelib"]), Path(paths["platlib"]), Path(paths["stdlib"])]
    seen: set[str] = set()
    out: list[Path] = []
    for p in cands:
        key = os.path.normcase(os.path.abspath(p))
        if p.is_dir() and key not in seen:
            seen.add(key)
            out.append(p)
    return out


def collect(dirs: list[Path]) -> list[str]:
    files: list[str] = []
    for d in dirs:
        for top, subdirs, names in os.walk(d):
            subdirs[:] = [s for s in subdirs if s != "__pycache__"]
            files.extend(os.path.join(top, n) for n in names if n.endswith(".py"))
    return files


def _compile_chunk(chunk: list[str]) -> tuple[int, int]:
    # Third-party sources (jieba, ...) emit SyntaxWarning "invalid escape sequence" while compiling; in the
    # installer's log box they buried the progress lines. They are the packages' business, not the install's.
    warnings.simplefilter("ignore", SyntaxWarning)
    warnings.simplefilter("ignore", DeprecationWarning)
    ok = bad = 0
    for f in chunk:
        try:
            if compileall.compile_file(f, quiet=2):
                ok += 1
            else:
                bad += 1
        except Exception:  # noqa: BLE001 - one odd file must not stop the rest
            bad += 1
    return ok, bad


def run(dirs: list[Path], workers: int | None = None, out=sys.stdout) -> tuple[int, int]:
    """Compile every .py under *dirs*; print progress to *out*. Returns (compiled, skipped)."""
    t0 = time.monotonic()
    files = collect(dirs)
    total = len(files)
    if not total:
        print("[OK]   nothing to pre-compile", file=out, flush=True)
        return 0, 0
    chunks = [files[i:i + CHUNK] for i in range(0, total, CHUNK)]
    done = ok = bad = 0
    next_pct = STEP_PERCENT
    print(f"[PYC] 0/{total} files (0%)", file=out, flush=True)
    workers = workers or os.cpu_count() or 1

    def results():
        if workers == 1:  # single core (or tests): no process pool
            for c in chunks:
                yield _compile_chunk(c)
            return
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for fut in as_completed([pool.submit(_compile_chunk, c) for c in chunks]):
                try:
                    yield fut.result()
                except Exception:  # noqa: BLE001 - a crashed worker: count its share as skipped
                    yield 0, CHUNK

    for a, b in results():
        ok += a
        bad += b
        done = min(total, done + a + b)
        pct = done * 100 // total
        if pct >= next_pct or done == total:
            print(f"[PYC] {done}/{total} files ({pct}%)", file=out, flush=True)
            next_pct = (pct // STEP_PERCENT + 1) * STEP_PERCENT
    secs = time.monotonic() - t0
    # "skipped": could not be compiled or cached - typically a cache path over the Windows 260-character limit
    # (the prefix repeats the install path). Python then simply compiles that module in memory when imported.
    print(f"[OK]   pre-compiled {ok} files in {secs:.0f} s ({bad} skipped)", file=out, flush=True)
    return ok, bad


def main(argv: list[str]) -> int:
    dirs = [Path(a) for a in argv] if argv else default_dirs()
    missing = [str(d) for d in dirs if not d.is_dir()]
    if missing:
        print(f"[WARN] not a folder, skipped: {', '.join(missing)}", flush=True)
        dirs = [d for d in dirs if d.is_dir()]
    if not os.environ.get("PYTHONPYCACHEPREFIX"):
        print("[WARN] PYTHONPYCACHEPREFIX is not set: the .pyc files go next to the sources.", flush=True)
    run(dirs)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
