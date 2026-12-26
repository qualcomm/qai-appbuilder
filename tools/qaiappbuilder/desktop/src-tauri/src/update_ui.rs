// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

//! Glue between `updater` (no UI) and the shell: the background check, the questions, and the hand-over.
//!
//! Flow: check (start-up + every `RECHECK`, or the tray item) -> "update now / later / skip this version" ->
//! download in the background -> "restart and install now?" -> the shell quits (backend stopped) and, as its last
//! act, starts the installer (`lib.rs::quit` calls `take_pending_and_launch`).
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::window::{ProgressBarState, ProgressBarStatus};
use tauri::{AppHandle, Manager};

use crate::updater::{self, Release};
use crate::{diag, layout, quit, t, Sh};

/// First automatic check this long after start-up (the backend start-up is busy enough).
const FIRST_CHECK_AFTER: Duration = Duration::from_secs(45);
/// Automatic checks are at least this far apart.
const RECHECK: u64 = 12 * 3600;

static BUSY: AtomicBool = AtomicBool::new(false);
/// The progress line while an installer is downloading; `None` otherwise.
static DOWNLOADING: Mutex<Option<String>> = Mutex::new(None);
/// (installer exe, wizard folder) waiting for the shell to finish quitting.
static PENDING: Mutex<Option<(PathBuf, PathBuf)>> = Mutex::new(None);

#[derive(Clone, Copy, PartialEq, Eq)]
enum Answer {
    Yes,
    No,
    Cancel,
}

#[cfg(windows)]
fn ask(title: &str, text: &str, three: bool) -> Answer {
    use windows::core::PCWSTR;
    use windows::Win32::UI::WindowsAndMessaging::{
        MessageBoxW, IDNO, IDYES, MB_ICONINFORMATION, MB_SETFOREGROUND, MB_TOPMOST, MB_YESNO, MB_YESNOCANCEL,
    };
    let w = |s: &str| -> Vec<u16> { s.encode_utf16().chain(std::iter::once(0)).collect() };
    let (ti, te) = (w(title), w(text));
    let kind = if three { MB_YESNOCANCEL } else { MB_YESNO };
    let r = unsafe { MessageBoxW(None, PCWSTR(te.as_ptr()), PCWSTR(ti.as_ptr()), kind | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST) };
    if r == IDYES {
        Answer::Yes
    } else if r == IDNO {
        Answer::No
    } else {
        Answer::Cancel
    }
}

#[cfg(not(windows))]
fn ask(_title: &str, _text: &str, _three: bool) -> Answer {
    Answer::No
}

#[cfg(windows)]
fn info(title: &str, text: &str) {
    use windows::core::PCWSTR;
    use windows::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONINFORMATION, MB_OK, MB_SETFOREGROUND, MB_TOPMOST};
    let w = |s: &str| -> Vec<u16> { s.encode_utf16().chain(std::iter::once(0)).collect() };
    let (ti, te) = (w(title), w(text));
    unsafe {
        MessageBoxW(None, PCWSTR(te.as_ptr()), PCWSTR(ti.as_ptr()), MB_OK | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST);
    }
}

#[cfg(not(windows))]
fn info(title: &str, text: &str) {
    eprintln!("{title}: {text}");
}

/// The page to download from by hand: the release itself (a beta has no "latest" page).
fn releases_page(rel: &Release) -> String {
    format!("https://github.com/{}/releases/tag/{}", updater::repo(), rel.tag)
}

/// Tray item "Receive beta versions": switch the channel. The next check uses it. A beta that is already installed is
/// never downgraded when the box is unticked: the user simply stays until a higher full release appears.
pub fn set_beta(sh: &Sh, on: bool) {
    updater::set_channel(&sh.root, if on { updater::Channel::Beta } else { updater::Channel::Stable });
    diag::log(&format!("update: channel is now {}", updater::channel(&sh.root).as_str()));
}

pub fn beta_enabled(sh: &Sh) -> bool {
    updater::channel(&sh.root) == updater::Channel::Beta
}

/// What the page may ask the shell to do, as `qai-shell://update/<...>` navigations. A closed list: the page gets no
/// general IPC, and installing still needs a click in the native dialog.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PageAction {
    Check,
    Status,
    Beta(bool),
}

