// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

//! Start-up diagnostics: make sure a failure of the shell ITSELF is never silent.
//!
//! The release shell has no console (`windows_subsystem = "windows"`) and is built with `panic = "abort"`, so a
//! panic or an early error used to end the process with nothing on screen and nothing on disk (the backend log is
//! only created later, in `backend::spawn`). This module gives every such failure two traces:
//!   * a line in `shell.log` (a breadcrumb per start-up stage, plus the error), and
//!   * a native message box for a fatal error, naming the log file.
//!
//! The log goes to the first directory that can be written: `<root>\data\logs`, then
//! `%LOCALAPPDATA%\QAIAppbuilder\logs`, then `%TEMP%` - the install folder itself may be exactly what is broken
//! (owned by another account, locked down by policy), so it must not be the only choice.
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

/// File name of the shell's own log (the backend writes `desktop-backend.log` next to it).
pub const SHELL_LOG: &str = "shell.log";

static ROOT: OnceLock<PathBuf> = OnceLock::new();

/// Remember the app root so later reports prefer `<root>\data\logs`. Safe to call more than once.
pub fn set_root(root: &Path) {
    let _ = ROOT.set(root.to_path_buf());
}

/// Candidate log directories, most preferred first.
pub fn candidate_dirs(root: Option<&Path>) -> Vec<PathBuf> {
    let mut v = Vec::new();
    if let Some(r) = root.filter(|r| !r.as_os_str().is_empty()) {
        v.push(crate::layout::log_dir(r));
    }
    if let Some(d) = std::env::var_os("LOCALAPPDATA") {
        v.push(PathBuf::from(d).join("QAIAppbuilder").join("logs"));
    }
    v.push(std::env::temp_dir().join("QAIAppbuilder"));
    v
}

/// Open `name` for appending in the first candidate directory that works. Returns the file and its full path.
pub fn open_log(root: Option<&Path>, name: &str) -> Option<(std::fs::File, PathBuf)> {
    for dir in candidate_dirs(root) {
        if std::fs::create_dir_all(&dir).is_err() {
            continue;
        }
        let path = dir.join(name);
        if let Ok(f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
            return Some((f, path));
        }
    }
    None
}

fn stamp() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    // No date library in the shell: seconds since the epoch is unambiguous and sortable.
    format!("[{secs}]")
}

/// Append one line to `shell.log` (best effort, never panics). Used for stage breadcrumbs and errors.
pub fn log(line: &str) {
    if let Some((mut f, _)) = open_log(ROOT.get().map(|p| p.as_path()), SHELL_LOG) {
        let _ = writeln!(f, "{} pid={} {}", stamp(), std::process::id(), line);
    }
}

/// Where `shell.log` is (or would be) written; for messages shown to the user.
pub fn log_path_hint() -> String {
    for dir in candidate_dirs(ROOT.get().map(|p| p.as_path())) {
        if dir.join(SHELL_LOG).is_file() {
            return dir.join(SHELL_LOG).display().to_string();
        }
    }
    candidate_dirs(ROOT.get().map(|p| p.as_path()))
        .into_iter()
        .next()
        .map(|d| d.join(SHELL_LOG).display().to_string())
        .unwrap_or_default()
}

/// Log a fatal error and tell the user. Never returns an error and never panics.
pub fn fatal(title: &str, message: &str) {
    log(&format!("FATAL: {title}: {message}"));
    message_box(title, &format!("{message}\n\n{}", log_path_hint()));
}

/// Install the panic hook. Call first thing in `run()`: with `panic = "abort"` the process dies right after the
/// hook returns, so this is the only chance to leave a trace.
pub fn install_panic_hook() {
    std::panic::set_hook(Box::new(|info| {
        let place = info.location().map(|l| format!("{}:{}", l.file(), l.line())).unwrap_or_default();
        let msg = if let Some(s) = info.payload().downcast_ref::<&str>() {
            (*s).to_string()
        } else if let Some(s) = info.payload().downcast_ref::<String>() {
            s.clone()
        } else {
            "panic".to_string()
        };
        fatal("QAI Appbuilder", &format!("The program stopped unexpectedly.\n{msg}\n({place})"));
    }));
}

#[cfg(windows)]
fn message_box(title: &str, text: &str) {
    use windows::core::PCWSTR;
    use windows::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK, MB_SETFOREGROUND, MB_TOPMOST};
    fn w(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }
    let (t, m) = (w(title), w(text));
    unsafe {
        MessageBoxW(None, PCWSTR(m.as_ptr()), PCWSTR(t.as_ptr()), MB_OK | MB_ICONERROR | MB_SETFOREGROUND | MB_TOPMOST);
    }
}

#[cfg(not(windows))]
fn message_box(title: &str, text: &str) {
    eprintln!("{title}: {text}");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn candidates_prefer_the_install_folder_then_fall_back() {
        let root = Path::new("C:/app");
        let dirs = candidate_dirs(Some(root));
        assert_eq!(dirs.first().unwrap(), &crate::layout::log_dir(root));
        assert!(dirs.len() >= 2, "there is always at least one fallback outside the install folder");
        assert!(dirs.last().unwrap().starts_with(std::env::temp_dir()));
        // no root known yet (the shell failed before finding it): only the fallbacks
        let none = candidate_dirs(None);
        assert!(!none.iter().any(|d| d.starts_with(root)));
    }

    #[test]
    fn open_log_skips_an_unusable_root() {
        // A root whose data\logs cannot be created (a FILE is in the way) must fall through to a fallback.
        let base = std::env::temp_dir().join(format!("qai-diag-test-{}", std::process::id()));
        std::fs::create_dir_all(&base).unwrap();
        let blocked = base.join("root");
        std::fs::write(&blocked, "i am a file, not a folder").unwrap();
        let (_f, path) = open_log(Some(&blocked), "diag-test.log").expect("a fallback directory works");
        assert!(!path.starts_with(&blocked));
        let _ = std::fs::remove_file(&path);
        let _ = std::fs::remove_dir_all(&base);
    }
}
