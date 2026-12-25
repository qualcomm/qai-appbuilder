// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

//! Pre-flight check of the venv interpreter, run BEFORE the backend is spawned.
//!
//! A venv does not contain Python itself: `pyvenv.cfg` has a `home = <dir>` line pointing at the interpreter that
//! `uv` installed (by default `%APPDATA%\uv\python\...`, or `<root>\data\uv\python\...` when setup fell back to a
//! private folder). If that folder is gone, was created by another account, or is blocked by a security product,
//! `<venv>\Scripts\python.exe` cannot start and the backend dies at once with nothing to read. Running
//! `python.exe -c ...` here turns that into a specific message: which folder `home` points at and whether it exists.
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// The `home = ...` value of `<venv>\pyvenv.cfg`, if present.
pub fn pyvenv_home(venv_python: &Path) -> Option<PathBuf> {
    // <venv>\Scripts\python.exe -> <venv>\pyvenv.cfg
    let cfg = venv_python.parent()?.parent()?.join("pyvenv.cfg");
    parse_home(&std::fs::read_to_string(cfg).ok()?)
}

/// `home` from the text of a `pyvenv.cfg` (keys are case-insensitive, whitespace around `=` is free).
pub fn parse_home(cfg: &str) -> Option<PathBuf> {
    cfg.lines().find_map(|l| {
        let (k, v) = l.split_once('=')?;
        (k.trim().eq_ignore_ascii_case("home") && !v.trim().is_empty()).then(|| PathBuf::from(v.trim()))
    })
}

/// What a failed check found, ready to be shown.
#[derive(Debug, PartialEq, Eq)]
pub struct Failure {
    /// `home` from `pyvenv.cfg`, when it could be read.
    pub home: Option<PathBuf>,
    /// Whether that folder exists (None when `home` is unknown).
    pub home_exists: Option<bool>,
    /// What went wrong, one line: the OS error from spawning, the exit code, or "timed out".
    pub detail: String,
}

/// Run `<python> -c "import sys"` and wait at most `limit`. `Ok(())` when it exits 0.
pub fn check_interpreter(python: &Path, limit: Duration) -> Result<(), Failure> {
    let home = pyvenv_home(python);
    let home_exists = home.as_deref().map(Path::is_dir);
    let fail = |detail: String| Failure { home: home.clone(), home_exists, detail };

    let mut cmd = Command::new(python);
    cmd.args(["-c", "import sys"])
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONSTARTUP")
        .env_remove("PYTHONUSERBASE")
        .env("PYTHONNOUSERSITE", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = cmd.spawn().map_err(|e| fail(e.to_string()))?;
    let t0 = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(st)) if st.success() => return Ok(()),
            Ok(Some(st)) => return Err(fail(format!("python.exe exited with code {}", st.code().map_or("?".into(), |c| c.to_string())))),
            Ok(None) if t0.elapsed() > limit => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(fail(format!("python.exe did not finish within {} s", limit.as_secs())));
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(50)),
            Err(e) => return Err(fail(e.to_string())),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_home_reads_the_home_line() {
        let cfg = "home = C:\\Users\\a b\\AppData\\Roaming\\uv\\python\\cpython-3.13-windows-x86_64-none\r\nimplementation = CPython\r\n";
        assert_eq!(
            parse_home(cfg).unwrap(),
            PathBuf::from("C:\\Users\\a b\\AppData\\Roaming\\uv\\python\\cpython-3.13-windows-x86_64-none")
        );
        assert_eq!(parse_home("HOME=D:\\py\n").unwrap(), PathBuf::from("D:\\py"));
        assert!(parse_home("implementation = CPython\nhome =   \n").is_none());
        assert!(parse_home("").is_none());
    }

    #[test]
    fn a_missing_interpreter_reports_its_home_folder() {
        let base = std::env::temp_dir().join(format!("qai-selfcheck-{}", std::process::id()));
        let scripts = base.join("venv").join("Scripts");
        std::fs::create_dir_all(&scripts).unwrap();
        let gone = base.join("no-such-python-home");
        std::fs::write(base.join("venv").join("pyvenv.cfg"), format!("home = {}\n", gone.display())).unwrap();
        // python.exe itself does not exist -> spawn fails; the report must still name the (missing) home folder
        let err = check_interpreter(&scripts.join("python.exe"), Duration::from_secs(5)).unwrap_err();
        assert_eq!(err.home.as_deref(), Some(gone.as_path()));
        assert_eq!(err.home_exists, Some(false));
        assert!(!err.detail.is_empty());
        std::fs::remove_dir_all(&base).ok();
    }

    #[test]
    fn a_working_interpreter_passes() {
        // Any real interpreter on PATH will do; skip quietly where there is none (the check itself is generic).
        let Ok(out) = Command::new("where").arg("python").output() else { return };
        let first = String::from_utf8_lossy(&out.stdout).lines().next().map(str::trim).map(PathBuf::from);
        let Some(py) = first.filter(|p| p.is_file()) else { return };
        // The Windows Store shim exits non-zero without a real Python; only assert when the interpreter is usable.
        if Command::new(&py).args(["-c", "import sys"]).status().map(|s| s.success()).unwrap_or(false) {
            assert!(check_interpreter(&py, Duration::from_secs(20)).is_ok());
        }
    }
}