pub fn parse_page_action(url: &str) -> Option<PageAction> {
    match url.strip_prefix("qai-shell://update/")?.trim_end_matches('/') {
        "check" => Some(PageAction::Check),
        "status" => Some(PageAction::Status),
        "channel/beta" => Some(PageAction::Beta(true)),
        "channel/stable" => Some(PageAction::Beta(false)),
        _ => None,
    }
}

/// The script that tells the page which channel is in use.
pub fn status_script(beta: bool) -> String {
    let channel = if beta { "beta" } else { "stable" };
    format!("window.dispatchEvent(new CustomEvent('qai-shell-update',{{detail:{{channel:'{channel}'}}}}))")
}

/// Whole percent of the download, capped at 100; `None` while the size is unknown.
fn percent(done: u64, total: Option<u64>) -> Option<u64> {
    total.filter(|t| *t > 0).map(|t| (done.saturating_mul(100) / t).min(100))
}

/// Draws (or updates) a small progress card in the page; `text = None` removes it. Built with DOM calls and
/// `textContent`, so nothing in the text is ever treated as markup.
fn progress_script(text: Option<&str>, pct: Option<u64>) -> String {
    let text = serde_json::to_string(&text).unwrap_or_else(|_| "null".into());
    let width = pct.unwrap_or(0).min(100);
    format!(
        "(function(text,w){{var id='qai-update-progress',e=document.getElementById(id);\
         if(text===null){{if(e)e.remove();return;}}\
         if(!e){{e=document.createElement('div');e.id=id;e.setAttribute('role','status');\
         e.style.cssText='position:fixed;right:16px;bottom:16px;z-index:2147483647;width:320px;padding:12px 14px;border-radius:8px;background:#1f2330;color:#fff;border:1px solid #6c63ff;box-shadow:0 4px 16px rgba(0,0,0,.4);font:13px sans-serif';\
         var l=document.createElement('div'),b=document.createElement('div'),f=document.createElement('div');\
         b.style.cssText='margin-top:8px;height:6px;border-radius:3px;background:#3a3f52;overflow:hidden';\
         f.style.cssText='height:100%;background:#6c63ff';b.appendChild(f);e.appendChild(l);e.appendChild(b);document.body.appendChild(e);}}\
         e.firstChild.textContent=text;e.lastChild.firstChild.style.width=w+'%';}})({text},{width})"
    )
}

/// Show the download state everywhere a user may be looking: the page, the taskbar icon and the tray tooltip (the
/// window may be hidden in the tray). `None` clears all three.
fn show_progress(app: &AppHandle, sh: &Sh, text: Option<String>, pct: Option<u64>) {
    *DOWNLOADING.lock().unwrap() = text.clone();
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.eval(&progress_script(text.as_deref(), pct));
        let status = match (&text, pct) {
            (None, _) => ProgressBarStatus::None,
            (Some(_), None) => ProgressBarStatus::Indeterminate,
            (Some(_), Some(_)) => ProgressBarStatus::Normal,
        };
        let _ = w.set_progress_bar(ProgressBarState { status: Some(status), progress: pct });
    }
    if let Some(tray) = app.tray_by_id("main") {
        let _ = tray.set_tooltip(Some(text.as_deref().unwrap_or(t(sh).tray_tip)));
    }
}

fn short_notes(n: &str) -> String {
    let s: String = n.chars().take(600).collect();
    if n.chars().count() > 600 {
        format!("{s}…")
    } else {
        s
    }
}

/// Background check at start-up and then periodically. Silent unless there is something to offer.
pub fn spawn_auto_check(app: AppHandle, sh: Sh) {
    if sh.root.as_os_str().is_empty() {
        return;
    }
    std::thread::spawn(move || {
        std::thread::sleep(FIRST_CHECK_AFTER);
        loop {
            if sh.quitting.load(Ordering::SeqCst) {
                return;
            }
            if updater::auto_check_enabled(&sh.root) && updater::now_unix().saturating_sub(updater::last_check(&sh.root)) >= RECHECK {
                run_check(&app, &sh, false);
            }
            std::thread::sleep(Duration::from_secs(3600));
        }
    });
}

/// Tray item: check now and say the result either way.
pub fn spawn_manual_check(app: AppHandle, sh: Sh) {
    std::thread::spawn(move || run_check(&app, &sh, true));
}

fn run_check(app: &AppHandle, sh: &Sh, manual: bool) {
    // asked for again while downloading: say how far it is instead of doing nothing
    let running = DOWNLOADING.lock().unwrap().clone();
    if let Some(line) = running {
        if manual {
            info(t(sh).app_title, &t(sh).upd_busy.replace("{line}", &line));
        }
        return;
    }
    if BUSY.swap(true, Ordering::SeqCst) {
        return;
    }
    let tx = t(sh);
    // Background check on a copy the setup program never installed: nothing to offer, so do not even go online.
    if !manual && updater::check_install(&sh.root) == Err(updater::Blocked::NotRegistered) {
        BUSY.store(false, Ordering::SeqCst);
        diag::log("update: not an installed copy; background check skipped");
        return;
    }
    let result = check(sh, manual);
    BUSY.store(false, Ordering::SeqCst);
    match result {
        Ok(Some(rel)) => offer(app, sh, rel, manual),
        Ok(None) if manual => info(tx.app_title, &tx.upd_latest.replace("{ver}", updater::CURRENT_VERSION)),
        Ok(None) => {}
        Err(e) => {
            diag::log(&format!("update check failed: {e}"));
            if manual {
                info(tx.app_title, &format!("{}\n{e}", tx.upd_check_failed));
            }
        }
    }
}

fn check(sh: &Sh, manual: bool) -> Result<Option<Release>, String> {
    let current = updater::parse_tag(updater::CURRENT_VERSION).ok_or("own version is not semver")?;
    let rel = updater::fetch_latest(crate::layout::host_arch(&sh.root), updater::channel(&sh.root))?;
    updater::set_last_check(&sh.root);
    let Some(rel) = rel else { return Ok(None) };
    if !updater::is_newer(&current, &rel.version) {
        return Ok(None);
    }
    if !manual && updater::skipped_version(&sh.root).is_some_and(|s| s >= rel.version) {
        return Ok(None);
    }
    Ok(Some(rel))
}

fn offer(app: &AppHandle, sh: &Sh, rel: Release, manual: bool) {
    let tx = t(sh);
    // Can this copy be updated in place at all? Otherwise point to the release page instead of a half-working update.
    let parent = match updater::check_install(&sh.root) {
        Ok(p) => p,
        Err(b) => {
            diag::log(&format!("update: in-place update not possible: {b:?}"));
            // Not an installed copy (source tree, a folder copied by hand, a dev build): the user manages the files
            // themselves, so the background check stays silent. Only an explicit "Check for updates" answers.
            if !manual && b == updater::Blocked::NotRegistered {
                return;
            }
            let msg = tx.upd_manual.replace("{ver}", &rel.version.to_string());
            if ask(tx.app_title, &msg, false) == Answer::Yes {
                crate::open_external(&releases_page(&rel));
            }
            return;
        }
    };
    if updater::has_non_ascii(&parent) {
        diag::log("update: install path has non-ASCII characters; manual update");
        let msg = tx.upd_manual.replace("{ver}", &rel.version.to_string());
        if ask(tx.app_title, &msg, false) == Answer::Yes {
            crate::open_external(&releases_page(&rel));
        }
        return;
    }
    // a pre-release is labelled so nobody takes it for a full release
    let beta_tag = if rel.version.pre.is_empty() { "" } else { tx.upd_beta_tag };
    let msg = tx
        .upd_available
        .replace("{ver}", &format!("{}{beta_tag}", rel.version))
        .replace("{cur}", updater::CURRENT_VERSION)
        .replace("{notes}", &short_notes(&rel.notes));
    match ask(tx.app_title, &msg, true) {
        Answer::Yes => {}
        Answer::No => return,
        Answer::Cancel => {
            updater::set_skipped(&sh.root, &rel.version);
            return;
        }
    }
    if BUSY.swap(true, Ordering::SeqCst) {
        return;
    }
    let version = format!("{}{beta_tag}", rel.version);
    show_progress(app, sh, Some(tx.upd_connecting.replace("{ver}", &version)), None);
    let mut last_log = 0u64;
    let mut shown: Option<(Instant, Option<u64>)> = None;
    let r = updater::download(&sh.root, &rel, &mut |done, total| {
        let total = total.or(rel.asset.size);
        let pct = percent(done, total);
        // at most twice a second (and on every new percent): the callback runs for every 64 KB
        if shown.is_none_or(|(at, p)| p != pct || at.elapsed() >= Duration::from_millis(500)) {
            shown = Some((Instant::now(), pct));
            let mb = |n: u64| format!("{:.1}", n as f64 / f64::from(1 << 20));
            let line = tx
                .upd_downloading
                .replace("{ver}", &version)
                .replace("{pct}", &pct.map_or("?".into(), |p| p.to_string()))
                .replace("{done}", &mb(done))
                .replace("{total}", &total.map_or("?".into(), mb));
            show_progress(app, sh, Some(line), pct);
        }
        let mb = done / (1 << 20);
        if mb >= last_log + 25 {
            last_log = mb;
            diag::log(&format!("update: downloaded {mb} MB of {}", total.map_or("?".into(), |t| (t / (1 << 20)).to_string())));
        }
    });
    show_progress(app, sh, None, None);
    BUSY.store(false, Ordering::SeqCst);
    let installer = match r {
        Ok(p) => p,
        Err(e) => {
            diag::log(&format!("update download failed: {e}"));
            info(tx.app_title, &format!("{}\n{e}", tx.upd_download_failed));
            return;
        }
    };
    if ask(tx.app_title, &tx.upd_ready.replace("{ver}", &rel.version.to_string()), false) != Answer::Yes {
        return; // the file stays: the next check finds it already downloaded and verified
    }
    *PENDING.lock().unwrap() = Some((installer, parent));
    quit(app, sh);
}

/// Called by `quit` after the backend is stopped, right before the process exits.
pub fn take_pending_and_launch(sh: &Sh) {
    let Some((installer, parent)) = PENDING.lock().unwrap().take() else { return };
    diag::log(&format!("update: starting {} for {}", installer.display(), parent.display()));
    if let Err(e) = updater::launch_installer(&installer, &parent, &sh.root) {
        diag::log(&format!("update: could not start the installer: {e}"));
        info(t(sh).app_title, &format!("{}\n{e}", t(sh).upd_download_failed));
    }
    let _ = layout::log_dir(&sh.root); // keep the import used on non-Windows builds
}

#[cfg(test)]
mod page_action_tests {
    use super::*;

    #[test]
    fn download_progress() {
        assert_eq!(percent(0, Some(200)), Some(0));
        assert_eq!(percent(199, Some(200)), Some(99));
        assert_eq!(percent(300, Some(200)), Some(100));
        assert_eq!(percent(5, None), None);
        assert_eq!(percent(5, Some(0)), None);
        let js = progress_script(Some("a'b\"</x>"), Some(42));
        assert!(js.ends_with("(\"a'b\\\"</x>\",42)"), "{js}");
        assert!(progress_script(None, None).ends_with("(null,0)"));
        if let Ok(out) = std::env::var("QAI_DUMP_PROGRESS_JS") {
            std::fs::write(out, js).unwrap(); // for checking the script in a JS engine
        }
    }

    #[test]
    fn only_the_listed_actions_are_accepted() {
        assert_eq!(parse_page_action("qai-shell://update/check"), Some(PageAction::Check));
        assert_eq!(parse_page_action("qai-shell://update/status"), Some(PageAction::Status));
        assert_eq!(parse_page_action("qai-shell://update/channel/beta"), Some(PageAction::Beta(true)));
        assert_eq!(parse_page_action("qai-shell://update/channel/stable/"), Some(PageAction::Beta(false)));
        for bad in ["qai-shell://update/install", "qai-shell://update/channel/x", "https://update/check", "qai-shell://check"] {
            assert_eq!(parse_page_action(bad), None, "{bad}");
        }
        assert!(status_script(true).contains("channel:'beta'"));
    }
}
